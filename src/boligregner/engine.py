"""The calculation engine — the deep module.

Interface: calculate(CalculatorInput) -> CalculatorResult
  One function. Two types. All Danish realkredit math hidden behind it.

Implementation:
  - hovedstol derivation from desired provenu (inverts kurs + costs)
  - one schedule per loan and rate change, see _Schedule
  - ÅOP via IRR on the net cash-flow stream (Newton's method)
  - horizon: change the rate when the loan is refinanced, sum the payments,
    redeem the loan
  - payoff at the horizon, with omkostninger and tax on a kursgevinst, see
    _FixedRateRedemption; the kurs of an obligation comes from kurs.py
  - periodeomkostning = ydelse_total_after_tax + indfrielse − provenu
  - tax deduction (rentefradrag) of interest + bidrag, see _TaxRule

All monetary values are Decimal for reproducibility.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, Decimal, getcontext
from typing import NamedTuple

from .kurs import CallableBond
from .models import (
    REFERENCE_RATE_TYPES,
    TAX_NEDSLAG,
    TAX_NEDSLAG_LIMITS,
    AlternativeSummary,
    AmortizationYear,
    CalculatorInput,
    CalculatorResult,
    LoanComponent,
    LoanComponentResult,
    LoanSpec,
    LoanType,
    ScenarioRow,
)

getcontext().prec = 28

_TWELVE = Decimal(12)
_HUNDRED = Decimal(100)
_ZERO = Decimal(0)
_ONE = Decimal(1)
_DAYS_360 = Decimal(360)
_DAYS_365 = Decimal(365)
_DAYS_PER_YEAR = Decimal("365.25")
# Costs to redeem a FIXED loan, as on boligregner.dk: a fee per loan (kr.), and
# kurtage as a fraction of the kursværdi of the obligationer that are bought.
_INDFRIELSESGEBYR = Decimal(1000)
_KURTAGE = Decimal("0.002")
# The institute pays out the kurs of a FIXED or CITA loan minus this many points.
# boligregner.dk uses 0.10: a kurs of 96.04 pays out 95.94.
_KURSFRADRAG = Decimal("0.10")
# A smaller restgæld (kr.) is a rounding error of the annuity, not debt.
_PAID_OFF = Decimal("0.005")


# ─── Presets: ready-made loan alternatives matching boligregner.dk ─────


def _make_alt(
    label: str,
    realkredit_type: LoanType,
    realkredit_rate: Decimal,
    realkredit_kurs: Decimal,
    bank_rate: Decimal,
    bank_share: Decimal,
    udstedelsesomkostninger_pct: Decimal,
    realkredit_bidrag: Decimal = Decimal("0.006"),
    bank_bidrag: Decimal = Decimal(0),
    interest_only_years: int = 0,
    fixed_monthly_ydelse: Decimal | None = None,
    reference_rate: Decimal | None = None,
    margin: Decimal | None = None,
    par_cap: bool = False,
) -> FinancingAlternative:  # type: ignore[name-defined]
    """Build a two-component alternative (realkredit + bank)."""
    from .models import FinancingAlternative

    realkredit_kwargs: dict = dict(
        component=LoanComponent.REALKREDIT,
        loan_type=realkredit_type,
        rate=realkredit_rate,
        kurs=realkredit_kurs,
        maturity_years=30,
        udstedelsesomkostninger_pct=udstedelsesomkostninger_pct,
        bidragssats=realkredit_bidrag,
        provenu_share=_ONE - bank_share,
        par_cap=par_cap,
    )
    if interest_only_years:
        realkredit_kwargs["interest_only_years"] = interest_only_years
    if fixed_monthly_ydelse is not None:
        realkredit_kwargs["fixed_monthly_ydelse"] = fixed_monthly_ydelse
    if reference_rate is not None:
        realkredit_kwargs["reference_rate"] = reference_rate
    if margin is not None:
        realkredit_kwargs["margin"] = margin

    return FinancingAlternative(
        label=label,
        components=[
            LoanSpec(**realkredit_kwargs),
            LoanSpec(
                component=LoanComponent.BANK,
                loan_type=LoanType.F1,  # banklån: 1-årlig variabel
                rate=bank_rate,
                kurs=Decimal(100),
                maturity_years=30,
                udstedelsesomkostninger_pct=Decimal(0),
                provenu_share=bank_share,
                payments_per_year=12,
            ),
        ],
    )


def _make_realkredit_only_alt(
    label: str,
    realkredit_type: LoanType,
    realkredit_kurs: Decimal,
    udstedelsesomkostninger_pct: Decimal,
    realkredit_rate: Decimal | None = None,
    realkredit_bidrag: Decimal = Decimal("0.006"),
    interest_only_years: int = 0,
    fixed_monthly_ydelse: Decimal | None = None,
    reference_rate: Decimal | None = None,
    margin: Decimal | None = None,
) -> FinancingAlternative:  # type: ignore[name-defined]
    """Build a single-component realkredit-only alternative (no bank loan)."""
    from .models import FinancingAlternative

    realkredit_kwargs: dict = dict(
        component=LoanComponent.REALKREDIT,
        loan_type=realkredit_type,
        rate=realkredit_rate,
        kurs=realkredit_kurs,
        maturity_years=30,
        udstedelsesomkostninger_pct=udstedelsesomkostninger_pct,
        bidragssats=realkredit_bidrag,
        provenu_share=_ONE,
    )
    if interest_only_years:
        realkredit_kwargs["interest_only_years"] = interest_only_years
    if fixed_monthly_ydelse is not None:
        realkredit_kwargs["fixed_monthly_ydelse"] = fixed_monthly_ydelse
    if reference_rate is not None:
        realkredit_kwargs["reference_rate"] = reference_rate
    if margin is not None:
        realkredit_kwargs["margin"] = margin

    return FinancingAlternative(
        label=label,
        components=[LoanSpec(**realkredit_kwargs)],
    )


PRESETS: dict[str, CalculatorInput] = {
    "default": CalculatorInput(
        desired_provenu=Decimal(2500000),
        start_date=date(2026, 10, 2),
        horizon_years=5,
        tax_rate=Decimal("0.336"),
        alternatives=[
            _make_realkredit_only_alt(
                label="30 år DESTR",
                realkredit_type=LoanType.DESTR,
                realkredit_kurs=Decimal(100),
                udstedelsesomkostninger_pct=Decimal("0.0177"),
                reference_rate=Decimal("0.0315"),
                margin=Decimal("0.0025"),
            ),
            _make_realkredit_only_alt(
                label="30 år F1",
                realkredit_type=LoanType.F1,
                realkredit_rate=Decimal("0.036"),
                realkredit_kurs=Decimal(100),
                udstedelsesomkostninger_pct=Decimal("0.0177"),
            ),
            _make_realkredit_only_alt(
                label="30 år 4% obligation",
                realkredit_type=LoanType.FIXED,
                realkredit_rate=Decimal("0.04"),
                realkredit_kurs=Decimal("94.52"),
                udstedelsesomkostninger_pct=Decimal("0.0171"),
            ),
        ],
    ),
}


# ─── Core amortization primitives ───────────────────────────────────


def _periodic_rate(annual_rate: Decimal, ppy: int) -> Decimal:
    """Convert nominal annual rate to periodic rate given payments per year."""
    return annual_rate / Decimal(ppy)


def _monthly_rate(annual_rate: Decimal) -> Decimal:
    """Convert nominal annual rate to monthly periodic rate."""
    return _periodic_rate(annual_rate, 12)


def _per_month(payment: Decimal, ppy: int) -> Decimal:
    """Monthly amount (kr./md) of a payment made ppy times a year.

    The engine amortizes per payment period. Every ydelse in a result is
    monthly, so loans with different periods can be added and compared.
    """
    return payment * Decimal(ppy) / _TWELVE


def _amortization_rate(spec: LoanSpec) -> Decimal:
    """The rate used for annuity payment and amortization schedule."""
    return spec.nominal_rate


def _effective_rate(spec: LoanSpec) -> Decimal:
    """Effective annual rate: amortization_rate + bidragssats."""
    return _amortization_rate(spec) + spec.bidragssats


# ─── Rates ───────────────────────────────────────────────────────────


def _daily_to_monthly(annual_rate: Decimal) -> Decimal:
    """Convert a daily-compounded annual rate to a monthly equivalent.

    Uses the approximation: monthly = (1 + annual/360)^30 - 1.
    All arithmetic in Decimal for precision.
    """
    return (_ONE + annual_rate / Decimal(360)) ** 30 - _ONE


def _annual_rate(spec: LoanSpec, shock: Decimal) -> Decimal:
    """The nominal annual rate of a loan after a renteændring, without bidrag.

    CITA is quoted for a year of 360 days, but the loan accrues over 365.
    """
    if spec.loan_type == LoanType.FIXED:
        return spec.nominal_rate
    if spec.loan_type not in REFERENCE_RATE_TYPES:
        return spec.nominal_rate + shock
    reference_rate = spec.reference_rate + shock
    if spec.loan_type == LoanType.DESTR:
        reference_rate = _daily_to_monthly(reference_rate) * _TWELVE
    elif spec.loan_type == LoanType.CITA:
        reference_rate = reference_rate * _DAYS_360 / _DAYS_365
    return reference_rate + spec.margin


# ─── When the rate changes ───────────────────────────────────────────

_YEARS_AT_ONE_RATE = {LoanType.F1: 1, LoanType.F3: 3, LoanType.F5: 5, LoanType.T: 1}
_MONTHS_BETWEEN_FIXINGS = {LoanType.CITA: 6, LoanType.CIBOR: 3}


def _add_years(start: date, years: int) -> date:
    """The anniversary of start; 1 March for 29 February in a common year."""
    try:
        return start.replace(year=start.year + years)
    except ValueError:
        return date(start.year + years, 3, 1)


def _rate_fixed_until(spec: LoanSpec, start: date) -> date | None:
    """The date of the first rate change. None when no date applies."""
    if spec.rate_fixed_until is not None:
        return spec.rate_fixed_until
    if spec.loan_type in _YEARS_AT_ONE_RATE:
        return _add_years(start, _YEARS_AT_ONE_RATE[spec.loan_type])
    if spec.loan_type in _MONTHS_BETWEEN_FIXINGS:
        months = _MONTHS_BETWEEN_FIXINGS[spec.loan_type]
        month = ((start.month - 1) // months + 1) * months + 1
        return date(start.year + month // 12, month % 12, 1)
    return None


def _payments_at_first_rate(spec: LoanSpec, start: date) -> int:
    """The number of payments before the first rate change, to the nearest one."""
    until = _rate_fixed_until(spec, start)
    if until is None:
        return 0
    years = Decimal((until - start).days) / _DAYS_PER_YEAR
    return round(years * spec.payments_per_year)


def _annuity_payment(
    hovedstol: Decimal, monthly_rate: Decimal, n_months: int
) -> Decimal:
    """Level monthly payment (ydelse) for an annuity mortgage.

    ydelse = hovedstol * r * (1+r)^n / ((1+r)^n − 1)
    Falls back to straight-line (hovedstol/n) when rate is zero.
    """
    n = Decimal(n_months)
    if monthly_rate == _ZERO:
        return hovedstol / n
    pow_n = (Decimal(1) + monthly_rate) ** n
    return hovedstol * monthly_rate * pow_n / (pow_n - Decimal(1))


def _periods(spec: LoanSpec) -> int:
    """The number of payments in maturity_years."""
    return int(_qceil(spec.maturity_years * Decimal(spec.payments_per_year)))


def _amortize(
    hovedstol: Decimal,
    annual_rates: list[Decimal],
    ppy: int,
    interest_only_periods: int = 0,
    fixed_payment: Decimal | None = None,
) -> Iterator[tuple[Decimal, Decimal, Decimal]]:
    """Yield (interest, principal, balance) per period until the loan is paid off.

    annual_rates: the nominal annual rate of each period of the full term. When
        it changes, the payment changes to the annuity over the periods left.
    interest_only_periods: the first periods have no principal; the annuity then
        runs over the rest.
    fixed_payment: the agreed T-lån payment. It rises only when it is too low to
        pay off the loan within the term, and the loan can end early, with a
        smaller last payment.
    """
    balance = hovedstol
    payment = fixed_payment
    last_rate: Decimal | None = None
    for i, annual_rate in enumerate(annual_rates):
        if balance == _ZERO:
            return
        r = _periodic_rate(annual_rate, ppy)
        if annual_rate != last_rate:
            periods = len(annual_rates) - max(i, interest_only_periods)
            annuity = _annuity_payment(balance, r, periods)
            payment = annuity if fixed_payment is None else max(payment, annuity)
            last_rate = annual_rate
        interest = balance * r
        principal = _ZERO
        if i >= interest_only_periods:
            principal = payment - interest
            if balance - principal < _PAID_OFF:
                principal = balance
        balance -= principal
        yield interest, principal, balance


# ─── The schedule of one loan ────────────────────────────────────────


class _Termin(NamedTuple):
    """One payment on a loan, before tax, and the restgæld after it."""

    rente: Decimal
    bidrag: Decimal
    afdrag: Decimal
    restgaeld: Decimal

    @property
    def deductible(self) -> Decimal:
        """The part of the payment with a tax value."""
        return self.rente + self.bidrag

    @property
    def ydelse(self) -> Decimal:
        return self.rente + self.bidrag + self.afdrag


@dataclass(frozen=True)
class _Schedule:
    """Every payment on one loan, up to and including the one that pays it off.

    ÅOP, the horizon and the yearly table read from it, so a loan has ended when
    its payments have: no rente, bidrag, ydelse or restgæld remains.
    """

    hovedstol: Decimal
    payments_per_year: int
    payments: list[_Termin]

    @classmethod
    def of(
        cls,
        spec: LoanSpec,
        hovedstol: Decimal,
        shock: Decimal = _ZERO,
        payments_before_shock: int = 0,
    ) -> _Schedule:
        """The schedule of a loan whose rate changes by ``shock`` after some payments."""
        ppy = spec.payments_per_year
        n = _periods(spec)
        before = min(payments_before_shock, n)
        periods = _amortize(
            hovedstol,
            [_annual_rate(spec, _ZERO)] * before
            + [_annual_rate(spec, shock)] * (n - before),
            ppy,
            interest_only_periods=spec.interest_only_years * ppy,
            fixed_payment=(
                spec.fixed_monthly_ydelse * _TWELVE / Decimal(ppy)
                if spec.fixed_monthly_ydelse is not None
                else None
            ),
        )
        bidragssats = _periodic_rate(spec.bidragssats, ppy)
        return cls(
            hovedstol,
            ppy,
            [
                # Bidrag, like rente, is on the restgæld before the payment
                _Termin(rente, bidragssats * (restgaeld + afdrag), afdrag, restgaeld)
                for rente, afdrag, restgaeld in periods
            ],
        )

    @property
    def maturity_years(self) -> Decimal:
        return Decimal(len(self.payments)) / Decimal(self.payments_per_year)

    def year(self, year: int) -> list[_Termin]:
        """The payments in one year; the first year is 1."""
        ppy = self.payments_per_year
        return self.payments[(year - 1) * ppy : year * ppy]

    def restgaeld_after(self, years: int) -> Decimal:
        paid = self.payments[: years * self.payments_per_year]
        return paid[-1].restgaeld if paid else self.hovedstol

    def first_payment_after(self, years: int) -> _Termin | None:
        """None when the loan is paid off by then."""
        return next(iter(self.payments[years * self.payments_per_year :]), None)


# ─── Hovedstol derivation: invert kurs + costs to hit desired provenu ─


def _is_kontantlaan(spec: LoanSpec) -> bool:
    """True when amortization runs on kontantlånshovedstol (at par).

    Kontantlån (flexlån, T-lån, CIBOR, DESTR) amortize on the mortgage
    amount (provenu + udst.omk). CITA is an obligationslån, as on boligregner.dk;
    no reference case shows which one CIBOR and DESTR are. A FIXED bond with coupon_rate set (deep-discount
    refinance) also uses the kontantlån path — the borrower amortizes on the cash
    received, not the bond face value.
    """
    if spec.loan_type in (
        LoanType.F1,
        LoanType.F3,
        LoanType.F5,
        LoanType.T,
        LoanType.CIBOR,
        LoanType.DESTR,
    ):
        return True
    return spec.loan_type == LoanType.FIXED and spec.coupon_rate is not None


def _kurs_after_fradrag(spec: LoanSpec) -> Decimal:
    """The kurs that the borrower gets when the loan is paid out.

    Only for FIXED and CITA realkredit. The rate of a flexlån or T-lån already
    includes the kursfradrag, no reference case shows one for CIBOR and DESTR, and
    a bank loan has none.
    """
    if (
        spec.loan_type not in (LoanType.FIXED, LoanType.CITA)
        or spec.component != LoanComponent.REALKREDIT
    ):
        return spec.kurs
    kurs = spec.kurs - _KURSFRADRAG
    if kurs <= _ZERO:
        raise ValueError(
            f"Kurs {spec.kurs} must be above the kursfradrag of {_KURSFRADRAG}"
        )
    return kurs


def _hovedstol_for_provenu(
    desired_provenu: Decimal,
    kurs: Decimal,
    udstedelsesomkostninger_pct: Decimal,
    udstedelsesomkostninger_kr: Decimal | None = None,
    *,
    kontantlaan: bool = False,
) -> tuple[Decimal, Decimal, Decimal]:
    """Derive (hovedstol, obligationshovedstol, unrounded hovedstol) from the provenu.

    For kontantlån (kontantlaan=True): hovedstol is derived at par (kurs=100).
        hovedstol = round_up_1000(provenu + udst.omk)
        obligationshovedstol = round_up_1000((provenu + udst.omk) / (kurs/100))

    For obligationslån (kontantlaan=False): hovedstol = obligationshovedstol.
        hovedstol = obligationshovedstol = round_up_1000((provenu + udst.omk) / (kurs/100))

    Percentage mode (udstedelsesomkostninger_pct set, _kr None):
        provenu = hovedstol * P/100 − hovedstol * c
                = hovedstol * (P/100 − c)
        → hovedstol = provenu / (P/100 − c)

    Nominal mode (udstedelsesomkostninger_kr set):
        provenu = hovedstol * P/100 − nominal
        → hovedstol = (provenu + nominal) / (P/100)

    Round up to nearest thousand (boligregner rounds to whole thousands).
    """
    if kontantlaan:
        if (
            udstedelsesomkostninger_kr is not None
            and udstedelsesomkostninger_kr > _ZERO
        ):
            raw_hoved = desired_provenu + udstedelsesomkostninger_kr
        else:
            net_factor = _ONE - udstedelsesomkostninger_pct
            if net_factor <= _ZERO:
                raise ValueError(
                    f"Issue costs {udstedelsesomkostninger_pct} >= 1.0; "
                    "cannot derive kontantlån hovedstol"
                )
            raw_hoved = desired_provenu / net_factor
        hovedstol = _qceil(raw_hoved / Decimal(1000)) * Decimal(1000)

        raw_oblig = raw_hoved / (kurs / _HUNDRED)
        obligationshovedstol = _qceil(raw_oblig / Decimal(1000)) * Decimal(1000)
        return hovedstol, obligationshovedstol, raw_hoved

    if udstedelsesomkostninger_kr is not None and udstedelsesomkostninger_kr > _ZERO:
        kurs_factor = kurs / _HUNDRED
        if kurs_factor <= _ZERO:
            raise ValueError(
                f"Kurs {kurs} must be positive to derive hovedstol with nominal issue costs"
            )
        raw = (desired_provenu + udstedelsesomkostninger_kr) / kurs_factor
    else:
        net_factor = kurs / _HUNDRED - udstedelsesomkostninger_pct
        if net_factor <= _ZERO:
            raise ValueError(
                f"Kurs {kurs} minus issue costs {udstedelsesomkostninger_pct} yields non-positive provenu; "
                "cannot derive hovedstol"
            )
        raw = desired_provenu / net_factor
    hovedstol = _qceil(raw / Decimal(1000)) * Decimal(1000)
    return hovedstol, hovedstol, raw


def _qceil(x: Decimal) -> Decimal:
    """Quantized ceiling: smallest integer >= x, returned as Decimal."""
    return x.to_integral_value(rounding=ROUND_CEILING)


# ─── ÅOP (annual percentage rate of charge) via IRR ──────────────────


def _irr(
    cashflows: list[Decimal], guess: Decimal = Decimal("0.01"), max_iterations: int = 30
) -> Decimal:
    """Internal rate of return via Newton's method on the NPV polynomial.

    cashflows[0] and the later flows have opposite signs: the borrower receives
    the first and pays the rest. IRR finds r such that NPV = Σ cf_i / (1+r)^i = 0.
    """
    r = guess
    for _ in range(max_iterations):
        npv = _ZERO
        dnpv = _ZERO
        for i, cf in enumerate(cashflows):
            disc = (Decimal(1) + r) ** i
            npv += cf / disc
            if i > 0:
                dnpv -= Decimal(i) * cf / ((Decimal(1) + r) ** (i + 1))
        if dnpv == _ZERO:
            break
        step = npv / dnpv
        r -= step
        if abs(step) < Decimal("1e-12"):
            break
    return r


def _aap(kontant: Decimal, schedule: _Schedule) -> Decimal:
    """ÅOP (årlige omkostninger i procent) before tax.

    The borrower receives kontant (kursværdi − omkostninger) and pays every
    payment of the schedule. The IRR gives the periodic rate r; the result is
    the effective annual rate (1 + r)^ppy − 1, as on boligregner.dk.
    """
    periodic_irr = _irr([kontant, *(-p.ydelse for p in schedule.payments)])
    return (_ONE + periodic_irr) ** schedule.payments_per_year - _ONE


# ─── Tax deduction (rentefradrag) ────────────────────────────────────


@dataclass(frozen=True)
class _TaxRule:
    """Tax value of the interest + bidrag that one alternative pays in a year.

    The tax value is ``rate`` up to ``limit`` and ``rate`` minus the nedslag on
    the rest. Without a limit, ``rate`` applies to every krone. The limit covers
    all loans of the alternative together, so callers pass the sum over loans.
    """

    rate: Decimal
    limit: Decimal | None

    @classmethod
    def from_input(cls, input: CalculatorInput) -> _TaxRule:
        return cls(input.tax_rate, TAX_NEDSLAG_LIMITS[input.tax_deduction])

    def average_rate(self, deductible_per_year: Decimal) -> Decimal:
        """Tax value per krone of a year's interest + bidrag.

        Each loan's share of the tax value is its own interest + bidrag times
        this rate, so the shares add up to the total.
        """
        if self.limit is None or deductible_per_year <= self.limit:
            return self.rate
        rate_above_limit = max(self.rate - TAX_NEDSLAG, _ZERO)
        above = deductible_per_year - self.limit
        return (self.limit * self.rate + above * rate_above_limit) / deductible_per_year

    def tax_on_gain(self, gain: Decimal, deductible: Decimal) -> Decimal:
        """Tax on a gain in a year with this much interest + bidrag.

        The gain is capital income, so it takes away tax value from the interest
        + bidrag. A gain above them is taxed at ``rate``.
        """
        rest = deductible - gain
        return deductible * self.average_rate(deductible) - rest * self.average_rate(
            rest
        )


def _payments_after_tax(
    payments: list[tuple[Decimal, Decimal]], tax: _TaxRule
) -> list[Decimal]:
    """After-tax monthly payment of each loan in one alternative.

    payments: per loan (monthly payment, deductible part of it). The
    deductible parts are annualized to test them against the yearly limit.
    """
    rate = tax.average_rate(
        sum((deductible for _, deductible in payments), _ZERO) * _TWELVE
    )
    return [payment - deductible * rate for payment, deductible in payments]


def _first_deductible(spec: LoanSpec, hovedstol: Decimal) -> Decimal:
    """Interest + bidrag in the first payment, per month."""
    return hovedstol * _monthly_rate(_effective_rate(spec))


# ─── Per-component computation ───────────────────────────────────────


def _compute_component(
    spec: LoanSpec,
    component_provenu: Decimal,
    tax_rate: Decimal,
) -> LoanComponentResult:
    """Compute all per-component numbers from a LoanSpec + the provenu slice.

    ``monthly_ydelse_after_tax`` uses ``tax_rate`` on all interest + bidrag. The yearly
    limit depends on the other loans of the alternative; ``calculate()``
    applies it once it knows them all.
    """
    kontantlaan = _is_kontantlaan(spec)
    kurs = _kurs_after_fradrag(spec)
    hovedstol, obligationshovedstol, raw_hovedstol = _hovedstol_for_provenu(
        component_provenu,
        kurs,
        spec.udstedelsesomkostninger_pct,
        spec.udstedelsesomkostninger_kr,
        kontantlaan=kontantlaan,
    )
    par_capped = False
    if spec.par_cap and hovedstol > component_provenu:
        # Par cap: hovedstol at par (= provenu), bond issued at 100
        hovedstol = component_provenu
        obligationshovedstol = component_provenu
        kursvaerdi = hovedstol
        par_capped = True
    elif kontantlaan:
        kursvaerdi = hovedstol
    else:
        # Obligationslån: kursværdi = unrounded hovedstol × kurs / 100
        # boligregner.dk computes kursværdi from the unrounded hovedstol,
        # not the rounded-to-1000 hovedstol, so kursværdi = provenu + udstedelse exactly.
        kursvaerdi = raw_hovedstol * kurs / _HUNDRED
    if (
        spec.udstedelsesomkostninger_kr is not None
        and spec.udstedelsesomkostninger_kr > _ZERO
    ):
        udstedelse = spec.udstedelsesomkostninger_kr
    else:
        udstedelse = hovedstol * spec.udstedelsesomkostninger_pct
    kontant = kursvaerdi - udstedelse

    ppy = spec.payments_per_year
    annuity_rate = _amortization_rate(spec)
    bidrag_charge = spec.bidragssats * hovedstol / Decimal(ppy)
    r = _periodic_rate(annuity_rate, ppy)
    n = _periods(spec)
    io_months = spec.interest_only_years * ppy

    schedule = _Schedule.of(spec, hovedstol)

    payment = _annuity_payment(hovedstol, r, n - io_months)
    fixed_payment: Decimal | None = None
    if spec.fixed_monthly_ydelse is not None:
        # A T-lån must be paid off within maturity_years
        agreed = spec.fixed_monthly_ydelse * _TWELVE / Decimal(ppy)
        fixed_payment = payment = max(agreed, payment)
    payment_with_afdrag: Decimal | None = None
    if io_months > 0:
        payment_with_afdrag = payment
        payment = hovedstol * r
    terminsydelse = payment + bidrag_charge
    ydelse_bs = _per_month(terminsydelse, ppy)
    ydelse_es = ydelse_bs - _first_deductible(spec, hovedstol) * tax_rate

    return LoanComponentResult(
        component=spec.component,
        loan_type=spec.loan_type,
        hovedstol=hovedstol,
        obligationshovedstol=(
            obligationshovedstol
            if kontantlaan and obligationshovedstol != hovedstol
            else None
        ),
        kurs=_HUNDRED if par_capped else kurs,
        kursvaerdi=kursvaerdi,
        udstedelsesomkostninger=udstedelse,
        kontant=kontant,
        payments_per_year=ppy,
        terminsydelse=terminsydelse,
        monthly_ydelse_before_tax=ydelse_bs,
        monthly_ydelse_after_tax=ydelse_es,
        monthly_ydelse_with_afdrag_before_tax=(
            _per_month(payment_with_afdrag + bidrag_charge, ppy)
            if payment_with_afdrag is not None
            else None
        ),
        aap_before_tax=_aap(kontant, schedule),
        interest_only_years=spec.interest_only_years,
        fixed_monthly_ydelse=(
            _per_month(fixed_payment, ppy) if fixed_payment is not None else None
        ),
        actual_maturity_years=(
            schedule.maturity_years if fixed_payment is not None else None
        ),
        par_capped=par_capped,
    )


# ─── Horizon analysis: amortize, shock, compute periodeomkostning ─────


class _Payoff(NamedTuple):
    """What it costs to redeem one loan at the horizon, in kr."""

    amount: Decimal  # without omkostninger
    omkostninger: Decimal
    kursgevinst: Decimal  # taxable


class _FixedRateRedemption:
    """The redemption of one FIXED loan at the horizon, for any renteændring.

    The borrower buys the obligationer at their kurs, or pays kurs 100, whichever
    is cheaper. For a kontantlån that is the obligationsrestgæld, not the
    kontantrestgæld. If it is less than the kontantrestgæld, the difference is a
    taxable kursgevinst (kursgevinstloven § 22, stk. 3); an obligationslån has no
    such tax.
    """

    def __init__(self, spec: LoanSpec, comp: LoanComponentResult, horizon_years: int):
        self._kontantlaan = _is_kontantlaan(spec)
        coupon = spec.coupon_rate if spec.coupon_rate is not None else spec.rate
        per_100 = _Schedule.of(spec.model_copy(update={"rate": coupon}), _HUNDRED)
        # Not comp.obligationshovedstol: that is rounded up to 1,000 kr.
        obligationshovedstol = (
            comp.hovedstol * _HUNDRED / comp.kurs
            if self._kontantlaan
            else comp.hovedstol
        )
        self._obligationsrestgaeld = (
            obligationshovedstol * per_100.restgaeld_after(horizon_years) / _HUNDRED
        )
        self._payments_made = horizon_years * spec.payments_per_year
        self._bond = CallableBond(
            [p.rente + p.afdrag for p in per_100.payments],
            [per_100.hovedstol, *(p.restgaeld for p in per_100.payments)],
            spec.payments_per_year,
        )
        # The yield follows from the market kurs, without the kursfradrag
        market_kurs = _HUNDRED if comp.par_capped else spec.kurs
        self._yield = self._bond.yield_at_issue(market_kurs)

    def payoff(self, restgaeld: Decimal, shock: Decimal) -> _Payoff:
        """The payoff of a loan that still has a restgæld at the horizon."""
        kurs = self._bond.kurs(self._yield + shock, self._payments_made)
        amount = self._obligationsrestgaeld * kurs / _HUNDRED
        # At kurs 100 the borrower pays no kurtage, so it never costs more
        kurtage = min(amount * _KURTAGE, self._obligationsrestgaeld - amount)
        kursgevinst = max(restgaeld - amount, _ZERO) if self._kontantlaan else _ZERO
        return _Payoff(amount, _INDFRIELSESGEBYR + kurtage, kursgevinst)


@dataclass(frozen=True)
class _InputKursRedemption:
    """The redemption of a loan at the ``indfrielseskurs`` of the input."""

    kurs: Decimal

    def payoff(self, restgaeld: Decimal, shock: Decimal) -> _Payoff:
        """The payoff, the same for every renteændring and without omkostninger."""
        return _Payoff(restgaeld * self.kurs / _HUNDRED, _ZERO, _ZERO)


def _redemption(
    spec: LoanSpec, comp: LoanComponentResult, horizon_years: int
) -> _FixedRateRedemption | _InputKursRedemption:
    """How the borrower redeems this loan. Build it once for all renteændringer."""
    if spec.loan_type == LoanType.FIXED:
        return _FixedRateRedemption(spec, comp, horizon_years)
    return _InputKursRedemption(spec.indfrielseskurs)


def _horizon_scenarios(
    components: list[tuple[LoanSpec, LoanComponentResult]],
    horizon_years: int,
    tax: _TaxRule,
    rate_shocks: list[Decimal],
    total_provenu: Decimal,
    start: date,
) -> list[ScenarioRow]:
    """For each rate shock: the payments up to the horizon and the payoff there.

    Each loan keeps its rate until its first rate change after start.
    """
    # At the original rate, so the same for all shocks.
    ydelse_start = sum((comp.monthly_ydelse_after_tax for _, comp in components), _ZERO)
    redemptions = [_redemption(spec, comp, horizon_years) for spec, comp in components]

    rows: list[ScenarioRow] = []
    for shock in rate_shocks:
        loans = [
            (
                spec,
                _Schedule.of(
                    spec, comp.hovedstol, shock, _payments_at_first_rate(spec, start)
                ),
            )
            for spec, comp in components
        ]

        rente_total = afdrag_total = _ZERO
        for year in range(1, horizon_years + 1):
            payments = [p for _, schedule in loans for p in schedule.year(year)]
            deductible = sum((p.deductible for p in payments), _ZERO)
            rente_total += deductible * (_ONE - tax.average_rate(deductible))
            afdrag_total += sum((p.afdrag for p in payments), _ZERO)

        restgaeld_total = _ZERO
        payoffs: list[_Payoff] = []
        ydelser_end: list[tuple[Decimal, Decimal]] = []
        for (_, schedule), redemption in zip(loans, redemptions):
            next_payment = schedule.first_payment_after(horizon_years)
            restgaeld = schedule.restgaeld_after(horizon_years)
            if next_payment is None or restgaeld == _ZERO:
                continue
            restgaeld_total += restgaeld
            payoffs.append(redemption.payoff(restgaeld, shock))
            ppy = schedule.payments_per_year
            ydelser_end.append(
                (
                    _per_month(next_payment.ydelse, ppy),
                    _per_month(next_payment.deductible, ppy),
                )
            )

        # The loans are redeemed in the last year, so the gain belongs there.
        kursgevinst = sum((p.kursgevinst for p in payoffs), _ZERO)
        omkostninger = sum((p.omkostninger for p in payoffs), _ZERO)
        omkostninger += tax.tax_on_gain(kursgevinst, deductible)
        indfrielse_total = sum((p.amount for p in payoffs), omkostninger)

        ydelse_total = rente_total + afdrag_total
        rows.append(
            ScenarioRow(
                rate_shock=shock,
                monthly_ydelse_start_after_tax=ydelse_start,
                monthly_ydelse_end_after_tax=sum(
                    _payments_after_tax(ydelser_end, tax), _ZERO
                ),
                rente_and_bidrag_total_after_tax=rente_total,
                afdrag_total=afdrag_total,
                ydelse_total_after_tax=ydelse_total,
                restgaeld=restgaeld_total,
                indfrielseskurs=(
                    indfrielse_total / restgaeld_total * _HUNDRED
                    if restgaeld_total
                    else _HUNDRED
                ),
                indfrielsesomkostninger_after_tax=omkostninger,
                indfrielse=indfrielse_total,
                periodeomkostning=ydelse_total + indfrielse_total - total_provenu,
            )
        )

    return rows


def _apply_tax_rule(
    components: list[tuple[LoanSpec, LoanComponentResult]], tax: _TaxRule
) -> list[tuple[LoanSpec, LoanComponentResult]]:
    """Set each loan's monthly_ydelse_after_tax from the tax value of all loans together."""
    after_tax = _payments_after_tax(
        [
            (comp.monthly_ydelse_before_tax, _first_deductible(spec, comp.hovedstol))
            for spec, comp in components
        ],
        tax,
    )
    return [
        (spec, comp.model_copy(update={"monthly_ydelse_after_tax": ydelse}))
        for (spec, comp), ydelse in zip(components, after_tax)
    ]


