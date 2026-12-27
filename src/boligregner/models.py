"""Pydantic schemas for the mortgage calculator.

These mirror the table structure on boligregner.dk/resultater/beregning:
  - CalculatorInput: the parameters a user supplies (provenu, loan-type, rates, dates)
  - CalculatorResult: the comparison of the alternatives, with horizon and years

Period of a ydelse: fixed_monthly_ydelse and monthly_ydelse_* are kr./md,
whatever the loan's payments_per_year, so loans can be added and compared.
terminsydelse is what the borrower pays each time. A loan that pays 30,000 kr.
each quarter has terminsydelse 30,000 and a monthly ydelse of 10,000. Both are the
first payment, so a loan with afdragsfrihed has a ydelse without afdrag, and later
payments are a little lower because bidrag falls with the restgæld. Fields
with _total cover the horizon period, and an AmortizationYear covers one year.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ─── Loan-type taxonomy ──────────────────────────────────────────────


class LoanType(str, Enum):
    """Danish realkredit loan types (obligationslån vs rentetilpasningslån)."""

    FIXED = "fixed"  # fast rente obligationslån (e.g. 4% obligation)
    F3 = "f3"  # rentetilpasningslån, 3-årlig justering (F3)
    F5 = "f5"  # rentetilpasningslån, 5-årlig justering (F5)
    F1 = "f1"  # rentetilpasningslån, 1-årlig justering (F1)
    T = "t"  # T-lån: fast ydelse, variabel løbetid (fixed payment, variable duration)
    CITA = "cita"  # CITA-referencerente (short-period variable rate)
    CIBOR = "cibor"  # CIBOR-referencerente (being phased out, replaced by DESTR)
    DESTR = "destr"  # DESTR (compounded overnight rate, replacing CIBOR)


class LoanComponent(str, Enum):
    """A financing alternative is composed of a realkredit part + a bank part."""

    REALKREDIT = "realkredit"
    BANK = "bank"


class Ejendomstype(str, Enum):
    """Property type determining the realkredit LTV bracket (belåningsgrænse)."""

    PRIVATE = "private"  # Ejerbolig til helårsbrug: 80%
    LEISURE = "leisure"  # Fritidsbolig: 75%
    BUSINESS = "business"  # Erhverv: 70%


LTV_BRACKETS: dict[Ejendomstype, Decimal] = {
    Ejendomstype.PRIVATE: Decimal("0.80"),
    Ejendomstype.LEISURE: Decimal("0.75"),
    Ejendomstype.BUSINESS: Decimal("0.70"),
}


class TaxDeduction(str, Enum):
    """How the tax value of interest + bidrag (rentefradrag) is computed.

    Danish tax law gives a lower tax value above a yearly limit. FLAT ignores
    the limit; use it only to compare with boligregner.dk.
    """

    ONE_PERSON = "one_person"
    COUPLE = "couple"  # married and living together
    FLAT = "flat"


# Personskatteloven § 11, unchanged for 2026 and 2027: a nedslag of 8% on the
# first 50,000 kr. of negative net capital income per person and year. See
# docs/danish-mortgage-concepts.md for the sources.
TAX_NEDSLAG = Decimal("0.08")
TAX_NEDSLAG_LIMIT_PER_PERSON = Decimal(50000)

TAX_NEDSLAG_LIMITS: dict[TaxDeduction, Decimal | None] = {
    TaxDeduction.ONE_PERSON: TAX_NEDSLAG_LIMIT_PER_PERSON,
    TaxDeduction.COUPLE: 2 * TAX_NEDSLAG_LIMIT_PER_PERSON,
    TaxDeduction.FLAT: None,
}

# Loans whose rate is a market reference rate plus a fixed margin.
REFERENCE_RATE_TYPES = frozenset({LoanType.CITA, LoanType.CIBOR, LoanType.DESTR})

# Shares can come from binary floats, so their sum can miss 1 by a rounding error.
PROVENU_SHARE_TOLERANCE = Decimal("1e-9")

# A T-lån runs at most 30 years, plus the part-period before the first regular
# payment. boligregner.dk includes that part-period: 30 years there is up to 31.
T_LOAN_MAX_MATURITY_YEARS = 31

# ─── Inputs ──────────────────────────────────────────────────────────


class _StrictInput(BaseModel):
    """Base of the input models. Unknown fields are an error.

    Most fields have a default, so a misspelled name would otherwise give a
    wrong result without a warning.
    """

    model_config = ConfigDict(extra="forbid")


class LoanSpec(_StrictInput):
    """Specification for one loan component within a financing alternative.

    For an obligationslån: set rate to the coupon (0.04 for a 4% obligation) and
    kurs to the current price (e.g. 94.52).
    For a flexlån (F1/F3/F5): set rate; kurs is normally 100 (par).
    For CITA/CIBOR/DESTR: set reference_rate and margin instead of rate.

    The engine derives hovedstol from the provenu.
    """

    component: LoanComponent
    loan_type: LoanType
    rate: Decimal | None = Field(
        default=None,
        description="Nominal annual interest rate as a fraction: 0.04 = 4%. "
        "For FIXED and F1/F3/F5/T loans this is the coupon/nominal rate. "
        "Required for these loans; forbidden for CITA/CIBOR/DESTR, which have "
        "reference_rate and margin instead.",
    )
    kurs: Decimal = Field(
        default=Decimal(100),
        description="Current kurs of the obligation, in percent of par. "
        "100 for flexlån (par); e.g. 94.52 for a discounted 4% obligation. "
        "For FIXED and CITA, enter the market kurs: the engine subtracts the kursfradrag of 0.10.",
    )
    maturity_years: Decimal = Field(
        ...,
        description="Loan term in years. Supports fractional years (e.g. 20.25 = 20 years 3 months).",
    )
    udstedelsesomkostninger_pct: Decimal = Field(
        default=Decimal(0),
        description="Udstedelsesomkostninger as a fraction of hovedstol, e.g. 0.0177. "
        "Mutually exclusive with udstedelsesomkostninger_kr.",
    )
    udstedelsesomkostninger_kr: Decimal | None = Field(
        default=None,
        description="Udstedelsesomkostninger as a fixed kr. amount. "
        "Mutually exclusive with udstedelsesomkostninger_pct; the engine adds it "
        "to the provenu to derive hovedstol.",
    )
    indfrielseskurs: Decimal = Field(
        default=Decimal(100),
        description="Indfrielseskurs as a percent of the restgæld, used at the horizon. "
        "Not for FIXED loans: the engine calculates their indfrielseskurs.",
    )
    provenu_share: Decimal = Field(
        default=Decimal(1),
        description="Fraction of desired_provenu this component funds. "
        "Components in one alternative must sum to 1.0. Default 1.0 = sole component.",
    )
    bidragssats: Decimal = Field(
        default=Decimal(0),
        description="Annual administration fee (bidrag) as a fraction of the restgæld, "
        "e.g. 0.0055 = 0.55%/year. Part of the ydelse and of ÅOP.",
    )
    interest_only_years: int = Field(
        default=0,
        ge=0,
        le=10,
        description="Years of interest-only payments at the start (afdragsfrihed). "
        "0 = standard annuity from day one.",
    )
    payments_per_year: int = Field(
        default=4,
        ge=1,
        le=12,
        description="Payment frequency per year. Danish realkredit uses 4 (quarterly); "
        "bank loans may use 12 (monthly). Default 4 matches boligregner.dk.",
    )
    fixed_monthly_ydelse: Decimal | None = Field(
        default=None,
        description="Fixed ydelse for T-lån in kr. per month, excluding bidrag, "
        "whatever payments_per_year is (overrides annuity calculation). "
        "The loan term adjusts to fit this payment, up to maturity_years. If the "
        "payment is too low for that, the engine raises it; the result has the "
        "actual payment. With interest_only_years, the payment starts after those "
        "years, and they count toward maturity_years.",
    )
    reference_rate: Decimal | None = Field(
        default=None,
        description="Underlying market benchmark rate as an annual fraction, e.g. "
        "CITA, CIBOR, or DESTR. Required for CITA/CIBOR/DESTR loans; "
        "forbidden otherwise. The bank's margin is added on top.",
    )
    margin: Decimal | None = Field(
        default=None,
        description="The bank's spread above the reference rate, as an annual fraction. "
        "Required for CITA/CIBOR/DESTR; forbidden otherwise. "
        "The borrower's effective rate = reference_rate + margin.",
    )
    rate_fixed_until: date | None = Field(
        default=None,
        description="The date of the first refinancing or rate change, e.g. 2031-01-01 "
        "for an F5 that is refinanced in January 2031. A renteændring starts there. "
        "Default: 1, 3 or 5 years after start_date for F1/F3/F5, 1 year for T, the next "
        "1 January or 1 July for CITA, and the next quarter for CIBOR. Not for FIXED "
        "(the rate never changes) or DESTR (it changes every day).",
    )
    par_cap: bool = Field(
        default=False,
        description="When True, cap the realkredit hovedstol at the component's "
        "provenu share (par). Used for flexlån with bank loans where "
        "boligregner.dk caps the realkredit at par and gives the bank "
        "the residual. Default False preserves existing behavior.",
    )
    coupon_rate: Decimal | None = Field(
        default=None,
        description="Only for a FIXED kontantlån: the coupon of the bonds behind it, "
        "as an annual fraction. `rate` is then the rate of the kontantlån and sets "
        "the ydelse; coupon_rate sets the obligationsrestgæld and its kurs. Leave it empty for an "
        "obligationslån, where `rate` is the coupon.",
    )

    @field_validator("rate")
    @classmethod
    def rate_non_negative(cls, v: Decimal | None) -> Decimal | None:
        if v is not None and v < 0:
            raise ValueError("rate must be >= 0")
        return v

    @field_validator("kurs")
    @classmethod
    def kurs_range(cls, v: Decimal) -> Decimal:
        if not (0 < v <= Decimal(200)):
            raise ValueError("kurs must be in (0, 200]")
        return v

    @field_validator("coupon_rate")
    @classmethod
    def coupon_rate_non_negative(cls, v: Decimal | None) -> Decimal | None:
        if v is not None and v < 0:
            raise ValueError("coupon_rate must be >= 0")
        return v

    @field_validator("maturity_years")
    @classmethod
    def maturity_years_validation(cls, v: int | float | Decimal) -> Decimal:
        v = Decimal(str(v)) if not isinstance(v, Decimal) else v
        if v < 1 or v > 40:
            raise ValueError("maturity_years must be between 1 and 40")
        return v

    @model_validator(mode="after")
    def validate_loan_constraints(self) -> LoanSpec:
        if Decimal(self.interest_only_years) >= self.maturity_years:
            raise ValueError("interest_only_years must be less than maturity_years")
        if self.loan_type == LoanType.T and self.fixed_monthly_ydelse is None:
            raise ValueError("T-lån requires fixed_monthly_ydelse")
        if self.loan_type != LoanType.T and self.fixed_monthly_ydelse is not None:
            raise ValueError("fixed_monthly_ydelse is only for T-lån")
        if (
            self.loan_type == LoanType.T
            and self.maturity_years > T_LOAN_MAX_MATURITY_YEARS
        ):
            raise ValueError(
                f"maturity_years of a T-lån must be at most {T_LOAN_MAX_MATURITY_YEARS}"
            )
        if self.loan_type == LoanType.FIXED:
            if self.indfrielseskurs != 100:
                raise ValueError(
                    "indfrielseskurs is calculated for FIXED: do not set it"
                )
        elif self.coupon_rate is not None:
            raise ValueError("coupon_rate is only for FIXED")
        if (
            self.loan_type in (LoanType.FIXED, LoanType.DESTR)
            and self.rate_fixed_until is not None
        ):
            raise ValueError("rate_fixed_until is not for FIXED or DESTR")
        if self.udstedelsesomkostninger_kr is not None and (
            self.udstedelsesomkostninger_pct != 0
        ):
            raise ValueError(
                "set udstedelsesomkostninger_pct or udstedelsesomkostninger_kr, not both"
            )
        name = self.loan_type.value.upper()
        if self.loan_type in REFERENCE_RATE_TYPES:
            if self.reference_rate is None:
                raise ValueError(f"{name} requires reference_rate")
            if self.margin is None:
                raise ValueError(f"{name} requires margin")
            if self.rate is not None:
                raise ValueError(
                    f"rate is not for {name}: set reference_rate and margin"
                )
        else:
            if self.rate is None:
                raise ValueError(f"{name} requires rate")
            if self.reference_rate is not None:
                raise ValueError("reference_rate is only for CITA/CIBOR/DESTR")
            if self.margin is not None:
                raise ValueError("margin is only for CITA/CIBOR/DESTR")
        return self

    @property
    def nominal_rate(self) -> Decimal:
        """Nominal annual rate without bidrag: rate, or reference_rate + margin."""
        if self.loan_type in REFERENCE_RATE_TYPES:
            return self.reference_rate + self.margin
        return self.rate


class FinancingAlternative(_StrictInput):
    """One financing proposal: typically a realkredit loan + a bank loan."""

    label: str = Field(
        ..., description="Display name, e.g. '30 år F3 januar, 30 år Banklån'."
    )
    components: list[LoanSpec] = Field(
        ..., min_length=1, description="The loan parts that make up this alternative."
    )

    @field_validator("components")
    @classmethod
    def at_least_one_realkredit(cls, comps: list[LoanSpec]) -> list[LoanSpec]:
        if not any(c.component == LoanComponent.REALKREDIT for c in comps):
            raise ValueError(
                "An alternative must include at least one realkredit component"
            )
        return comps

    @field_validator("components")
    @classmethod
    def provenu_shares_sum_to_one(cls, comps: list[LoanSpec]) -> list[LoanSpec]:
        total = sum(c.provenu_share for c in comps)
        if abs(total - 1) > PROVENU_SHARE_TOLERANCE:
            raise ValueError(
                f"provenu_share of the components must sum to 1, not {total}"
            )
        return comps


class CalculatorInput(_StrictInput):
    """Top-level input to calculate()."""

    desired_provenu: Decimal = Field(
        ...,
        ge=Decimal(0),
        description="Ønsket provenu — net cash the borrower wants to receive.",
    )
    alternatives: list[FinancingAlternative] = Field(
        ..., min_length=1, description="Financing alternatives to compare."
    )
    start_date: date = Field(
        ..., description="Dato for lånets oprettelse / konvertering."
    )
    horizon_years: int = Field(
        default=5, ge=1, le=30, description="Horisontperiode in years."
    )
    tax_rate: Decimal = Field(
        default=Decimal("0.336"),
        description="Tax value of interest + bidrag (rentefradrag) up to the yearly "
        "limit, as a fraction: 0.336 = 33,6%. See tax_deduction for the rest.",
    )
    tax_deduction: TaxDeduction = Field(
        default=TaxDeduction.ONE_PERSON,
        description="Yearly limit for tax_rate, for all loans of an alternative "
        "together: 'one_person' = 50,000 kr., 'couple' (married) = 100,000 kr. of "
        "interest + bidrag; the rest gets tax_rate minus 0.08. 'flat' = tax_rate "
        "on every krone, as boligregner.dk appears to do.",
    )
    rate_shocks: list[Decimal] = Field(
        default_factory=lambda: [Decimal("-0.02"), Decimal(0), Decimal("+0.02")],
        description="Renteændring scenarios for horizon analysis: -0.02, 0, +0.02 → "
        "-2%, 0%, +2%. Each loan changes rate at its rate_fixed_until.",
    )
    ejendomsvaerdi: Decimal | None = Field(
        default=None,
        ge=Decimal(0),
        description="Ejendomsværdi — property value. When set together with "
        "ejendomstype, the realkredit/banklån split is auto-computed from "
        "the LTV bracket instead of using manual provenu_share values.",
    )
    ejendomstype: Ejendomstype | None = Field(
        default=None,
        description="Ejendomstype determining the realkredit belåningsgrænse "
        "(LTV bracket). Required when ejendomsvaerdi is set.",
    )

    @model_validator(mode="after")
    def validate_ejendom_fields(self) -> CalculatorInput:
        if self.ejendomsvaerdi is not None and self.ejendomstype is None:
            raise ValueError("ejendomstype is required when ejendomsvaerdi is set")
        if self.ejendomstype is not None and self.ejendomsvaerdi is None:
            raise ValueError("ejendomsvaerdi is required when ejendomstype is set")
        return self

    @model_validator(mode="after")
    def rates_change_after_the_start(self) -> CalculatorInput:
        for alternative in self.alternatives:
            for loan in alternative.components:
                if loan.rate_fixed_until and loan.rate_fixed_until < self.start_date:
                    raise ValueError(
                        f"rate_fixed_until in {alternative.label!r} is before start_date"
                    )
        return self

    @property
    def max_realkredit_provenu(self) -> Decimal | None:
        """Most provenu that realkredit can fund (belåningsgrænse). None without a property."""
        if self.ejendomsvaerdi is None or self.ejendomstype is None:
            return None
        return self.ejendomsvaerdi * LTV_BRACKETS[self.ejendomstype]

    @model_validator(mode="after")
    def bank_loan_covers_the_rest(self) -> CalculatorInput:
        limit = self.max_realkredit_provenu
        if limit is None or limit >= self.desired_provenu:
            return self
        for alternative in self.alternatives:
            bank_share = sum(
                c.provenu_share
                for c in alternative.components
                if c.component == LoanComponent.BANK
            )
            if bank_share == 0:
                raise ValueError(
                    f"alternative {alternative.label!r} needs a bank loan of "
                    f"{self.desired_provenu - limit:.0f} kr.: realkredit covers "
                    f"at most {limit:.0f} kr. of the property"
                )
        return self


# ─── Outputs ─────────────────────────────────────────────────────────


class LoanComponentResult(BaseModel):
    """Per-component computed numbers."""

    component: LoanComponent
    loan_type: LoanType
    hovedstol: Decimal
    obligationshovedstol: Decimal | None = (
        None  # Bond face value (only for kontantlån where it differs from hovedstol)
    )
    kurs: Decimal  # paid out, so after the kursfradrag of FIXED and CITA
    kursvaerdi: Decimal
    udstedelsesomkostninger: Decimal
    kontant: Decimal  # actual cash received
    payments_per_year: int
    terminsydelse: Decimal  # kr. per payment, before tax
    monthly_ydelse_before_tax: (
        Decimal  # kr./md, rente+bidrag, and afdrag unless afdragsfri
    )
    monthly_ydelse_after_tax: Decimal  # kr./md, less this loan's share of the tax value
    # kr./md once afdrag starts, at today's rate. None without afdragsfrihed.
    monthly_ydelse_with_afdrag_before_tax: Decimal | None = None
    aap_before_tax: Decimal  # effective annual rate as a fraction
    # When a renteændring starts. None for FIXED (never) and DESTR (every day).
    rate_fixed_until: date | None = None
    interest_only_years: int = 0
    # T-lån: kr./md without bidrag. Above the input if that was too low to pay off
    # the loan within maturity_years. None for other loans.
    fixed_monthly_ydelse: Decimal | None = None
    actual_maturity_years: Decimal | None = (
        None  # Actual term for T-lån (variable duration)
    )
    par_capped: bool = (
        False  # True when par_cap fired (hovedstol was capped at provenu)
    )


class ScenarioRow(BaseModel):
    """One row in the horizon (periodeomkostning) table for a given rate shock."""

    rate_shock: Decimal  # the shock applied, e.g. -0.02
    monthly_ydelse_start_after_tax: Decimal  # kr./md at period start
    monthly_ydelse_end_after_tax: Decimal  # kr./md at horizon (after shock)
    rente_and_bidrag_total_after_tax: Decimal
    afdrag_total: Decimal  # total principal paid over period
    ydelse_total_after_tax: Decimal  # rente and bidrag + afdrag
    restgaeld: Decimal  # remaining debt at horizon
    indfrielseskurs: Decimal  # indfrielse in percent of restgaeld
    # Gebyr and kurtage of FIXED loans, and tax on the kursgevinst of a kontantlån
    indfrielsesomkostninger_after_tax: Decimal
    indfrielse: Decimal  # with indfrielsesomkostninger_after_tax
    periodeomkostning: Decimal  # ydelse_total_after_tax + indfrielse − provenu


class AmortizationYear(BaseModel):
    """One year of an alternative (afdragstabel): the sum of its loans, in kr. per year."""

    year: int  # 1-based year number
    ydelse_before_tax: Decimal  # rente + bidrag + afdrag
    ydelse_after_tax: Decimal
    rente_before_tax: Decimal
    rente_after_tax: Decimal
    bidrag_before_tax: Decimal
    bidrag_after_tax: Decimal
    afdrag: Decimal
    restgaeld: Decimal  # remaining debt at the end of the year


class AlternativeSummary(BaseModel):
    """One financing alternative: the sum of its loans, its horizon analysis and its years."""

    label: str
    total_hovedstol: Decimal
    gns_kurs: Decimal  # weighted average of the kurs of the components
    total_kursvaerdi: Decimal
    total_udstedelsesomkostninger: Decimal
    total_kontant: Decimal
    monthly_ydelse_before_tax: Decimal  # kr./md, sum of all components
    monthly_ydelse_after_tax: Decimal  # kr./md, sum of all components
    aap_before_tax: Decimal  # average of the loans, weighted by hovedstol
    components: list[LoanComponentResult]
    scenarios: list[ScenarioRow]  # horizon analysis, one row per rate shock
    years: list[AmortizationYear]  # the full term at today's rate


class CalculatorResult(BaseModel):
    """Full result returned by calculate()."""

    desired_provenu: Decimal
    ejendomsvaerdi: Decimal | None = None
    start_date: date
    horizon_date: date
    tax_rate: Decimal
    tax_deduction: TaxDeduction
    alternatives: list[AlternativeSummary]