# ─── LTV-based realkredit/banklån split ─────────────────────────────


def _ltv_shares(
    input: CalculatorInput,
    components: list[LoanSpec],
) -> list[Decimal] | None:
    """Compute per-component provenu shares from the LTV bracket.

    When the user provides ejendomsværdi + ejendomstype, the total
    realkredit provenu is capped at ``ejendomsværdi × LTV%`` and the
    banklån covers the remainder.  Among multiple realkredit components
    the original ``provenu_share`` ratios are preserved (scaled to fit
    the cap).  Returns ``None`` when no LTV info is given, signalling
    the caller to use the manual ``provenu_share`` values on each spec.
    """
    max_realkredit_provenu = input.max_realkredit_provenu
    if max_realkredit_provenu is None or input.desired_provenu <= _ZERO:
        return None

    realkredit_cap = min(max_realkredit_provenu / input.desired_provenu, _ONE)

    orig_realkredit = sum(
        s.provenu_share for s in components if s.component == LoanComponent.REALKREDIT
    )
    orig_bank = sum(
        s.provenu_share for s in components if s.component == LoanComponent.BANK
    )

    shares: list[Decimal] = []
    for spec in components:
        if spec.component == LoanComponent.REALKREDIT:
            if orig_realkredit > _ZERO:
                shares.append(realkredit_cap * spec.provenu_share / orig_realkredit)
            else:
                shares.append(_ZERO)
        else:
            if orig_bank > _ZERO:
                shares.append((_ONE - realkredit_cap) * spec.provenu_share / orig_bank)
            else:
                shares.append(_ZERO)
    return shares


# ─── Yearly table (afdragstabel) ────────────────────────────────────


def _amortization_years(
    components: list[tuple[LoanSpec, LoanComponentResult]], tax: _TaxRule
) -> list[AmortizationYear]:
    """The sum of all loans per year, at today's rate, for the full term.

    The tax rule applies to each year's rente + bidrag.
    """
    schedules = [_Schedule.of(spec, comp.hovedstol) for spec, comp in components]
    n_years = int(_qceil(max(spec.maturity_years for spec, _ in components)))
    years: list[AmortizationYear] = []
    for year in range(1, n_years + 1):
        payments = [p for schedule in schedules for p in schedule.year(year)]
        rente = sum((p.rente for p in payments), _ZERO)
        bidrag = sum((p.bidrag for p in payments), _ZERO)
        afdrag = sum((p.afdrag for p in payments), _ZERO)
        restgaeld = sum((s.restgaeld_after(year) for s in schedules), _ZERO)

        after_tax = _ONE - tax.average_rate(rente + bidrag)
        years.append(
            AmortizationYear(
                year=year,
                ydelse_before_tax=rente + bidrag + afdrag,
                ydelse_after_tax=(rente + bidrag) * after_tax + afdrag,
                rente_before_tax=rente,
                rente_after_tax=rente * after_tax,
                bidrag_before_tax=bidrag,
                bidrag_after_tax=bidrag * after_tax,
                afdrag=afdrag,
                restgaeld=restgaeld,
            )
        )
    return years


# ─── The interface: calculate() ─────────────────────────────────────


def calculate(input: CalculatorInput) -> CalculatorResult:
    """Compute the full comparison + horizon analysis.

    This is the single entry point. Pass a CalculatorInput, get a
    CalculatorResult. All math (hovedstol derivation, annuity, ÅOP,
    horizon, periodeomkostning) is hidden inside.
    """
    horizon_years = input.horizon_years
    horizon_date = _add_years(input.start_date, horizon_years) - timedelta(days=1)

    tax = _TaxRule.from_input(input)
    alt_summaries: list[AlternativeSummary] = []
    for alt in input.alternatives:
        comp_results: list[tuple[int, LoanSpec, LoanComponentResult]] = []
        ltv_shares = _ltv_shares(input, alt.components)
        # Two-pass: compute realkredit first, then bank as residual if par cap fired
        realkredit_kontant = _ZERO
        any_par_capped = False
        for i, spec in enumerate(alt.components):
            if spec.component != LoanComponent.REALKREDIT:
                continue
            share = ltv_shares[i] if ltv_shares is not None else spec.provenu_share
            comp_provenu = input.desired_provenu * share
            comp = _compute_component(spec, comp_provenu, input.tax_rate)
            comp_results.append((i, spec, comp))
            realkredit_kontant += comp.kontant
            if comp.par_capped:
                any_par_capped = True
        bank_specs = [s for s in alt.components if s.component == LoanComponent.BANK]
        total_bank_share = sum(s.provenu_share for s in bank_specs)
        for i, spec in enumerate(alt.components):
            if spec.component != LoanComponent.BANK:
                continue
            if any_par_capped and total_bank_share > _ZERO:
                bank_provenu = (input.desired_provenu - realkredit_kontant) * (
                    spec.provenu_share / total_bank_share
                )
            else:
                share = ltv_shares[i] if ltv_shares is not None else spec.provenu_share
                bank_provenu = input.desired_provenu * share
            comp_results.append(
                (i, spec, _compute_component(spec, bank_provenu, input.tax_rate))
            )
        # Restore original component order
        comp_results.sort(key=lambda pair: pair[0])
        comp_results: list[tuple[LoanSpec, LoanComponentResult]] = _apply_tax_rule(
            [(spec, comp) for _, spec, comp in comp_results], tax
        )

        total_hovedstol = sum(r.hovedstol for _, r in comp_results)
        total_kursvaerdi = sum(r.kursvaerdi for _, r in comp_results)
        total_udst = sum(r.udstedelsesomkostninger for _, r in comp_results)
        total_kontant = sum(r.kontant for _, r in comp_results)
        ydelse_bs = sum(r.monthly_ydelse_before_tax for _, r in comp_results)
        ydelse_es = sum(r.monthly_ydelse_after_tax for _, r in comp_results)

        if total_hovedstol > _ZERO:
            aap = (
                sum(r.aap_before_tax * r.hovedstol for _, r in comp_results)
                / total_hovedstol
            )
        else:
            aap = _ZERO

        if total_hovedstol > _ZERO:
            gns_kurs = (
                sum(r.kurs * r.hovedstol for _, r in comp_results) / total_hovedstol
            )
        else:
            gns_kurs = Decimal(100)

        alt_summaries.append(
            AlternativeSummary(
                label=alt.label,
                total_hovedstol=total_hovedstol,
                gns_kurs=gns_kurs,
                total_kursvaerdi=total_kursvaerdi,
                total_udstedelsesomkostninger=total_udst,
                total_kontant=total_kontant,
                monthly_ydelse_before_tax=ydelse_bs,
                monthly_ydelse_after_tax=ydelse_es,
                aap_before_tax=aap,
                components=[
                    r.model_copy(
                        update={
                            "rate_fixed_until": _rate_fixed_until(
                                spec, input.start_date
                            )
                        }
                    )
                    for spec, r in comp_results
                ],
                scenarios=_horizon_scenarios(
                    comp_results,
                    horizon_years,
                    tax,
                    input.rate_shocks,
                    input.desired_provenu,
                    input.start_date,
                ),
                years=_amortization_years(comp_results, tax),
            )
        )

    return CalculatorResult(
        desired_provenu=input.desired_provenu,
        ejendomsvaerdi=input.ejendomsvaerdi,
        start_date=input.start_date,
        horizon_date=horizon_date,
        tax_rate=input.tax_rate,
        tax_deduction=input.tax_deduction,
        alternatives=alt_summaries,
    )
