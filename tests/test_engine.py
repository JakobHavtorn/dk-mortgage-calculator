"""Engine tests — verify math against boligregner.dk reference data."""

import asyncio
from datetime import date
from decimal import Decimal

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from boligregner import PRESETS, calculate
from boligregner.engine import (
    _amortize,
    _annual_rate,
    _annuity_payment,
    _compute_component,
    _hovedstol_for_provenu,
    _irr,
    _kurs_after_fradrag,
    _monthly_rate,
    _TaxRule,
)
from boligregner.kurs import CallableBond
from boligregner.loan_types import LOAN_RULES, _daily_to_monthly
from boligregner.mcp_server import mcp
from boligregner.models import (
    CalculatorInput,
    CalculatorResult,
    FinancingAlternative,
    LoanComponent,
    LoanSpec,
    LoanType,
    TaxDeduction,
)

# ─── Primitive unit tests ────────────────────────────────────────────


class TestAnnuity:
    def test_zero_rate_straight_line(self):
        pay = _annuity_payment(Decimal(360000), Decimal(0), 360)
        assert pay == Decimal(1000)

    def test_known_annuity(self):
        r = _monthly_rate(Decimal("0.04"))
        pay = _annuity_payment(Decimal(1000000), r, 360)
        assert abs(pay - Decimal("4774.15")) < Decimal("0.10")

    def test_payment_amortizes_to_zero(self):
        r = _monthly_rate(Decimal("0.04"))
        pay = _annuity_payment(Decimal(1000000), r, 360)
        balance = Decimal(1000000)
        for _ in range(360):
            interest = balance * r
            principal = pay - interest
            balance -= principal
        assert abs(balance) < Decimal(1)


class TestHovedstol:
    def test_par_price_no_costs(self):
        h, _, _ = _hovedstol_for_provenu(Decimal(2500000), Decimal(100), Decimal(0))
        assert h == Decimal(2500000)

    def test_discount_obligation(self):
        h, _, _ = _hovedstol_for_provenu(
            Decimal(2500000), Decimal("94.52"), Decimal("0.0171")
        )
        # Should be ~2.694M (matching boligregner Alt 3)
        assert abs(h - Decimal(2694000)) < Decimal(2000)

    def test_raises_on_impossible_price(self):
        with pytest.raises(ValueError, match="non-positive provenu"):
            _hovedstol_for_provenu(Decimal(2500000), Decimal(100), Decimal("1.5"))

    def test_kontantlaan_at_par(self):
        h, oblig, _ = _hovedstol_for_provenu(
            Decimal(2500000),
            Decimal("91.36"),
            Decimal(0),
            udstedelsesomkostninger_kr=Decimal(46844),
            kontantlaan=True,
        )
        assert h == Decimal(2547000)  # round_up_1000(2.500.000 + 46.844)
        assert oblig > h
        assert abs(oblig - Decimal(2788000)) < Decimal(2000)


class TestIRR:
    def test_flat_cashflow(self):
        cfs = [Decimal(-100)] + [Decimal(10)] * 12
        r = _irr(cfs)
        assert r > Decimal(0)
        assert r * Decimal(12) < Decimal(1)


# ─── Full engine smoke test against boligregner sample ───────────────


class TestCalculatePreset:
    """Run the default preset and check it produces sensible numbers."""

    @pytest.fixture(scope="class")
    @classmethod
    def result(cls):
        return calculate(PRESETS["default"])

    def test_returns_three_alternatives(self, result):
        assert len(result.alternatives) == 3
        labels = [a.label for a in result.alternatives]
        assert "30 år DESTR" in labels
        assert "30 år F1" in labels
        assert "30 år 4% obligation" in labels

    def test_provenu_preserved(self, result):
        assert result.desired_provenu == Decimal(2500000)

    def test_horizon_date(self, result):
        # 5 years from 2026-10-02 → 2031-10-01
        assert result.horizon_date.year == 2031
        assert result.horizon_date.month == 10
        assert result.horizon_date.day == 1

    def test_alt3_discount_obligation_hovedstol(self, result):
        """Alt 3 (4% obligation at price 94.52) should have hovedstol ≈ 2.694M."""
        alt3 = result.alternatives[2]
        assert alt3.label.startswith("30 år 4%")
        assert alt3.total_hovedstol > Decimal(2600000)
        assert alt3.total_hovedstol < Decimal(2800000)

    def test_alt3_gns_kurs(self, result):
        """Alt 3 weighted kurs should be near 94.52 (realkredit dominates)."""
        alt3 = result.alternatives[2]
        assert alt3.gns_kurs < Decimal(96)

    def test_flexlaan_par_kurs(self, result):
        """Alt 1 (DESTR) & Alt 2 (F1) should have gns_kurs near 100."""
        for alt in result.alternatives[:2]:
            assert alt.gns_kurs > Decimal(99)

    def test_aap_ordering(self, result):
        """ÅOP should increase: DESTR < F1 < 4% obligation."""
        aaps = [a.aap_before_tax for a in result.alternatives]
        assert aaps[0] < aaps[1] < aaps[2]

    def test_horizon_has_three_scenarios(self, result):
        for alternative in result.alternatives:
            assert len(alternative.scenarios) == 3
            shocks = [s.rate_shock for s in alternative.scenarios]
            assert shocks == [Decimal("-0.02"), Decimal(0), Decimal("0.02")]

    def test_horizon_rate_shock_affects_ydelse(self, result):
        """For DESTR (Alt 1), +2% shock should raise monthly_ydelse_end_after_tax vs start."""
        alt1 = result.alternatives[0]
        for row in alt1.scenarios:
            if row.rate_shock == Decimal("0.02"):
                assert (
                    row.monthly_ydelse_end_after_tax
                    > row.monthly_ydelse_start_after_tax
                )
            if row.rate_shock == Decimal("-0.02"):
                assert (
                    row.monthly_ydelse_end_after_tax
                    < row.monthly_ydelse_start_after_tax
                )

    def test_periodeomkostning_flexlaan_positive(self, result):
        """DESTR & F1 periodeomkostninger should be positive (no price-gain from rate shock)."""
        for alternative in result.alternatives[:2]:
            for row in alternative.scenarios:
                assert row.periodeomkostning > Decimal(0)

    def test_fixed_obligation_shock_lowers_periodeomk(self, result):
        """For fixed-rate obligations, +2% shock lowers indfrielse (bond price falls)
        and thus lowers periodeomkostning vs 0% shock."""
        alt3 = result.alternatives[2]  # 4% obligation
        by_shock = {row.rate_shock: row for row in alt3.scenarios}
        assert by_shock[Decimal("0.02")].indfrielse < by_shock[Decimal(0)].indfrielse
        assert (
            by_shock[Decimal("0.02")].periodeomkostning
            < by_shock[Decimal(0)].periodeomkostning
        )
        # -2% shock: bond price rises → more expensive indfrielse
        assert by_shock[Decimal("-0.02")].indfrielse > by_shock[Decimal(0)].indfrielse

    def test_restgaeld_less_than_hovedstol(self, result):
        """After 5 years of payments, remaining debt < original hovedstol.

        Exceptions: T-lån under +2% shock can grow (negative amortization),
        and afdragsfrihed loans don't amortize during the interest-only period.
        """
        for i, alternative in enumerate(result.alternatives):
            hovedstol = result.alternatives[i].total_hovedstol
            for row in alternative.scenarios:
                if row.restgaeld > hovedstol:
                    assert row.rate_shock > Decimal(0), (
                        f"Alt {i} restgæld {row.restgaeld} > hovedstol {hovedstol} "
                        f"at shock {row.rate_shock} — should only happen for T-lån"
                    )

    def test_indfrielse_near_restgaeld(self, result):
        """Indfrielse ≈ restgæld when indfrielseskurs is 100 (flexlån)."""
        alt1 = result.alternatives[0]
        for row in alt1.scenarios:
            assert abs(row.indfrielse - row.restgaeld) / row.restgaeld < Decimal("0.05")


# ─── Afdragsfrihed (interest-only period) tests ──────────────────────


def _make_single_alt(
    loan_type: LoanType = LoanType.F3,
    rate: Decimal = Decimal("0.035"),
    kurs: Decimal = Decimal(100),
    maturity: int = 30,
    issue_pct: Decimal = Decimal("0.0177"),
    bidrag: Decimal = Decimal("0.006"),
    interest_only_years: int = 0,
    fixed_monthly_ydelse: Decimal | None = None,
) -> CalculatorInput:
    """Build a minimal single-component CalculatorInput for testing."""
    return CalculatorInput(
        desired_provenu=Decimal(2500000),
        start_date=date(2026, 10, 2),
        horizon_years=5,
        tax_rate=Decimal("0.336"),
        alternatives=[
            FinancingAlternative(
                label="test",
                components=[
                    LoanSpec(
                        component=LoanComponent.REALKREDIT,
                        loan_type=loan_type,
                        rate=rate,
                        kurs=kurs,
                        maturity_years=maturity,
                        udstedelsesomkostninger_pct=issue_pct,
                        bidragssats=bidrag,
                        interest_only_years=interest_only_years,
                        fixed_monthly_ydelse=fixed_monthly_ydelse,
                        payments_per_year=12,
                    ),
                ],
            ),
        ],
    )


class TestAfdragsfrihed:
    """Tests for the interest-only (afdragsfrihed) feature."""

    def test_interest_only_period_no_amortization(self):
        """5yr interest-only on a 30yr loan → first 5 years have afdrag=0, restgæld = hovedstol."""
        inp = _make_single_alt(interest_only_years=5)
        years = calculate(inp).alternatives[0].years
        for year in years[:5]:
            assert year.afdrag == Decimal(0), (
                f"Year {year.year} should have afdrag=0, got {year.afdrag}"
            )
        hovedstol = calculate(inp).alternatives[0].total_hovedstol
        for year in years[:5]:
            assert year.restgaeld == hovedstol, (
                f"Year {year.year} restgaeld should be {hovedstol}, got {year.restgaeld}"
            )
        assert years[5].afdrag > Decimal(0)

    @pytest.mark.parametrize("ppy", [4, 12])
    def test_ydelse_is_the_first_payment(self, ppy):
        """The ydelse has no afdrag at first; the later annuity runs over 25 years."""
        inp = _make_single_alt(interest_only_years=5)
        inp.alternatives[0].components[0].payments_per_year = ppy
        result = calculate(inp)
        alt = result.alternatives[0]
        loan = alt.components[0]
        years = alt.years

        interest_and_bidrag = alt.total_hovedstol * Decimal("0.041") / 12
        assert round(alt.monthly_ydelse_before_tax, 6) == round(interest_and_bidrag, 6)
        assert round(loan.terminsydelse * ppy, 6) == round(
            years[0].ydelse_before_tax, 6
        )
        bidrag = alt.total_hovedstol * Decimal("0.006") / 12
        later = loan.monthly_ydelse_with_afdrag_before_tax - bidrag
        assert round(later * 12, 6) == round(_rente_and_afdrag(years[5]), 6)

        row = _horizon_row(result, 0, Decimal(0))
        assert row.monthly_ydelse_start_after_tax == alt.monthly_ydelse_after_tax

    def test_no_later_ydelse_without_interest_only(self):
        alt = calculate(_make_single_alt()).alternatives[0]
        assert alt.components[0].monthly_ydelse_with_afdrag_before_tax is None

    def test_aap_higher_with_afdragsfrihed(self):
        """ÅOP differs from standard because the interest-only period changes the
        cashflow timing. The total cost is higher (more interest paid over the life
        of the loan), but the annualised rate (ÅOP) may be lower because issue costs
        are spread over a higher average balance. Verify the ÅOP is materially
        different (not equal) — confirming the interest-only cashflow is captured."""
        io_input = _make_single_alt(interest_only_years=5)
        std_input = _make_single_alt(interest_only_years=0)
        io_aap = calculate(io_input).alternatives[0].aap_before_tax
        std_aap = calculate(std_input).alternatives[0].aap_before_tax
        assert io_aap != std_aap, f"IO ÅOP {io_aap} should differ from std {std_aap}"
        # Both should be above the effective rate (issue costs push ÅOP up)
        eff_rate = Decimal("0.035") + Decimal("0.006")  # rate + bidrag
        assert io_aap > eff_rate
        assert std_aap > eff_rate

    def test_horizon_during_interest_only(self):
        """If horizon=3yr and interest_only=5yr, the horizon shows 0 afdrag, full restgæld."""
        inp = _make_single_alt(interest_only_years=5)
        inp = inp.model_copy(update={"horizon_years": 3})
        result = calculate(inp)
        alternative = result.alternatives[0]
        hovedstol = result.alternatives[0].total_hovedstol
        for row in alternative.scenarios:
            assert row.afdrag_total == Decimal(0), (
                f"afdrag_total should be 0 during interest-only, got {row.afdrag_total}"
            )
            assert row.restgaeld == hovedstol, (
                f"restgaeld should be {hovedstol} during interest-only, got {row.restgaeld}"
            )

    def test_zero_interest_only_same_as_standard(self):
        """interest_only_years=0 produces identical results to the standard loan."""
        std_input = _make_single_alt(interest_only_years=0)
        no_io_input = _make_single_alt(interest_only_years=0)
        std_result = calculate(std_input)
        no_io_result = calculate(no_io_input)
        assert (
            std_result.alternatives[0].monthly_ydelse_before_tax
            == no_io_result.alternatives[0].monthly_ydelse_before_tax
        )
        assert (
            std_result.alternatives[0].aap_before_tax
            == no_io_result.alternatives[0].aap_before_tax
        )
        std_years = calculate(std_input).alternatives[0].years
        no_io_years = calculate(no_io_input).alternatives[0].years
        assert len(std_years) == len(no_io_years)
        for sy, ny in zip(std_years, no_io_years):
            assert sy.afdrag == ny.afdrag
            assert sy.restgaeld == ny.restgaeld


class TestTLån:
    """Tests for the T-lån (fixed payment, variable duration) feature."""

    def test_fixed_ydelse(self):
        """T-lån monthly_ydelse_before_tax equals fixed_monthly_ydelse + bidrag charge."""
        inp = _make_single_alt(
            loan_type=LoanType.T,
            rate=Decimal("0.038"),
            fixed_monthly_ydelse=Decimal(16000),
        )
        result = calculate(inp)
        hovedstol = Decimal(2546000)
        bidrag_charge = Decimal("0.006") * hovedstol / Decimal(12)
        assert (
            result.alternatives[0].monthly_ydelse_before_tax
            == Decimal(16000) + bidrag_charge
        )

    def test_duration_extends_with_rate_shock(self):
        """At +2% shock, restgæld after horizon is HIGHER than at 0% (slower amortization)."""
        inp = _make_single_alt(
            loan_type=LoanType.T,
            rate=Decimal("0.038"),
            fixed_monthly_ydelse=Decimal(16000),
        )
        result = calculate(inp)
        alternative = result.alternatives[0]
        by_shock = {row.rate_shock: row for row in alternative.scenarios}
        assert by_shock[Decimal("0.02")].restgaeld > by_shock[Decimal(0)].restgaeld, (
            f"+2% restgaeld {by_shock[Decimal('0.02')].restgaeld} should be > "
            f"0% {by_shock[Decimal(0)].restgaeld}"
        )

    def test_duration_shortens_with_negative_shock(self):
        """At -2% shock, restgæld after horizon is LOWER than at 0%."""
        inp = _make_single_alt(
            loan_type=LoanType.T,
            rate=Decimal("0.038"),
            fixed_monthly_ydelse=Decimal(16000),
        )
        result = calculate(inp)
        alternative = result.alternatives[0]
        by_shock = {row.rate_shock: row for row in alternative.scenarios}
        assert by_shock[Decimal("-0.02")].restgaeld < by_shock[Decimal(0)].restgaeld, (
            f"-2% restgaeld {by_shock[Decimal('-0.02')].restgaeld} should be < "
            f"0% {by_shock[Decimal(0)].restgaeld}"
        )

    def test_ydelse_unchanged_by_shock(self):
        """For T-lån, the before-tax ydelse is fixed and doesn't change with rate shock.
        The after-tax monthly_ydelse_end_after_tax differs from monthly_ydelse_start_after_tax only because the interest
        deduction changes with the rate — but the gross payment stays constant."""
        inp = _make_single_alt(
            loan_type=LoanType.T,
            rate=Decimal("0.038"),
            fixed_monthly_ydelse=Decimal(16000),
        )
        result = calculate(inp)
        hovedstol = Decimal(2546000)
        bidrag_charge = Decimal("0.006") * hovedstol / Decimal(12)
        ydelse_bs = Decimal(16000) + bidrag_charge
        assert result.alternatives[0].monthly_ydelse_before_tax == ydelse_bs
        alternative = result.alternatives[0]
        for row in alternative.scenarios:
            assert row.monthly_ydelse_start_after_tax < ydelse_bs, (
                f"monthly_ydelse_start {row.monthly_ydelse_start_after_tax} should be < {ydelse_bs} (after tax)"
            )
            assert row.monthly_ydelse_end_after_tax < ydelse_bs, (
                f"monthly_ydelse_end {row.monthly_ydelse_end_after_tax} should be < {ydelse_bs} (after tax)"
            )

    def test_interest_only_then_fixed_payment(self):
        """10 years of interest, then 16,000 kr./md until the debt is paid off."""
        loan = dict(
            loan_type=LoanType.T,
            rate=Decimal("0.038"),
            fixed_monthly_ydelse=Decimal(16000),
        )
        inp = _make_single_alt(**loan, interest_only_years=10)
        alt = calculate(inp).alternatives[0]
        component = alt.components[0]
        years = alt.years
        bidrag = Decimal("0.006") * alt.total_hovedstol / 12

        interest = alt.total_hovedstol * Decimal("0.038") / 12
        assert round(alt.monthly_ydelse_before_tax, 6) == round(interest + bidrag, 6)
        assert component.monthly_ydelse_with_afdrag_before_tax == 16000 + bidrag

        assert all(y.afdrag == 0 for y in years[:10])
        assert round(_rente_and_afdrag(years[10]), 6) == 12 * 16000
        assert years[-1].restgaeld == 0

        without = calculate(_make_single_alt(**loan)).alternatives[0].components[0]
        assert component.actual_maturity_years == without.actual_maturity_years + 10

    @pytest.mark.parametrize("horizon_years", [5, 10, 12])
    def test_interest_only_scenarios_match_schedule(self, horizon_years):
        inp = _make_single_alt(
            loan_type=LoanType.T,
            rate=Decimal("0.038"),
            fixed_monthly_ydelse=Decimal(16000),
            interest_only_years=10,
        ).model_copy(update={"horizon_years": horizon_years})
        alt = calculate(inp).alternatives[0]
        row = next(s for s in alt.scenarios if s.rate_shock == 0)
        years = alt.years[:horizon_years]
        assert round(row.restgaeld, 6) == round(years[-1].restgaeld, 6)
        assert round(row.afdrag_total, 6) == round(sum(y.afdrag for y in years), 6)
        if horizon_years < 10:
            difference = row.monthly_ydelse_end_after_tax - alt.monthly_ydelse_after_tax
            assert round(difference, 6) == 0
        else:
            assert row.monthly_ydelse_end_after_tax > alt.monthly_ydelse_after_tax

    @pytest.mark.parametrize("interest_only_years", [0, 10])
    def test_too_low_payment_is_raised_to_the_maximum_term(self, interest_only_years):
        """It is then the same loan as an F1 with the same rate and term."""
        loan = dict(rate=Decimal("0.038"), interest_only_years=interest_only_years)
        low = _make_single_alt(
            loan_type=LoanType.T, fixed_monthly_ydelse=Decimal(9900), **loan
        )
        f1 = _make_single_alt(loan_type=LoanType.F1, **loan)
        raised, expected = (calculate(i).alternatives[0] for i in (low, f1))

        component = raised.components[0]
        assert component.fixed_monthly_ydelse > 9900
        assert component.actual_maturity_years == 30
        assert raised.monthly_ydelse_before_tax == expected.monthly_ydelse_before_tax
        for row, f1_row in zip(raised.scenarios, expected.scenarios):
            if row.rate_shock < 0:  # the raised payment stays
                assert row.restgaeld <= f1_row.restgaeld
                assert (
                    row.monthly_ydelse_end_after_tax
                    >= f1_row.monthly_ydelse_end_after_tax
                )
            else:
                assert row.model_dump() == pytest.approx(f1_row.model_dump())
        for year, f1_year in zip(raised.years, expected.years):
            assert year.model_dump() == pytest.approx(f1_year.model_dump())
        assert len(raised.years) == 30
        assert round(raised.years[-1].restgaeld, 6) == 0

    def test_payment_is_raised_only_in_the_scenario_that_needs_it(self):
        """12,000 kr./md pays off the loan in 30 years at 3.8%, but not at 5.8%."""
        rate = Decimal("0.038")
        t_input = _make_single_alt(
            loan_type=LoanType.T, rate=rate, fixed_monthly_ydelse=Decimal(12000)
        )
        f1_input = _make_single_alt(loan_type=LoanType.F1, rate=rate)
        for inp in (t_input, f1_input):
            inp.alternatives[0].components[0].rate_fixed_until = inp.start_date
        t_loan = calculate(t_input).alternatives[0]
        f1 = calculate(f1_input).alternatives[0]
        assert t_loan.components[0].fixed_monthly_ydelse == 12000
        for row, f1_row in zip(t_loan.scenarios, f1.scenarios):
            if row.rate_shock > 0:
                assert row.restgaeld == f1_row.restgaeld
            else:
                assert row.restgaeld < f1_row.restgaeld

    def test_maximum_term(self):
        with pytest.raises(ValueError, match="T-lån must be at most 31"):
            LoanSpec(
                component=LoanComponent.REALKREDIT,
                loan_type=LoanType.T,
                rate=Decimal("0.038"),
                maturity_years=35,
                fixed_monthly_ydelse=Decimal(16000),
            )


# ─── CITA/CIBOR/DESTR tests ──────────────────────────────────────────


def _make_ref_alt(
    loan_type: LoanType = LoanType.CIBOR,
    reference_rate: Decimal = Decimal("0.0320"),
    margin: Decimal = Decimal("0.0025"),
    kurs: Decimal = Decimal(100),
    maturity: int = 30,
    issue_pct: Decimal = Decimal("0.0177"),
    bidrag: Decimal = Decimal("0.006"),
    fixed_monthly_ydelse: Decimal | None = None,
    interest_only_years: int = 0,
) -> CalculatorInput:
    """Build a minimal single-component CalculatorInput for CITA/CIBOR/DESTR testing."""
    return CalculatorInput(
        desired_provenu=Decimal(2500000),
        start_date=date(2026, 10, 2),
        horizon_years=5,
        tax_rate=Decimal("0.336"),
        alternatives=[
            FinancingAlternative(
                label="test",
                components=[
                    LoanSpec(
                        component=LoanComponent.REALKREDIT,
                        loan_type=loan_type,
                        kurs=kurs,
                        maturity_years=maturity,
                        udstedelsesomkostninger_pct=issue_pct,
                        bidragssats=bidrag,
                        reference_rate=reference_rate,
                        margin=margin,
                        fixed_monthly_ydelse=fixed_monthly_ydelse,
                        interest_only_years=interest_only_years,
                        payments_per_year=12,
                    ),
                ],
            ),
        ],
    )


class TestCitaCiborDestr:
    """Tests for CITA/CIBOR/DESTR short-period variable rate loans."""

    @pytest.mark.parametrize(
        "loan_type, reference_rate",
        [
            (LoanType.CIBOR, Decimal("0.0520")),
            (LoanType.CITA, Decimal("0.0520") * 360 / 365),
            (LoanType.DESTR, _daily_to_monthly(Decimal("0.0520")) * 12),
        ],
    )
    def test_shock_applies_to_reference_not_margin(self, loan_type, reference_rate):
        """3.2% + 2% goes through the day count of the reference rate; margin does not."""
        spec = _make_ref_alt(loan_type=loan_type).alternatives[0].components[0]
        assert _annual_rate(spec, Decimal("0.02")) == reference_rate + Decimal("0.0025")

    def test_cibor_payment_changes_at_reset(self):
        """Monthly payment changes when a shock is applied: the payment at
        +2% shock differs from the zero-shock payment."""
        inp = _make_ref_alt(loan_type=LoanType.CIBOR)
        result = calculate(inp)
        alternative = result.alternatives[0]
        by_shock = {row.rate_shock: row for row in alternative.scenarios}
        assert (
            by_shock[Decimal("0.02")].monthly_ydelse_end_after_tax
            > by_shock[Decimal(0)].monthly_ydelse_end_after_tax
        ), (
            f"+2% monthly_ydelse_end_after_tax {by_shock[Decimal('0.02')].monthly_ydelse_end_after_tax} should be > "
            f"0% {by_shock[Decimal(0)].monthly_ydelse_end_after_tax}"
        )
        assert (
            by_shock[Decimal("-0.02")].monthly_ydelse_end_after_tax
            < by_shock[Decimal(0)].monthly_ydelse_end_after_tax
        ), (
            f"-2% monthly_ydelse_end_after_tax {by_shock[Decimal('-0.02')].monthly_ydelse_end_after_tax} should be < "
            f"0% {by_shock[Decimal(0)].monthly_ydelse_end_after_tax}"
        )

    def test_destr_daily_compounding(self):
        """_daily_to_monthly converts correctly; DESTR rate differs from
        simple monthly rate."""
        annual = Decimal("0.0340")
        monthly = _daily_to_monthly(annual)
        expected = (Decimal(1) + annual / Decimal(360)) ** 30 - Decimal(1)
        assert monthly == expected
        simple_monthly = annual / Decimal(12)
        assert monthly != simple_monthly
        assert monthly > simple_monthly

    def test_destr_costs_more_than_cibor_at_the_same_rate(self):
        """DESTR compounds daily."""
        cibor, destr = (
            _make_ref_alt(loan_type=t).alternatives[0].components[0]
            for t in (LoanType.CIBOR, LoanType.DESTR)
        )
        assert _annual_rate(destr, Decimal(0)) > _annual_rate(cibor, Decimal(0))

    def test_reference_rate_required_for_cibor(self):
        """model_validator raises if reference_rate is None for CIBOR."""
        with pytest.raises(ValueError, match="requires reference_rate"):
            LoanSpec(
                component=LoanComponent.REALKREDIT,
                loan_type=LoanType.CIBOR,
                kurs=Decimal(100),
                maturity_years=30,
                udstedelsesomkostninger_pct=Decimal("0.0177"),
                bidragssats=Decimal("0.006"),
                margin=Decimal("0.0025"),
            )

    def test_reference_rate_forbidden_for_fixed(self):
        """model_validator raises if reference_rate is set for FIXED."""
        with pytest.raises(ValueError, match="reference_rate is not for FIXED"):
            LoanSpec(
                component=LoanComponent.REALKREDIT,
                loan_type=LoanType.FIXED,
                rate=Decimal("0.04"),
                kurs=Decimal("94.52"),
                maturity_years=30,
                udstedelsesomkostninger_pct=Decimal("0.0171"),
                bidragssats=Decimal("0.006"),
                reference_rate=Decimal("0.0320"),
            )

    def test_cibor_aap_computed_with_variable_payments(self):
        """CIBOR loan ÅOP is computed correctly. The ÅOP should be close to the
        effective rate (reference + margin + bidrag) since there's no shock."""
        inp = _make_ref_alt(loan_type=LoanType.CIBOR)
        result = calculate(inp)
        aap = result.alternatives[0].aap_before_tax
        eff_rate = Decimal("0.0320") + Decimal("0.0025") + Decimal("0.006")
        # ÅOP should be above the effective rate (issue costs push it up)
        assert aap > eff_rate, f"ÅOP {aap} should be > effective rate {eff_rate}"
        assert aap < eff_rate + Decimal("0.01"), (
            f"ÅOP {aap} should be < {eff_rate + Decimal('0.01')}"
        )

    def test_cibor_years(self):
        """The years of a CIBOR loan are computed correctly. With 0%
        shock, the rate is constant, so the payment stays the same across
        years. The schedule should still amortize to near-zero."""
        inp = _make_ref_alt(loan_type=LoanType.CIBOR)
        years = calculate(inp).alternatives[0].years
        assert len(years) == 30
        assert years[0].ydelse_before_tax > Decimal(0)
        assert years[1].restgaeld < years[0].restgaeld
        assert years[-1].restgaeld < Decimal(1000), (
            f"Final restgæld {years[-1].restgaeld} should be near zero"
        )


# ─── Correctness checks ────────────────────────────────────────────


class TestHovedstolDerivation:
    """Verify _hovedstol_for_provenu()."""

    def test_f3_flexlaan_provenu_to_hovedstol(self):
        """F3: provenu=1.875.578, kurs=95.63, udstedelsesomkostninger_pct=1.8511% → 2.000.000."""
        h, _, _ = _hovedstol_for_provenu(
            Decimal(1875578), Decimal("95.63"), Decimal("0.018511")
        )
        assert h == Decimal(2000000)

    def test_f5_flexlaan_provenu_to_hovedstol(self):
        """F5: provenu=1.790.378, kurs=91.43, udstedelsesomkostninger_pct=1.9114% → 2.000.000."""
        h, _, _ = _hovedstol_for_provenu(
            Decimal(1790372), Decimal("91.43"), Decimal("0.019114")
        )
        assert h == Decimal(2000000)

    def test_4pct_fixed_provenu_to_hovedstol(self):
        """4% fixed: provenu=1.965.428, kurs=93.76, udstedelsesomkostninger_pct=1.7577% → ~2.137.000."""
        h, _, _ = _hovedstol_for_provenu(
            Decimal(1965428), Decimal("93.76"), Decimal("0.017577")
        )
        # Engine rounds up to 2.137.000 (1k diff from 2.136.000)
        assert abs(h - Decimal(2136000)) < Decimal(2000), (
            f"hovedstol {h} should be within 2000 of 2.136.000"
        )

    def test_par_price_no_costs_exact(self):
        """Par price (100), no issue costs: hovedstol == provenu."""
        h, _, _ = _hovedstol_for_provenu(Decimal(2500000), Decimal(100), Decimal(0))
        assert h == Decimal(2500000)

    def test_discount_price_with_costs(self):
        """Discount price with issue costs: provenu=2.500.000, kurs=95, udstedelsesomkostninger_pct=1.5%."""
        h, _, _ = _hovedstol_for_provenu(
            Decimal(2500000), Decimal(95), Decimal("0.015")
        )
        # The formula gives a deterministic result; allow up to 5000 kr
        # tolerance for the quantization to nearest 1000.
        expected = Decimal(2500000) / (Decimal(95) / Decimal(100) - Decimal("0.015"))
        expected_rounded = (expected / Decimal(1000)).to_integral_value(
            rounding="ROUND_CEILING"
        ) * Decimal(1000)
        assert abs(h - expected_rounded) < Decimal(5000), (
            f"hovedstol {h} should be within 5000 of {expected_rounded}"
        )

    def test_kontantlaan_f5_oct8_reference(self):
        """F5 kontantlån: provenu=2.500.133, kurs=91.30 → hovedstol 2.547.000."""
        h, oblig, _ = _hovedstol_for_provenu(
            Decimal(2500133),
            Decimal("91.30"),
            Decimal(0),
            udstedelsesomkostninger_kr=Decimal(46867),
            kontantlaan=True,
        )
        assert h == Decimal(2547000)
        assert abs(oblig - Decimal(2790000)) < Decimal(2000)

    def test_kontantlaan_f1_oct8_reference(self):
        """F1 kontantlån: provenu=2.500.643, kurs=98.26 → hovedstol 2.545.000."""
        h, _oblig, _ = _hovedstol_for_provenu(
            Decimal(2500643),
            Decimal("98.26"),
            Decimal(0),
            udstedelsesomkostninger_kr=Decimal(44357),
            kontantlaan=True,
        )
        assert h == Decimal(2545000)


class TestKursfradrag:
    """A fixed-rate or CITA loan pays out its kurs minus 0.10."""

    @staticmethod
    def _loan(provenu=Decimal(5500719), **changes):
        spec = {
            "component": LoanComponent.REALKREDIT,
            "loan_type": LoanType.FIXED,
            "rate": Decimal("0.04"),
            "kurs": Decimal("96.04"),
            "maturity_years": 30,
            "udstedelsesomkostninger_kr": Decimal(90858),
        } | changes
        result = calculate(
            CalculatorInput(
                desired_provenu=provenu,
                start_date=date(2026, 12, 27),
                alternatives=[
                    FinancingAlternative(label="x", components=[LoanSpec(**spec)])
                ],
            )
        )
        return result.alternatives[0].components[0]

    def test_obligationslaan_pays_out_the_kurs_after_fradrag(self):
        loan = self._loan()
        assert loan.kurs == Decimal("95.94")
        assert loan.hovedstol == Decimal(5829000)
        assert loan.kontant == pytest.approx(Decimal(5500719), abs=Decimal("0.01"))

    def test_kontantlaan_gets_more_obligationer_but_the_same_hovedstol(self):
        loan = self._loan(rate=Decimal("0.0435"), coupon_rate=Decimal("0.04"))
        assert loan.kurs == Decimal("95.94")
        assert loan.hovedstol == Decimal(5592000)
        # 5,591,577 / 95.94%, rounded up to 1,000 kr.
        assert loan.obligationshovedstol == Decimal(5829000)

    @pytest.mark.parametrize(
        "changes",
        [
            {"loan_type": LoanType.F1, "kurs": Decimal("98.26")},
            {"par_cap": True},
        ],
        ids=["flexlaan", "par_cap"],
    )
    def test_other_loans_have_no_fradrag(self, changes):
        expected = Decimal(100) if "par_cap" in changes else changes["kurs"]
        assert self._loan(**changes).kurs == expected

    def test_cita_is_an_obligationslaan(self):
        loan = self._loan(
            provenu=Decimal(6500495),
            loan_type=LoanType.CITA,
            rate=None,
            reference_rate=Decimal("0.0249"),
            margin=Decimal("0.0020"),
            kurs=Decimal("100.13"),
            udstedelsesomkostninger_kr=Decimal(102544),
        )
        assert loan.kurs == Decimal("100.03")
        # 6,603,039 / 100.03% = 6,601,059, rounded up to 1,000 kr.
        assert loan.hovedstol == Decimal(6602000)
        assert loan.obligationshovedstol is None
        assert loan.kontant == pytest.approx(Decimal(6500495), abs=Decimal("0.01"))

    def test_bank_loan_has_no_fradrag(self):
        spec = LoanSpec(
            component=LoanComponent.BANK,
            loan_type=LoanType.FIXED,
            rate=Decimal("0.05"),
            maturity_years=20,
        )
        assert _kurs_after_fradrag(spec) == Decimal(100)

    def test_kurs_must_be_above_the_fradrag(self):
        with pytest.raises(ValueError, match="kursfradrag"):
            self._loan(kurs=Decimal("0.10"))


class TestAnnuityFormula:
    """Verify _annuity_payment() against known mathematical reference values.

    Formula: ydelse = P * r * (1+r)^n / ((1+r)^n - 1)
    where r = monthly_rate (annual/12), n = total months.
    """

    def test_2m_at_4_18pct_30yr(self):
        """P=2.000.000, rate=4.18%, n=360 → ydelse ≈ 9.757,01.

        Tolerance: ±1 kr.
        """
        r = _monthly_rate(Decimal("0.0418"))
        ydelse = _annuity_payment(Decimal(2000000), r, 360)
        assert abs(ydelse - Decimal("9757.01")) < Decimal(1), (
            f"ydelse {ydelse} should be ≈ 9.757,01"
        )

    def test_2136k_at_4_70pct_30yr(self):
        """P=2.136.000, rate=4.70%, n=360 → ydelse ≈ 11.078,10.

        Tolerance: ±1 kr.
        """
        r = _monthly_rate(Decimal("0.0470"))
        ydelse = _annuity_payment(Decimal(2136000), r, 360)
        assert abs(ydelse - Decimal("11078.10")) < Decimal(1), (
            f"ydelse {ydelse} should be ≈ 11.078,10"
        )

    def test_zero_rate_straight_line_2m5(self):
        """P=2.500.000, rate=0%, n=360 → ydelse = 2.500.000/360 = 6.944,44.

        With zero rate, annuity degenerates to straight-line amortization.
        ydelse == hovedstol / n exactly.
        """
        hovedstol = Decimal(2500000)
        n = 360
        ydelse = _annuity_payment(hovedstol, Decimal(0), n)
        assert ydelse == hovedstol / Decimal(n), (
            f"ydelse {ydelse} should equal {hovedstol / Decimal(n)}"
        )
        assert abs(ydelse - Decimal("6944.44")) < Decimal(1), (
            f"ydelse {ydelse} should be ≈ 6.944,44"
        )

    def test_large_rate_1m_at_10pct_30yr(self):
        """P=1.000.000, rate=10%, n=360 → ydelse > 8.775.

        At 10% annual on 1M, first-year interest ≈ 83.000, so ydelse must
        exceed 83.000/12 ≈ 6.917 + principal.
        """
        r = _monthly_rate(Decimal("0.10"))
        ydelse = _annuity_payment(Decimal(1000000), r, 360)
        assert ydelse > Decimal(8775), (
            f"ydelse {ydelse} should be > 8.775 at 10% on 1M over 30yr"
        )

    def test_short_term_500k_at_3pct_3yr(self):
        """P=500.000, rate=3%, n=36 → ydelse ≈ 14.540,60.

        Tolerance: ±1 kr for rounding.
        """
        r = _monthly_rate(Decimal("0.03"))
        ydelse = _annuity_payment(Decimal(500000), r, 36)
        assert abs(ydelse - Decimal("14540.60")) < Decimal(1), (
            f"ydelse {ydelse} should be ≈ 14.540,60"
        )


class TestAapFixedRate:
    """Verify ÅOP, an effective annual rate, for a 4% fixed-rate obligation."""

    def test_aap_effective_annual_matches_reference(self):
        """4% fixed obligation: effective annual ÅOP ≈ 5.57%.

        type=FIXED, rate=0.04, kurs=93.76, maturity=30,
        udstedelsesomkostninger_pct=0.017577, bidrag=0.0070
        provenu=1.965.428 → hovedstol≈2.137.000
        """
        spec = LoanSpec(
            component=LoanComponent.REALKREDIT,
            loan_type=LoanType.FIXED,
            rate=Decimal("0.04"),
            kurs=Decimal("93.76"),
            maturity_years=30,
            udstedelsesomkostninger_pct=Decimal("0.017577"),
            bidragssats=Decimal("0.0070"),
        )
        tax_rate = Decimal("0.336")
        provenu = Decimal(1965428)
        result = _compute_component(spec, provenu, tax_rate)

        ref = Decimal("0.0557")
        tol = Decimal("0.0005")
        assert abs(result.aap_before_tax - ref) < tol, (
            f"effective annual {result.aap_before_tax} should be within {tol} of {ref}"
        )

    def test_aap_above_effective_rate(self):
        """ÅOP > effective rate (rate + bidrag).

        Issue costs and bond discount push ÅOP above the raw rate + bidrag.
        """
        spec = LoanSpec(
            component=LoanComponent.REALKREDIT,
            loan_type=LoanType.FIXED,
            rate=Decimal("0.04"),
            kurs=Decimal("93.76"),
            maturity_years=30,
            udstedelsesomkostninger_pct=Decimal("0.017577"),
            bidragssats=Decimal("0.0070"),
        )
        tax_rate = Decimal("0.336")
        provenu = Decimal(1965428)
        result = _compute_component(spec, provenu, tax_rate)

        eff_rate = spec.rate + spec.bidragssats
        assert result.aap_before_tax > eff_rate, (
            f"ÅOP {result.aap_before_tax} should be > effective rate {eff_rate}"
        )

    def test_aap_par_loan_equals_eff_rate(self):
        """ÅOP for par loan (kurs=100, no issue costs) = effective rate."""
        spec = LoanSpec(
            component=LoanComponent.REALKREDIT,
            loan_type=LoanType.FIXED,
            rate=Decimal("0.04"),
            kurs=Decimal(100),
            maturity_years=30,
            udstedelsesomkostninger_pct=Decimal(0),
            bidragssats=Decimal("0.0070"),
        )
        tax_rate = Decimal("0.336")
        provenu = Decimal(2000000)
        result = _compute_component(spec, provenu, tax_rate)

        eff_rate = (1 + (spec.rate + spec.bidragssats) / 4) ** 4 - 1
        assert abs(result.aap_before_tax - eff_rate) < Decimal("0.001"), (
            f"ÅOP {result.aap_before_tax} should ≈ effective rate {eff_rate} "
            "for a par loan with no issue costs"
        )

    def test_aap_increases_with_issue_costs(self):
        """ÅOP increases when issue costs increase."""
        tax_rate = Decimal("0.336")
        provenu = Decimal(1965428)

        spec_low = LoanSpec(
            component=LoanComponent.REALKREDIT,
            loan_type=LoanType.FIXED,
            rate=Decimal("0.04"),
            kurs=Decimal("93.76"),
            maturity_years=30,
            udstedelsesomkostninger_pct=Decimal("0.01"),
            bidragssats=Decimal("0.0070"),
        )
        result_low = _compute_component(spec_low, provenu, tax_rate)

        spec_high = LoanSpec(
            component=LoanComponent.REALKREDIT,
            loan_type=LoanType.FIXED,
            rate=Decimal("0.04"),
            kurs=Decimal("93.76"),
            maturity_years=30,
            udstedelsesomkostninger_pct=Decimal("0.03"),
            bidragssats=Decimal("0.0070"),
        )
        result_high = _compute_component(spec_high, provenu, tax_rate)

        assert result_high.aap_before_tax > result_low.aap_before_tax, (
            f"ÅOP with high costs {result_high.aap_before_tax} should be > "
            f"ÅOP with low costs {result_low.aap_before_tax}"
        )


class TestPeriodeomkostningFormula:
    """Verify periodeomkostning = ydelse_total_after_tax + indfrielse - desired_provenu."""

    def test_periodeomkostning_formula_all_scenarios(self):
        """periodeomkostning == ydelse_total_after_tax + indfrielse - desired_provenu for all scenarios.

        Tolerance: ±1 kr for rounding.
        """
        result = calculate(PRESETS["default"])

        for alternative in result.alternatives:
            for row in alternative.scenarios:
                expected = (
                    row.ydelse_total_after_tax + row.indfrielse - result.desired_provenu
                )
                diff = row.periodeomkostning - expected
                assert abs(diff) < Decimal(1), (
                    f"Alternative '{alternative.label}', "
                    f"shock={row.rate_shock}: "
                    f"periodeomkostning={row.periodeomkostning} but "
                    f"ydelse_total_after_tax + indfrielse - provenu = {expected} "
                    f"(diff={diff})"
                )

    def test_periodeomkostning_formula_each_shock(self):
        """Verify the formula for each individual rate shock scenario."""
        result = calculate(PRESETS["default"])
        expected_shocks = [Decimal("-0.02"), Decimal(0), Decimal("0.02")]

        for alternative in result.alternatives:
            for row, expected_shock in zip(alternative.scenarios, expected_shocks):
                expected = (
                    row.ydelse_total_after_tax + row.indfrielse - result.desired_provenu
                )
                assert row.rate_shock == expected_shock, (
                    f"Expected shock {expected_shock}, got {row.rate_shock}"
                )
                assert abs(row.periodeomkostning - expected) < Decimal(1), (
                    f"shock={row.rate_shock}: "
                    f"periodeomkostning={row.periodeomkostning} != {expected}"
                )


# ─── Horizon and amortization checks ────────────────────────────────


_SHOCKS = [Decimal("-0.02"), Decimal(0), Decimal("0.02")]


class TestHorizonStructuralProperties:
    """Verify horizon analysis structural invariants.

    The default preset has three alternatives:
      0 — DESTR (flexlån, rate adjusts with shock)
      1 — F1 (flexlån, rate adjusts with shock)
      2 — 4% fixed obligation (rate fixed, only bond price changes)
    """

    @pytest.fixture(scope="class")
    @classmethod
    def result(cls):
        return calculate(PRESETS["default"])

    # ── Three rate shocks present ──────────────────────────────────

    def test_three_rate_shocks_present(self, result):
        """Every horizon analysis must have exactly 3 shocks: [-2%, 0, +2%]."""
        for alternative in result.alternatives:
            assert len(alternative.scenarios) == 3
            shocks = [s.rate_shock for s in alternative.scenarios]
            assert shocks == _SHOCKS

    # ── monthly_ydelse_start_after_tax identical across all shocks (every alternative) ─

    def test_ydelse_start_identical_across_shocks(self, result):
        """monthly_ydelse_start must be the same for all rate shocks because the rate
        change only takes effect after the period start."""
        for alternative in result.alternatives:
            starts = [s.monthly_ydelse_start_after_tax for s in alternative.scenarios]
            assert starts[0] == starts[1] == starts[2], (
                f"monthly_ydelse_start differs across shocks for {alternative.label}: {starts}"
            )

    # ── Flexlån alternatives (indices 0 and 1): variable-rate properties ─

    def test_flexlaan_ydelse_slut_ordering(self, result):
        """For flexlån, monthly_ydelse_end_after_tax must order: -2% < 0% < +2%."""
        for i in (0, 1):
            alternative = result.alternatives[i]
            by_shock = {s.rate_shock: s for s in alternative.scenarios}
            assert (
                by_shock[Decimal("-0.02")].monthly_ydelse_end_after_tax
                < by_shock[Decimal(0)].monthly_ydelse_end_after_tax
            )
            assert (
                by_shock[Decimal(0)].monthly_ydelse_end_after_tax
                < by_shock[Decimal("0.02")].monthly_ydelse_end_after_tax
            )

    def test_flexlaan_restgaeld_ordering(self, result):
        """For flexlån, restgæld must order: -2% < 0% < +2% (lower rate →
        more principal paid down)."""
        for i in (0, 1):
            alternative = result.alternatives[i]
            by_shock = {s.rate_shock: s for s in alternative.scenarios}
            assert by_shock[Decimal("-0.02")].restgaeld < by_shock[Decimal(0)].restgaeld
            assert by_shock[Decimal(0)].restgaeld < by_shock[Decimal("0.02")].restgaeld

    def test_flexlaan_afdrag_ordering(self, result):
        """For flexlån, afdrag must order: -2% > 0% > +2% (lower rate →
        larger principal payments)."""
        for i in (0, 1):
            alternative = result.alternatives[i]
            by_shock = {s.rate_shock: s for s in alternative.scenarios}
            assert (
                by_shock[Decimal("-0.02")].afdrag_total
                > by_shock[Decimal(0)].afdrag_total
            )
            assert (
                by_shock[Decimal(0)].afdrag_total
                > by_shock[Decimal("0.02")].afdrag_total
            )

    def test_flexlaan_indfrielse_near_restgaeld(self, result):
        """For flexlån, indfrielse ≈ restgæld (par redemption, within 5%)."""
        for i in (0, 1):
            alternative = result.alternatives[i]
            for row in alternative.scenarios:
                ratio = abs(row.indfrielse - row.restgaeld) / row.restgaeld
                assert ratio < Decimal("0.05"), (
                    f"Alt {i} shock {row.rate_shock}: indfrielse {row.indfrielse} "
                    f"differs from restgaeld {row.restgaeld} by {ratio:.2%}"
                )

    # ── Fixed-rate alternative (index 2): rate-invariant properties ──

    def test_fixed_ydelse_slut_same_across_shocks(self, result):
        """Fixed-rate monthly_ydelse_end_after_tax must be identical across all shocks."""
        alternative = result.alternatives[2]
        slut = [s.monthly_ydelse_end_after_tax for s in alternative.scenarios]
        assert slut[0] == slut[1] == slut[2], (
            f"Fixed-rate monthly_ydelse_end_after_tax differs across shocks: {slut}"
        )

    def test_fixed_rente_total_same_across_shocks(self, result):
        """Fixed-rate rente_total must be identical across all shocks
        (same amortization schedule)."""
        alternative = result.alternatives[2]
        rente = [s.rente_and_bidrag_total_after_tax for s in alternative.scenarios]
        assert rente[0] == rente[1] == rente[2], (
            f"Fixed-rate rente_total differs across shocks: {rente}"
        )

    def test_fixed_afdrag_total_same_across_shocks(self, result):
        """Fixed-rate afdrag_total must be identical across all shocks."""
        alternative = result.alternatives[2]
        afdrag = [s.afdrag_total for s in alternative.scenarios]
        assert afdrag[0] == afdrag[1] == afdrag[2], (
            f"Fixed-rate afdrag_total differs across shocks: {afdrag}"
        )

    def test_fixed_restgaeld_same_across_shocks(self, result):
        """Fixed-rate restgæld must be identical across all shocks."""
        alternative = result.alternatives[2]
        restgaeld = [s.restgaeld for s in alternative.scenarios]
        assert restgaeld[0] == restgaeld[1] == restgaeld[2], (
            f"Fixed-rate restgæld differs across shocks: {restgaeld}"
        )

    def test_fixed_indfrielseskurs_ordering(self, result):
        """Fixed-rate indfrielseskurs must order: -2% > 0% > +2% (bond price falls
        when rates rise)."""
        alternative = result.alternatives[2]
        by_shock = {s.rate_shock: s for s in alternative.scenarios}
        assert (
            by_shock[Decimal("-0.02")].indfrielseskurs
            > by_shock[Decimal(0)].indfrielseskurs
        )
        assert (
            by_shock[Decimal(0)].indfrielseskurs
            > by_shock[Decimal("0.02")].indfrielseskurs
        )

    def test_fixed_indfrielse_ordering(self, result):
        """Fixed-rate indfrielse must order: -2% > 0% > +2% (bond price rises
        when rates fall → more expensive to redeem)."""
        alternative = result.alternatives[2]
        by_shock = {s.rate_shock: s for s in alternative.scenarios}
        assert by_shock[Decimal("-0.02")].indfrielse > by_shock[Decimal(0)].indfrielse
        assert by_shock[Decimal(0)].indfrielse > by_shock[Decimal("0.02")].indfrielse

    def test_fixed_periodeomkostning_ordering(self, result):
        """Fixed-rate periodeomkostning must order: -2% > 0% > +2% (redeeming
        at a high bond price is expensive)."""
        alternative = result.alternatives[2]
        by_shock = {s.rate_shock: s for s in alternative.scenarios}
        assert (
            by_shock[Decimal("-0.02")].periodeomkostning
            > by_shock[Decimal(0)].periodeomkostning
        )
        assert (
            by_shock[Decimal(0)].periodeomkostning
            > by_shock[Decimal("0.02")].periodeomkostning
        )


class TestHorizonFormulaConsistency:
    """Verify that every horizon scenario row satisfies the defining formulas:

    periodeomkostning = ydelse_total + indfrielse − desired_provenu
    ydelse_total     = rente_total + afdrag_total
    """

    @pytest.fixture(scope="class")
    @classmethod
    def result(cls):
        return calculate(PRESETS["default"])

    def test_periodeomkostning_formula(self, result):
        """periodeomkostning == ydelse_total + indfrielse − desired_provenu
        (within 1 kr rounding)."""
        for alternative in result.alternatives:
            for row in alternative.scenarios:
                expected = (
                    row.ydelse_total_after_tax + row.indfrielse - result.desired_provenu
                )
                assert abs(row.periodeomkostning - expected) < Decimal(1), (
                    f"{alternative.label} shock {row.rate_shock}: "
                    f"periodeomkostning {row.periodeomkostning} != {expected}"
                )

    def test_ydelse_total_formula(self, result):
        """ydelse_total == rente_total + afdrag_total (within 1 kr rounding)."""
        for alternative in result.alternatives:
            for row in alternative.scenarios:
                expected = row.rente_and_bidrag_total_after_tax + row.afdrag_total
                assert abs(row.ydelse_total_after_tax - expected) < Decimal(1), (
                    f"{alternative.label} shock {row.rate_shock}: "
                    f"ydelse_total {row.ydelse_total_after_tax} != {expected}"
                )


class TestAmortizationScheduleInvariants:
    """Verify amortization schedule structural invariants for each
    alternative in the default preset."""

    @pytest.fixture(scope="class")
    @classmethod
    def result(cls):
        return calculate(PRESETS["default"])

    def test_first_year_restgaeld_below_hovedstol(self, result):
        """After year 1, restgæld < total hovedstol (principal is paid down)."""
        for i, alt in enumerate(result.alternatives):
            assert alt.years[0].restgaeld < alt.total_hovedstol, (
                f"Alt {i} ({alt.label}): year-1 restgæld {alt.years[0].restgaeld} "
                f">= hovedstol {alt.total_hovedstol}"
            )

    def test_sum_afdrag_equals_hovedstol(self, result):
        """Sum of all years' afdrag must equal total hovedstol (within 1 kr)."""
        for i, alt in enumerate(result.alternatives):
            total_afdrag = sum(y.afdrag for y in alt.years)
            assert abs(total_afdrag - alt.total_hovedstol) < Decimal(1), (
                f"Alt {i} ({alt.label}): sum(afdrag) {total_afdrag} "
                f"!= hovedstol {alt.total_hovedstol}"
            )

    def test_final_year_restgaeld_near_zero(self, result):
        """Final year restgæld must be < 1 kr (loan fully amortized)."""
        for i, alt in enumerate(result.alternatives):
            assert alt.years[-1].restgaeld < Decimal(1), (
                f"Alt {i} ({alt.label}): final restgæld {alt.years[-1].restgaeld} >= 1"
            )

    def test_interest_decreases_year2_vs_year1(self, result):
        """Interest (rente) in year 2 must be < year 1 (decreasing annuity)."""
        for i, alt in enumerate(result.alternatives):
            assert alt.years[1].rente_before_tax < alt.years[0].rente_before_tax, (
                f"Alt {i} ({alt.label}): year-2 rente {alt.years[1].rente_before_tax} "
                f">= year-1 rente {alt.years[0].rente_before_tax}"
            )

    def test_schedule_length_30_years(self, result):
        """Amortization schedule must have 30 years (±1)."""
        for i, alt in enumerate(result.alternatives):
            assert abs(len(alt.years) - 30) <= 1, (
                f"Alt {i} ({alt.label}): {len(alt.years)} years, expected 30 ± 1"
            )

    def test_hovedstol_matches_schedule_basis(self, result):
        """total_hovedstol from calculate() must match the amortization
        schedule's implied hovedstol (sum of afdrag + final restgæld)."""
        for i, alt in enumerate(result.alternatives):
            implied = sum(y.afdrag for y in alt.years) + alt.years[-1].restgaeld
            assert abs(implied - alt.total_hovedstol) < Decimal(1), (
                f"Alt {i} ({alt.label}): schedule implied hovedstol {implied} "
                f"!= calculate() hovedstol {alt.total_hovedstol}"
            )

    def test_after_tax_columns_add_up(self, result):
        for alt in result.alternatives:
            for y in alt.years:
                total = y.rente_after_tax + y.bidrag_after_tax + y.afdrag
                assert round(total, 6) == round(y.ydelse_after_tax, 6)

    def test_bank_loan_covers_a_par_capped_realkredit_loan(self):
        """The cap makes the realkredit loan smaller and the bank loan larger."""
        loan = dict(rate=Decimal("0.036"), maturity_years=30, loan_type=LoanType.F1)
        inp = _make_single_alt()
        inp = inp.model_copy(
            update={
                "alternatives": [
                    FinancingAlternative(
                        label="A",
                        components=[
                            LoanSpec(
                                component=LoanComponent.REALKREDIT,
                                udstedelsesomkostninger_pct=Decimal("0.0177"),
                                provenu_share=Decimal("0.8"),
                                par_cap=True,
                                **loan,
                            ),
                            LoanSpec(
                                component=LoanComponent.BANK,
                                provenu_share=Decimal("0.2"),
                                **loan,
                            ),
                        ],
                    )
                ]
            }
        )
        alt = calculate(inp).alternatives[0]
        assert alt.components[0].par_capped
        assert abs(sum(y.afdrag for y in alt.years) - alt.total_hovedstol) < 1


# ─── Parameterized reference comparison tests ────────────────────────
#
# Append one dict to REFERENCE_CASES to add a reference case. The
# parametrized test methods auto-generate test IDs for every (case × metric).


def _rente_and_afdrag(year):
    """The level part of a year's ydelse; bidrag falls with the restgæld."""
    return year.ydelse_before_tax - year.bidrag_before_tax


def _horizon_row(result, alt_index, shock):
    """Extract a single horizon scenario row by rate_shock value."""
    alternative = result.alternatives[alt_index]
    return next(s for s in alternative.scenarios if s.rate_shock == shock)


# "F1 oktober" and the like name the month of the refinancing. For the April 2023
# cases the date is inferred: 1 July 2023 fits the reference values best.
def _dec2026_fixed_case(
    case_id: str,
    loan: dict,
    *,
    provenu: int,
    udstedelsesomkostninger: int,
    hovedstol: int,
    ydelse: int,
    aap: str,
    ydelse_after_tax: tuple[int, int],
    rente: int,
    afdrag: int,
    ydelse_total: int,
    restgaeld: int,
    indfrielseskurs: tuple[str, str, str],
    indfrielse: tuple[int, int, int],
    periodeomkostning: tuple[int, int, int],
    omkostninger_at_plus_2: int,
) -> dict:
    """A fixed-rate loan from 27 December 2026, with its indfrielse (issue #62).

    The tuples are at -2%, 0% and +2%. A renteændring does not change the payments
    of these loans. The indfrielse and its kurs include omkostninger;
    omkostninger_at_plus_2 are the omkostninger after tax at +2%. At -2% boligregner.dk
    adds a differencerente (at most 891 kr.) that the engine does not have.
    """
    start, end = map(Decimal, ydelse_after_tax)

    def shocked(i: int) -> dict:
        return {
            "monthly_ydelse_start_after_tax": start,
            "monthly_ydelse_end_after_tax": end,
            "rente_and_bidrag_total_after_tax": Decimal(rente),
            "afdrag_total": Decimal(afdrag),
            "ydelse_total_after_tax": Decimal(ydelse_total),
            "restgaeld": Decimal(restgaeld),
            "indfrielse": Decimal(indfrielse[i]),
            "periodeomkostning": Decimal(periodeomkostning[i]),
        }

    return {
        "id": case_id,
        "input": CalculatorInput(
            desired_provenu=Decimal(provenu),
            start_date=date(2026, 12, 27),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label=case_id,
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            udstedelsesomkostninger_kr=Decimal(udstedelsesomkostninger),
                            bidragssats=Decimal("0.0070"),
                            **loan,
                        )
                    ],
                )
            ],
        ),
        "expected": {
            "hovedstol": Decimal(hovedstol),
            "ydelse": Decimal(ydelse),
            "aap": Decimal(aap),
            "horizon_0pct": {
                "ydelse_start": start,
                "ydelse_slut": end,
                "rente": Decimal(rente),
                "afdrag": Decimal(afdrag),
                "ydelse": Decimal(ydelse_total),
                "restgaeld": Decimal(restgaeld),
                "indfrielse": Decimal(indfrielse[1]),
                "periodeomkostning": Decimal(periodeomkostning[1]),
            },
            "horizon_-2pct": shocked(0),
            "horizon_+2pct": shocked(2)
            | {"indfrielsesomkostninger_after_tax": Decimal(omkostninger_at_plus_2)},
            "horizon_indfrielseskurs": {
                shock: Decimal(kurs)
                for shock, kurs in zip(
                    (Decimal("-0.02"), Decimal(0), Decimal("0.02")), indfrielseskurs
                )
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0002"),
            "ydelse": Decimal("0.0012"),
            "aap": Decimal("0.0003"),
            "horizon_ydelse_start": Decimal("0.0015"),
            "horizon_ydelse_slut": Decimal("0.0025"),
            "horizon_rente": Decimal("0.002"),
            "horizon_afdrag": Decimal("0.004"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.001"),
            "horizon_indfrielse": Decimal("0.0011"),
            "horizon_periodeomkostning": Decimal("0.006"),
            # Percentage points of kurs
            "horizon_indfrielseskurs": Decimal("0.2"),
            "horizon_monthly_ydelse_start_after_tax_shocked": Decimal("0.0015"),
            "horizon_monthly_ydelse_end_after_tax_shocked": Decimal("0.0025"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.002"),
            "horizon_afdrag_total_shocked": Decimal("0.004"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.002"),
            "horizon_restgaeld_shocked": Decimal("0.001"),
            "horizon_indfrielse_shocked": Decimal("0.0021"),
            "horizon_periodeomkostning_shocked": Decimal("0.0175"),
            # The kontantlån has tax that we cannot explain: 4,200 kr. of 235,499
            "horizon_indfrielsesomkostninger_after_tax_shocked": Decimal("0.018"),
        },
    }


REFERENCE_CASES: list[dict] = [
    # ── Oct 2026: 2.5M provenu, pure realkredit ───────────────────
    #
    # Bidrag is tax-deductible for all loan types.
    # rente_and_bidrag_total_after_tax = (interest + bidrag) × (1 − tax_rate). The site appears to
    # use this flat rate without the yearly limit, so every case asks for FLAT.
    # ── F1 oktober, 31-yr flexlån ──────────────────────────────────
    {
        "id": "f1_oct",
        "input": CalculatorInput(
            desired_provenu=Decimal(2500643),
            start_date=date(2026, 10, 10),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F1,
                            rate_fixed_until=date(2027, 10, 1),
                            rate=Decimal("0.0308"),
                            kurs=Decimal("98.26"),
                            maturity_years=31,
                            udstedelsesomkostninger_kr=Decimal(44357),
                            bidragssats=Decimal("0.0095"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2545000),  # exact
            "ydelse": Decimal(12665),  # monthly before tax
            "aap": Decimal("0.0436"),  # effective annual ÅOP
            "horizon_0pct": {
                "rente": Decimal(331263),
                "afdrag": Decimal(261976),
                "ydelse": Decimal(593239),
                "restgaeld": Decimal(2283024),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(470123),
                "afdrag_total": Decimal(201768),
                "ydelse_total_after_tax": Decimal(671892),
                "restgaeld": Decimal(2343232),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(197262),
                "afdrag_total": Decimal(336167),
                "ydelse_total_after_tax": Decimal(533429),
                "restgaeld": Decimal(2208833),
            },
        },
        "tol": {
            "hovedstol": None,  # exact
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.03"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.02"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_afdrag_total_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── 4% fixed-rate obligation, 30-yr ───────────────────────────
    {
        "id": "fixed_4pct",
        "input": CalculatorInput(
            desired_provenu=Decimal(2500154),
            start_date=date(2026, 10, 10),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="4% fixed",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.04"),
                            kurs=Decimal("93.84"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(45867),
                            bidragssats=Decimal("0.0070"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2716000),
            "ydelse": Decimal(14573),  # monthly before tax
            "aap": Decimal("0.0556"),  # effective annual ÅOP
            "horizon_0pct": {
                "rente": Decimal(404778),
                "afdrag": Decimal(259674),
                "ydelse": Decimal(664452),
                "restgaeld": Decimal(2456326),
            },
            # Fixed-rate: all scenarios identical (rate doesn't shock)
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(404778),
                "afdrag_total": Decimal(259674),
                "ydelse_total_after_tax": Decimal(664452),
                "restgaeld": Decimal(2456326),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(404778),
                "afdrag_total": Decimal(259674),
                "ydelse_total_after_tax": Decimal(664452),
                "restgaeld": Decimal(2456326),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_afdrag": Decimal("0.01"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.002"),
            "horizon_afdrag_total_shocked": Decimal("0.01"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.002"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── F5 januar, 30-yr flexlån ──────────────────────────────────
    {
        "id": "f5_jan",
        "input": CalculatorInput(
            desired_provenu=Decimal(2500133),
            start_date=date(2026, 10, 10),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F5",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F5,
                            rate_fixed_until=date(2031, 1, 1),
                            rate=Decimal("0.0348"),
                            kurs=Decimal("91.30"),
                            maturity_years=Decimal("30.5"),
                            udstedelsesomkostninger_kr=Decimal(46867),
                            bidragssats=Decimal("0.0095"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2547000),  # exact
            "ydelse": Decimal(13395),  # monthly before tax
            "aap": Decimal("0.0472"),  # effective annual ÅOP
            "horizon_0pct": {
                "rente": Decimal(357317),
                "afdrag": Decimal(259824),
                "ydelse": Decimal(617141),
                "restgaeld": Decimal(2287176),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(382379),
                "afdrag_total": Decimal(248287),
                "ydelse_total_after_tax": Decimal(630666),
                "restgaeld": Decimal(2298713),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(332681),
                "afdrag_total": Decimal(274116),
                "ydelse_total_after_tax": Decimal(606797),
                "restgaeld": Decimal(2272884),
            },
        },
        "tol": {
            "hovedstol": None,  # exact
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.02"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.02"),
            "horizon_restgaeld": Decimal("0.003"),
            # F5 shocked: wider tolerance — rate-reset timing differs.
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_afdrag_total_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── Oct 2026: 6.5M provenu, pure realkredit ───────────────────
    # ── F1 oktober, 31-yr, 6.5M provenu ───────────────────────────
    {
        "id": "f1_oct_6m",
        "input": CalculatorInput(
            desired_provenu=Decimal(6500770),
            start_date=date(2026, 10, 10),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F1,
                            rate_fixed_until=date(2027, 10, 1),
                            rate=Decimal("0.0308"),
                            kurs=Decimal("98.26"),
                            maturity_years=31,
                            udstedelsesomkostninger_kr=Decimal(104230),
                            bidragssats=Decimal("0.0095"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(6605000),  # exact
            "ydelse": Decimal(32869),  # monthly before tax
            "aap": Decimal("0.0435"),
            "horizon_0pct": {
                "rente": Decimal(859723),
                "afdrag": Decimal(679902),
                "ydelse": Decimal(1539625),
                "restgaeld": Decimal(5925098),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(1220104),
                "afdrag_total": Decimal(523646),
                "ydelse_total_after_tax": Decimal(1743750),
                "restgaeld": Decimal(6081354),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(511951),
                "afdrag_total": Decimal(872449),
                "ydelse_total_after_tax": Decimal(1384400),
                "restgaeld": Decimal(5732551),
            },
        },
        "tol": {
            "hovedstol": None,  # exact
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.03"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.02"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_afdrag_total_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── 1% deep-discount bond, 30-yr, 6.5M ──────────────────────────
    {
        "id": "fixed_1pct_6m",
        "input": CalculatorInput(
            desired_provenu=Decimal(6500818),
            start_date=date(2026, 10, 10),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="1% fixed",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            coupon_rate=Decimal("0.01"),
                            rate=Decimal("0.0443"),  # market yield
                            kurs=Decimal("64.03"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(150182),
                            bidragssats=Decimal("0.0070"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(6651000),
            "ydelse": Decimal(37368),  # monthly before tax
            "aap": Decimal("0.0545"),
            "horizon_0pct": {
                "rente": Decimal(1085590),
                "afdrag": Decimal(595223),
                "ydelse": Decimal(1680813),
                "restgaeld": Decimal(6055777),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.002"),
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_afdrag": Decimal("0.01"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
        },
    },
    # ── CITA 30, 6.5M provenu ────────────────────────────────────
    # margin=0 — HTML only shows total rate. Wider rente tolerance.
    {
        "id": "cita_30_6m",
        "input": CalculatorInput(
            desired_provenu=Decimal(6500495),
            start_date=date(2026, 10, 10),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="CITA",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.CITA,
                            reference_rate=Decimal("0.0269"),
                            margin=Decimal("0"),
                            kurs=Decimal("100.13"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(102544),
                            bidragssats=Decimal("0.0085"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(6601000),
            "ydelse": Decimal(31454),  # monthly before tax
            "aap": Decimal("0.0370"),
            "horizon_0pct": {
                "rente": Decimal(723935),
                "afdrag": Decimal(771641),
                "ydelse": Decimal(1495576),
                "restgaeld": Decimal(5829359),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.03"),  # wider due to unknown margin split
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.02"),
            "horizon_restgaeld": Decimal("0.003"),
        },
    },
    # ── April 2023 session ──────────────────────────────────────────
    # ── F1 flexlån, 20 år ──────────────────────────────────────────
    {
        "id": "apr2023_f1_20",
        "input": CalculatorInput(
            desired_provenu=Decimal(2658833),
            start_date=date(2023, 4, 22),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1 20",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F1,
                            rate_fixed_until=date(2023, 7, 1),
                            rate=Decimal("0.0373"),
                            kurs=Decimal("99.03"),
                            maturity_years=Decimal("20.5"),
                            udstedelsesomkostninger_kr=Decimal(12167),
                            bidragssats=Decimal("0.0038"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2671000),  # exact
            "ydelse": Decimal(16464),  # monthly-equiv
            "aap": Decimal("0.0418"),  # effective annual
            "horizon_0pct": {
                "rente": Decimal(331746),
                "afdrag": Decimal(481117),
                "ydelse": Decimal(812863),
                "restgaeld": Decimal(2189883),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(175997),
                "afdrag_total": Decimal(566662),
                "ydelse_total_after_tax": Decimal(742658),
                "restgaeld": Decimal(2104338),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(494353),
                "afdrag_total": Decimal(403897),
                "ydelse_total_after_tax": Decimal(898250),
                "restgaeld": Decimal(2267103),
            },
        },
        "tol": {
            "hovedstol": None,  # exact
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0015"),  # ~0.05 pp
            "horizon_rente": Decimal("0.03"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.025"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_afdrag_total_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── F1 flexlån, 25 år ──────────────────────────────────────────
    {
        "id": "apr2023_f1_25",
        "input": CalculatorInput(
            desired_provenu=Decimal(2658833),
            start_date=date(2023, 4, 22),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1 25",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F1,
                            rate_fixed_until=date(2023, 7, 1),
                            rate=Decimal("0.0373"),
                            kurs=Decimal("99.03"),
                            maturity_years=Decimal("25.5"),
                            udstedelsesomkostninger_kr=Decimal(12167),
                            bidragssats=Decimal("0.0038"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2671000),  # exact
            "ydelse": Decimal(14432),  # monthly-equiv
            "aap": Decimal("0.0416"),  # effective annual
            "horizon_0pct": {
                "rente": Decimal(338759),
                "afdrag": Decimal(348699),
                "ydelse": Decimal(687458),
                "restgaeld": Decimal(2322301),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(179530),
                "afdrag_total": Decimal(434658),
                "ydelse_total_after_tax": Decimal(614188),
                "restgaeld": Decimal(2236342),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(504541),
                "afdrag_total": Decimal(275103),
                "ydelse_total_after_tax": Decimal(779643),
                "restgaeld": Decimal(2395897),
            },
        },
        "tol": {
            "hovedstol": None,
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.03"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.025"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_afdrag_total_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── F1 flexlån, 30 år ──────────────────────────────────────────
    {
        "id": "apr2023_f1_30",
        "input": CalculatorInput(
            desired_provenu=Decimal(2658833),
            start_date=date(2023, 4, 22),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1 30",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F1,
                            rate_fixed_until=date(2023, 7, 1),
                            rate=Decimal("0.0373"),
                            kurs=Decimal("99.03"),
                            maturity_years=Decimal("30.5"),
                            udstedelsesomkostninger_kr=Decimal(12167),
                            bidragssats=Decimal("0.0038"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2671000),  # exact
            "ydelse": Decimal(13106),  # monthly-equiv
            "aap": Decimal("0.0415"),  # effective annual
            "horizon_0pct": {
                "rente": Decimal(343340),
                "afdrag": Decimal(262206),
                "ydelse": Decimal(605546),
                "restgaeld": Decimal(2408794),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(181880),
                "afdrag_total": Decimal(346672),
                "ydelse_total_after_tax": Decimal(528553),
                "restgaeld": Decimal(2324328),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(510994),
                "afdrag_total": Decimal(193875),
                "ydelse_total_after_tax": Decimal(704869),
                "restgaeld": Decimal(2477125),
            },
        },
        "tol": {
            "hovedstol": None,
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.03"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.025"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_afdrag_total_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── Fast 5 % obligation, 20 år ──────────────────────────────────
    {
        "id": "apr2023_fast5_20",
        "input": CalculatorInput(
            desired_provenu=Decimal(2658348),
            start_date=date(2023, 4, 22),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="Fast 5% 20",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.05"),
                            kurs=Decimal("99.52"),
                            maturity_years=20,
                            udstedelsesomkostninger_kr=Decimal(12166),
                            bidragssats=Decimal("0.0033"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2686000),  # ~2 000 kr off (rounding)
            "ydelse": Decimal(18508),  # monthly-equiv
            "aap": Decimal("0.0557"),  # effective annual
            "horizon_0pct": {
                "rente": Decimal(439464),
                "afdrag": Decimal(445289),
                "ydelse": Decimal(884753),
                "restgaeld": Decimal(2240711),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "ydelse": Decimal("0.01"),
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
        },
    },
    # ── Fast 5 % obligation, 21 år ──────────────────────────────────
    {
        "id": "apr2023_fast5_21",
        "input": CalculatorInput(
            desired_provenu=Decimal(2658891),
            start_date=date(2023, 4, 22),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="Fast 5% 21",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.05"),
                            kurs=Decimal("98.52"),
                            maturity_years=21,
                            udstedelsesomkostninger_kr=Decimal(12167),
                            bidragssats=Decimal("0.0033"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2714000),
            "ydelse": Decimal(18203),
            "aap": Decimal("0.0569"),
            "horizon_0pct": {
                "rente": Decimal(446754),
                "afdrag": Decimal(416262),
                "ydelse": Decimal(863016),
                "restgaeld": Decimal(2297738),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "ydelse": Decimal("0.01"),
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
        },
    },
    # ── Fast 5 % obligation, 22 år ──────────────────────────────────
    {
        "id": "apr2023_fast5_22",
        "input": CalculatorInput(
            desired_provenu=Decimal(2658891),
            start_date=date(2023, 4, 22),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="Fast 5% 22",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.05"),
                            kurs=Decimal("98.52"),
                            maturity_years=22,
                            udstedelsesomkostninger_kr=Decimal(12167),
                            bidragssats=Decimal("0.0033"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2714000),
            "ydelse": Decimal(17755),
            "aap": Decimal("0.0568"),
            "horizon_0pct": {
                "rente": Decimal(449197),
                "afdrag": Decimal(385912),
                "ydelse": Decimal(835109),
                "restgaeld": Decimal(2328088),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "ydelse": Decimal("0.01"),
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
        },
    },
    # ── Fast 5 % obligation, 23 år ──────────────────────────────────
    {
        "id": "apr2023_fast5_23",
        "input": CalculatorInput(
            desired_provenu=Decimal(2658891),
            start_date=date(2023, 4, 22),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="Fast 5% 23",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.05"),
                            kurs=Decimal("98.52"),
                            maturity_years=23,
                            udstedelsesomkostninger_kr=Decimal(12167),
                            bidragssats=Decimal("0.0033"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2714000),
            "ydelse": Decimal(17349),
            "aap": Decimal("0.0567"),
            "horizon_0pct": {
                "rente": Decimal(451408),
                "afdrag": Decimal(358445),
                "ydelse": Decimal(809853),
                "restgaeld": Decimal(2355555),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "ydelse": Decimal("0.01"),
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
        },
    },
    # ── Fast 5 % obligation, 25 år ──────────────────────────────────
    {
        "id": "apr2023_fast5_25",
        "input": CalculatorInput(
            desired_provenu=Decimal(2658530),
            start_date=date(2023, 4, 22),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="Fast 5% 25",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.05"),
                            kurs=Decimal("98.83"),
                            maturity_years=25,
                            udstedelsesomkostninger_kr=Decimal(12166),
                            bidragssats=Decimal("0.0033"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2705000),
            "ydelse": Decimal(16590),
            "aap": Decimal("0.0563"),
            "horizon_0pct": {
                "rente": Decimal(453736),
                "afdrag": Decimal(309739),
                "ydelse": Decimal(763475),
                "restgaeld": Decimal(2395261),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "ydelse": Decimal("0.01"),
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
        },
    },
    # ── Fast 5 % obligation, 30 år ──────────────────────────────────
    {
        "id": "apr2023_fast5_30",
        "input": CalculatorInput(
            desired_provenu=Decimal(2658530),
            start_date=date(2023, 4, 22),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="Fast 5% 30",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.05"),
                            kurs=Decimal("98.83"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(12166),
                            bidragssats=Decimal("0.0033"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2705000),
            "ydelse": Decimal(15291),
            "aap": Decimal("0.0560"),
            "horizon_0pct": {
                "rente": Decimal(460815),
                "afdrag": Decimal(221792),
                "ydelse": Decimal(682607),
                "restgaeld": Decimal(2483208),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "ydelse": Decimal("0.01"),
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
        },
    },
    # ── Samlet F1 T-lån, 21 år ──────────────────────────────────────
    # T-lån: fixed ydelse, variable duration.  fixed_monthly_ydelse is the PDF
    # monthly ydelse excluding bidrag.  ÅOP tolerance 1pp (bidrag
    # on declining balance approximates boligregner.dk's method).
    {
        "id": "apr2023_tlaan_21",
        "input": CalculatorInput(
            desired_provenu=Decimal(4371947),
            start_date=date(2023, 4, 24),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1 T 21",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.T,
                            rate_fixed_until=date(2023, 7, 1),
                            rate=Decimal("0.0372"),
                            kurs=Decimal("99.05"),
                            maturity_years=Decimal("30.5"),
                            udstedelsesomkostninger_kr=Decimal(81053),
                            bidragssats=Decimal("0.0048"),
                            fixed_monthly_ydelse=Decimal("25861.80"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(4453000),  # exact
            "ydelse": Decimal(27643),  # monthly-equiv, exact
            "aap": Decimal("0.0444"),  # effective annual (engine ~0.0452)
            "horizon_0pct": {
                "rente": Decimal(564768),
                "afdrag": Decimal(799207),
                "ydelse": Decimal(1363974),
                "restgaeld": Decimal(3653793),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(298312),
                "afdrag_total": Decimal(1196309),
                "ydelse_total_after_tax": Decimal(1494621),
                "restgaeld": Decimal(3256691),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(858092),
                "afdrag_total": Decimal(361905),
                "ydelse_total_after_tax": Decimal(1219997),
                "restgaeld": Decimal(4091095),
            },
        },
        "tol": {
            "hovedstol": None,  # exact
            "ydelse": Decimal("0.001"),  # exact match
            "aap": Decimal("0.0015"),  # ~0.08 pp off (bidrag on declining balance)
            "horizon_rente": Decimal("0.03"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.025"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_afdrag_total_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── Samlet F1 T-lån, 22 år ──────────────────────────────────────
    {
        "id": "apr2023_tlaan_22",
        "input": CalculatorInput(
            desired_provenu=Decimal(4371947),
            start_date=date(2023, 4, 24),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1 T 22",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.T,
                            rate_fixed_until=date(2023, 7, 1),
                            rate=Decimal("0.0372"),
                            kurs=Decimal("99.05"),
                            maturity_years=Decimal("30.5"),
                            udstedelsesomkostninger_kr=Decimal(81053),
                            bidragssats=Decimal("0.0048"),
                            fixed_monthly_ydelse=Decimal("24472.80"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(4453000),
            "ydelse": Decimal(26254),
            "aap": Decimal("0.0442"),
        },
        "tol": {
            "hovedstol": None,
            "ydelse": Decimal("0.001"),
            "aap": Decimal("0.0015"),
        },
    },
    # ── Samlet F1 T-lån, 23 år ──────────────────────────────────────
    {
        "id": "apr2023_tlaan_23",
        "input": CalculatorInput(
            desired_provenu=Decimal(4371947),
            start_date=date(2023, 4, 24),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1 T 23",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.T,
                            rate_fixed_until=date(2023, 7, 1),
                            rate=Decimal("0.0372"),
                            kurs=Decimal("99.05"),
                            maturity_years=Decimal("30.5"),
                            udstedelsesomkostninger_kr=Decimal(81053),
                            bidragssats=Decimal("0.0048"),
                            fixed_monthly_ydelse=Decimal("23944.80"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(4453000),
            "ydelse": Decimal(25726),
            "aap": Decimal("0.0441"),
        },
        "tol": {
            "hovedstol": None,
            "ydelse": Decimal("0.001"),
            "aap": Decimal("0.0015"),
        },
    },
    # ── Samlet F1 T-lån, 24 år ──────────────────────────────────────
    {
        "id": "apr2023_tlaan_24",
        "input": CalculatorInput(
            desired_provenu=Decimal(4371947),
            start_date=date(2023, 4, 24),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1 T 24",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.T,
                            rate_fixed_until=date(2023, 7, 1),
                            rate=Decimal("0.0371"),
                            kurs=Decimal("99.05"),
                            maturity_years=Decimal("30.5"),
                            udstedelsesomkostninger_kr=Decimal(81053),
                            bidragssats=Decimal("0.0048"),
                            fixed_monthly_ydelse=Decimal("23272.80"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(4453000),
            "ydelse": Decimal(25054),
            "aap": Decimal("0.0440"),
        },
        "tol": {
            "hovedstol": None,
            "ydelse": Decimal("0.001"),
            "aap": Decimal("0.0015"),
        },
    },
    # ── Samlet F1 T-lån, 25 år ──────────────────────────────────────
    {
        "id": "apr2023_tlaan_25",
        "input": CalculatorInput(
            desired_provenu=Decimal(4371947),
            start_date=date(2023, 4, 24),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1 T 25",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.T,
                            rate_fixed_until=date(2023, 7, 1),
                            rate=Decimal("0.0371"),
                            kurs=Decimal("99.05"),
                            maturity_years=Decimal("30.5"),
                            udstedelsesomkostninger_kr=Decimal(81053),
                            bidragssats=Decimal("0.0048"),
                            fixed_monthly_ydelse=Decimal("22807.80"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(4453000),
            "ydelse": Decimal(24589),
            "aap": Decimal("0.0440"),
        },
        "tol": {
            "hovedstol": None,
            "ydelse": Decimal("0.001"),
            "aap": Decimal("0.0015"),
        },
    },
    # ── Samlet F1 T-lån, 30 år ──────────────────────────────────────
    {
        "id": "apr2023_tlaan_30",
        "input": CalculatorInput(
            desired_provenu=Decimal(4371947),
            start_date=date(2023, 4, 24),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1 T 30",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.T,
                            rate_fixed_until=date(2023, 7, 1),
                            rate=Decimal("0.0371"),
                            kurs=Decimal("99.05"),
                            maturity_years=Decimal("30.5"),
                            udstedelsesomkostninger_kr=Decimal(81053),
                            bidragssats=Decimal("0.0048"),
                            fixed_monthly_ydelse=Decimal("20400.80"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(4453000),
            "ydelse": Decimal(22182),
            "aap": Decimal("0.0436"),
        },
        "tol": {
            "hovedstol": None,
            "ydelse": Decimal("0.001"),
            "aap": Decimal("0.0015"),
        },
    },
    # ── fixed_5pct_15yr_afr ──
    {
        "id": "fixed_5pct_15yr_afr",
        "input": CalculatorInput(
            desired_provenu=Decimal(3500342),
            start_date=date(2026, 10, 11),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="FIXED",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.05"),
                            kurs=Decimal("99.82"),
                            maturity_years=15,
                            udstedelsesomkostninger_kr=Decimal(58555),
                            bidragssats=Decimal("0.0095"),
                            interest_only_years=10,
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(3569000),
            "aap": Decimal("0.0632"),
            "horizon_0pct": {
                "rente": Decimal(704254),
                "ydelse": Decimal(704254),
                "restgaeld": Decimal(3569000),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(704254),
                "ydelse_total_after_tax": Decimal(704254),
                "restgaeld": Decimal(3569000),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(704254),
                "ydelse_total_after_tax": Decimal(704254),
                "restgaeld": Decimal(3569000),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.002"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.002"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── fixed_5pct_20yr_afr ──
    {
        "id": "fixed_5pct_20yr_afr",
        "input": CalculatorInput(
            desired_provenu=Decimal(3500342),
            start_date=date(2026, 10, 11),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="FIXED",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.05"),
                            kurs=Decimal("99.82"),
                            maturity_years=20,
                            udstedelsesomkostninger_kr=Decimal(58555),
                            bidragssats=Decimal("0.0095"),
                            interest_only_years=10,
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(3569000),
            "aap": Decimal("0.0629"),
            "horizon_0pct": {
                "rente": Decimal(704254),
                "ydelse": Decimal(704254),
                "restgaeld": Decimal(3569000),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(704254),
                "ydelse_total_after_tax": Decimal(704254),
                "restgaeld": Decimal(3569000),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(704254),
                "ydelse_total_after_tax": Decimal(704254),
                "restgaeld": Decimal(3569000),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.002"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.002"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── fixed_5pct_30yr_afr ──
    {
        "id": "fixed_5pct_30yr_afr",
        "input": CalculatorInput(
            desired_provenu=Decimal(12000480),
            start_date=date(2026, 10, 11),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="FIXED",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.05"),
                            kurs=Decimal("99.82"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(183931),
                            bidragssats=Decimal("0.0095"),
                            interest_only_years=10,
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(12219000),
            "aap": Decimal("0.0624"),
            "horizon_0pct": {
                "rente": Decimal(2411118),
                "ydelse": Decimal(2411118),
                "restgaeld": Decimal(12219000),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(2411118),
                "ydelse_total_after_tax": Decimal(2411118),
                "restgaeld": Decimal(12219000),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(2411118),
                "ydelse_total_after_tax": Decimal(2411118),
                "restgaeld": Decimal(12219000),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.002"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.002"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── fixed_5pct_premium ──
    {
        "id": "fixed_5pct_premium",
        "input": CalculatorInput(
            desired_provenu=Decimal(2500848),
            start_date=date(2026, 10, 11),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="FIXED",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.05"),
                            kurs=Decimal("100.39"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(43626),
                            bidragssats=Decimal("0.007"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2537000),
            "ydelse": Decimal(15123),
            "aap": Decimal("0.0597"),
            "horizon_0pct": {
                "rente": Decimal(461727),
                "afdrag": Decimal(207748),
                "ydelse": Decimal(669475),
                "restgaeld": Decimal(2329252),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(461727),
                "afdrag_total": Decimal(207748),
                "ydelse_total_after_tax": Decimal(669475),
                "restgaeld": Decimal(2329252),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(461727),
                "afdrag_total": Decimal(207748),
                "ydelse_total_after_tax": Decimal(669475),
                "restgaeld": Decimal(2329252),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0003"),
            "horizon_rente": Decimal("0.002"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.002"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.002"),
            "horizon_afdrag_total_shocked": Decimal("0.02"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.002"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── cita_30 ──
    {
        "id": "cita_30",
        "input": CalculatorInput(
            desired_provenu=Decimal(2500085),
            start_date=date(2026, 10, 11),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="CITA",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.CITA,
                            reference_rate=Decimal("0.0269"),
                            margin=Decimal("0"),
                            kurs=Decimal("100.13"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(43700),
                            bidragssats=Decimal("0.0035"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2543000),
            "ydelse": Decimal(11058),
            "aap": Decimal("0.0319"),
            "horizon_0pct": {
                "rente": Decimal(239012),
                "afdrag": Decimal(297271),
                "ydelse": Decimal(536283),
                "restgaeld": Decimal(2245729),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(395819),
                "afdrag_total": Decimal(224177),
                "ydelse_total_after_tax": Decimal(619996),
                "restgaeld": Decimal(2318823),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(87164),
                "afdrag_total": Decimal(385359),
                "ydelse_total_after_tax": Decimal(472523),
                "restgaeld": Decimal(2157641),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.03"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.02"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_afdrag_total_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── cita_30_afr_12m ──
    {
        "id": "cita_30_afr_12m",
        "input": CalculatorInput(
            desired_provenu=Decimal(12000319),
            start_date=date(2026, 10, 11),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="CITA",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.CITA,
                            reference_rate=Decimal("0.0269"),
                            margin=Decimal("0"),
                            kurs=Decimal("100.13"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(183443),
                            bidragssats=Decimal("0.01"),
                            interest_only_years=10,
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(12180000),
            "aap": Decimal("0.0383"),
            "horizon_0pct": {
                "rente": Decimal(1472975),
                "ydelse": Decimal(1472975),
                "restgaeld": Decimal(12180000),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(2240706),
                "ydelse_total_after_tax": Decimal(2240706),
                "restgaeld": Decimal(12180000),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(709080),
                "ydelse_total_after_tax": Decimal(709080),
                "restgaeld": Decimal(12180000),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.0004"),  # the site rounds the kurs
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.03"),
            "horizon_ydelse": Decimal("0.02"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── f1_oct_afr_12m ──
    {
        "id": "f1_oct_afr_12m",
        "input": CalculatorInput(
            desired_provenu=Decimal(12000450),
            start_date=date(2026, 10, 11),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F1,
                            rate_fixed_until=date(2027, 10, 1),
                            rate=Decimal("0.0306"),
                            kurs=Decimal("98.26"),
                            maturity_years=31,
                            udstedelsesomkostninger_kr=Decimal(186550),
                            bidragssats=Decimal("0.006"),
                            interest_only_years=10,
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(12187000),
            "aap": Decimal("0.0393"),
            "horizon_0pct": {
                "rente": Decimal(1514409),
                "ydelse": Decimal(1514409),
                "restgaeld": Decimal(12187000),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(2194168),
                "ydelse_total_after_tax": Decimal(2194168),
                "restgaeld": Decimal(12187000),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(848166),
                "ydelse_total_after_tax": Decimal(848166),
                "restgaeld": Decimal(12187000),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.001"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.03"),
            "horizon_ydelse": Decimal("0.025"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── f1_oct_bidrag_0038 ──
    {
        "id": "f1_oct_bidrag_0038",
        "input": CalculatorInput(
            desired_provenu=Decimal(2500643),
            start_date=date(2026, 10, 11),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F1,
                            rate_fixed_until=date(2027, 10, 1),
                            rate=Decimal("0.0308"),
                            kurs=Decimal("98.26"),
                            maturity_years=31,
                            udstedelsesomkostninger_kr=Decimal(44357),
                            bidragssats=Decimal("0.0038"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2545000),
            "ydelse": Decimal(11456),
            "aap": Decimal("0.0377"),
            "horizon_0pct": {
                "rente": Decimal(285449),
                "afdrag": Decimal(261976),
                "ydelse": Decimal(547425),
                "restgaeld": Decimal(2283024),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(423872),
                "afdrag_total": Decimal(201768),
                "ydelse_total_after_tax": Decimal(625640),
                "restgaeld": Decimal(2343232),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(151996),
                "afdrag_total": Decimal(336167),
                "ydelse_total_after_tax": Decimal(488163),
                "restgaeld": Decimal(2208833),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.001"),
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.03"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.02"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_afdrag_total_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── f1_oct_bidrag_0060 ──
    {
        "id": "f1_oct_bidrag_0060",
        "input": CalculatorInput(
            desired_provenu=Decimal(2500643),
            start_date=date(2026, 10, 11),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F1",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F1,
                            rate_fixed_until=date(2027, 10, 1),
                            rate=Decimal("0.0308"),
                            kurs=Decimal("98.26"),
                            maturity_years=31,
                            udstedelsesomkostninger_kr=Decimal(44357),
                            bidragssats=Decimal("0.006"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2545000),
            "ydelse": Decimal(11923),
            "aap": Decimal("0.04"),
            "horizon_0pct": {
                "rente": Decimal(303132),
                "afdrag": Decimal(261976),
                "ydelse": Decimal(565108),
                "restgaeld": Decimal(2283024),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(441724),
                "afdrag_total": Decimal(201768),
                "ydelse_total_after_tax": Decimal(643492),
                "restgaeld": Decimal(2343232),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(169467),
                "afdrag_total": Decimal(336167),
                "ydelse_total_after_tax": Decimal(505634),
                "restgaeld": Decimal(2208833),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.001"),
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.03"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.02"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_afdrag_total_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── f3_oct_with_afdrag ──
    {
        "id": "f3_oct_with_afdrag",
        "input": CalculatorInput(
            desired_provenu=Decimal(2500175),
            start_date=date(2026, 10, 11),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F3",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F3,
                            rate_fixed_until=date(2029, 10, 1),
                            rate=Decimal("0.0331"),
                            kurs=Decimal("94.06"),
                            maturity_years=31,
                            udstedelsesomkostninger_kr=Decimal(45825),
                            bidragssats=Decimal("0.0045"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2546000),
            "ydelse": Decimal(11938),
            "aap": Decimal("0.0398"),
            "horizon_0pct": {
                "rente": Decimal(303296),
                "afdrag": Decimal(256331),
                "ydelse": Decimal(559627),
                "restgaeld": Decimal(2289669),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(370512),
                "afdrag_total": Decimal(226034),
                "ydelse_total_after_tax": Decimal(596546),
                "restgaeld": Decimal(2319966),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(237771),
                "afdrag_total": Decimal(293898),
                "ydelse_total_after_tax": Decimal(531669),
                "restgaeld": Decimal(2252102),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.001"),
            "ydelse": Decimal("0.02"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.02"),
            "horizon_afdrag": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.02"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_afdrag_total_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── f3_oct_afr ──
    {
        "id": "f3_oct_afr",
        "input": CalculatorInput(
            desired_provenu=Decimal(2500135),
            start_date=date(2026, 10, 11),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[
                FinancingAlternative(
                    label="F3",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F3,
                            rate_fixed_until=date(2029, 10, 1),
                            rate=Decimal("0.0329"),
                            kurs=Decimal("93.95"),
                            maturity_years=31,
                            udstedelsesomkostninger_kr=Decimal(45865),
                            bidragssats=Decimal("0.0065"),
                            interest_only_years=10,
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        ),
        "expected": {
            "hovedstol": Decimal(2546000),
            "aap": Decimal("0.0413"),
            "horizon_0pct": {
                "rente": Decimal(332819),
                "ydelse": Decimal(332819),
                "restgaeld": Decimal(2546000),
            },
            "horizon_+2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(404276),
                "ydelse_total_after_tax": Decimal(404276),
                "restgaeld": Decimal(2546000),
            },
            "horizon_-2pct": {
                "rente_and_bidrag_total_after_tax": Decimal(262777),
                "ydelse_total_after_tax": Decimal(262777),
                "restgaeld": Decimal(2546000),
            },
        },
        "tol": {
            "hovedstol": Decimal("0.001"),
            "aap": Decimal("0.0015"),
            "horizon_rente": Decimal("0.02"),
            "horizon_ydelse": Decimal("0.02"),
            "horizon_restgaeld": Decimal("0.003"),
            "horizon_rente_and_bidrag_total_after_tax_shocked": Decimal("0.04"),
            "horizon_ydelse_total_after_tax_shocked": Decimal("0.035"),
            "horizon_restgaeld_shocked": Decimal("0.005"),
        },
    },
    # ── Fixed-rate loans with their indfrielse, 5.5M, 27 Dec 2026 (#62) ──
    _dec2026_fixed_case(
        "dec2026_fast4_30",
        dict(rate=Decimal("0.04"), kurs=Decimal("96.04"), maturity_years=30),
        provenu=5500719,
        udstedelsesomkostninger=90858,
        hovedstol=5828000,
        ydelse=31271,
        aap="0.0532",
        ydelse_after_tax=(23602, 23967),
        rente=869943,
        afdrag=558181,
        ydelse_total=1428124,
        restgaeld=5269819,
        indfrielseskurs=("100.04", "97.26", "84.26"),
        indfrielse=(5271710, 5125588, 4440198),
        periodeomkostning=(1199114, 1052993, 367602),
        omkostninger_at_plus_2=9861,
    ),
    _dec2026_fixed_case(
        "dec2026_fast3_20",
        dict(rate=Decimal("0.03"), kurs=Decimal("91.83"), maturity_years=20),
        provenu=5500521,
        udstedelsesomkostninger=94252,
        hovedstol=6099000,
        ydelse=37444,
        aap="0.0501",
        ydelse_after_tax=(31126, 31613),
        rente=681247,
        afdrag=1202423,
        ydelse_total=1883669,
        restgaeld=4896577,
        indfrielseskurs=("100.03", "94.27", "83.63"),
        indfrielse=(4898142, 4615932, 4094876),
        periodeomkostning=(1281290, 999080, 478024),
        omkostninger_at_plus_2=9171,
    ),
    _dec2026_fixed_case(
        "dec2026_kontant4_30",
        dict(
            rate=Decimal("0.0435"),
            coupon_rate=Decimal("0.04"),
            kurs=Decimal("96.04"),
            maturity_years=30,
        ),
        provenu=5500151,
        udstedelsesomkostninger=90849,
        hovedstol=5591000,
        ydelse=31130,
        aap="0.0530",
        ydelse_after_tax=(23231, 23606),
        rente=898268,
        afdrag=507883,
        ydelse_total=1406150,
        restgaeld=5083117,
        indfrielseskurs=("103.70", "100.83", "91.78"),
        indfrielse=(5271165, 5125059, 4665378),
        periodeomkostning=(1177165, 1031059, 571378),
        omkostninger_at_plus_2=235499,
    ),
]


def _ref_case_ids():
    return [c["id"] for c in REFERENCE_CASES]


def _ref_case_params():
    """Convert REFERENCE_CASES to pytest.param objects with skip marks."""
    params = []
    for case in REFERENCE_CASES:
        marks = []
        if "skip" in case:
            marks.append(pytest.mark.skip(reason=case["skip"]))
        params.append(pytest.param(case, id=case["id"], marks=marks))
    return params


class TestReferenceComparison:
    """Parameterized reference comparison.

    Each (case × metric) pair is a separate test ID. To add a new
    reference case, append one dict to REFERENCE_CASES.
    """

    # ── Hovedstol ───────────────────────────────────────────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_hovedstol(self, ref_case):
        if "hovedstol" not in ref_case["expected"]:
            pytest.skip("no hovedstol reference for this case")
        result = calculate(ref_case["input"])
        actual = result.alternatives[0].total_hovedstol
        expected = ref_case["expected"]["hovedstol"]
        tol = ref_case["tol"].get("hovedstol")
        if tol is None:
            assert actual == expected, (
                f"{ref_case['id']}: hovedstol {actual} should be exactly {expected}"
            )
        else:
            assert abs(actual - expected) / expected < tol, (
                f"{ref_case['id']}: hovedstol {actual} should be within "
                f"{tol * 100}% of {expected}"
            )

    # ── Ydelse (monthly-equivalent) ────────────────────────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_ydelse(self, ref_case):
        if "ydelse" not in ref_case["expected"]:
            pytest.skip("no ydelse reference for this case")
        result = calculate(ref_case["input"])
        alt = result.alternatives[0]
        actual = alt.monthly_ydelse_before_tax
        expected = ref_case["expected"]["ydelse"]
        tol = ref_case["tol"]["ydelse"]
        assert abs(actual - expected) / expected < tol, (
            f"{ref_case['id']}: ydelse {actual} should be within "
            f"{tol * 100}% of {expected}"
        )

    # ── ÅOP (effective annual) ─────────────────────────────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_aap(self, ref_case):
        if "aap" not in ref_case["expected"]:
            pytest.skip("no aap reference for this case")
        result = calculate(ref_case["input"])
        alt = result.alternatives[0]
        actual = alt.aap_before_tax
        expected = ref_case["expected"]["aap"]
        tol = ref_case["tol"]["aap"]
        assert abs(actual - expected) < tol, (
            f"{ref_case['id']}: effective ÅOP {actual} should be within "
            f"{tol * 100:.1f}pp of {expected}"
        )

    # ── Horizon 0% shock: rente ────────────────────────────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_horizon_rente(self, ref_case):
        exp = ref_case["expected"].get("horizon_0pct", {})
        if "rente" not in exp:
            pytest.skip("no horizon rente reference for this case")
        result = calculate(ref_case["input"])
        row = _horizon_row(result, 0, Decimal(0))
        actual = row.rente_and_bidrag_total_after_tax
        expected = exp["rente"]
        tol = ref_case["tol"]["horizon_rente"]
        assert abs(actual - expected) / expected < tol, (
            f"{ref_case['id']}: horizon rente {actual} should be within "
            f"{tol * 100}% of {expected}"
        )

    # ── Horizon 0% shock: afdrag ───────────────────────────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_horizon_afdrag(self, ref_case):
        exp = ref_case["expected"].get("horizon_0pct", {})
        if "afdrag" not in exp:
            pytest.skip("no horizon afdrag reference for this case")
        result = calculate(ref_case["input"])
        row = _horizon_row(result, 0, Decimal(0))
        actual = row.afdrag_total
        expected = exp["afdrag"]
        tol = ref_case["tol"]["horizon_afdrag"]
        assert abs(actual - expected) / expected < tol, (
            f"{ref_case['id']}: horizon afdrag {actual} should be within "
            f"{tol * 100}% of {expected}"
        )

    # ── Horizon 0% shock: ydelse ───────────────────────────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_horizon_ydelse(self, ref_case):
        exp = ref_case["expected"].get("horizon_0pct", {})
        if "ydelse" not in exp:
            pytest.skip("no horizon ydelse reference for this case")
        result = calculate(ref_case["input"])
        row = _horizon_row(result, 0, Decimal(0))
        actual = row.ydelse_total_after_tax
        expected = exp["ydelse"]
        tol = ref_case["tol"]["horizon_ydelse"]
        assert abs(actual - expected) / expected < tol, (
            f"{ref_case['id']}: horizon ydelse {actual} should be within "
            f"{tol * 100}% of {expected}"
        )

    # ── Horizon 0% shock: restgaeld ────────────────────────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_horizon_restgaeld(self, ref_case):
        exp = ref_case["expected"].get("horizon_0pct", {})
        if "restgaeld" not in exp:
            pytest.skip("no horizon restgaeld reference for this case")
        result = calculate(ref_case["input"])
        row = _horizon_row(result, 0, Decimal(0))
        actual = row.restgaeld
        expected = exp["restgaeld"]
        tol = ref_case["tol"]["horizon_restgaeld"]
        assert abs(actual - expected) / expected < tol, (
            f"{ref_case['id']}: horizon restgaeld {actual} should be within "
            f"{tol * 100}% of {expected}"
        )

    # ── Horizon indfrielseskurs (fixed-rate only, all shocks) ─────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_horizon_indfrielseskurs(self, ref_case):
        gns_refs = ref_case["expected"].get("horizon_indfrielseskurs", {})
        if not gns_refs:
            pytest.skip("no horizon indfrielseskurs reference for this case")
        result = calculate(ref_case["input"])
        tol = ref_case["tol"]["horizon_indfrielseskurs"]
        for shock, expected in gns_refs.items():
            row = _horizon_row(result, 0, shock)
            actual = row.indfrielseskurs
            assert abs(actual - expected) < tol, (
                f"{ref_case['id']} shock={shock}: indfrielseskurs {actual} "
                f"should be within {tol}pp of {expected}"
            )

    # ── First ydelse with afdragsfrihed ────────────────────────────

    @pytest.mark.parametrize(
        "ref_case",
        [
            pytest.param(case, id=case["id"])
            for case in REFERENCE_CASES
            if case["input"].alternatives[0].components[0].interest_only_years
        ],
    )
    def test_interest_only_ydelse(self, ref_case):
        """The 5-year ydelse on boligregner.dk has no afdrag: 60 equal months."""
        alt = calculate(ref_case["input"]).alternatives[0]
        expected = ref_case["expected"]["horizon_0pct"]["ydelse"] / 60
        deviation = abs(alt.monthly_ydelse_after_tax - expected) / expected
        assert deviation < Decimal("0.025")

    # ── Horizon 0% shock: monthly_ydelse_start_after_tax ──────────────────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_horizon_ydelse_start(self, ref_case):
        exp = ref_case["expected"].get("horizon_0pct", {})
        if "ydelse_start" not in exp:
            pytest.skip(
                "no horizon monthly_ydelse_start_after_tax reference for this case"
            )
        result = calculate(ref_case["input"])
        row = _horizon_row(result, 0, Decimal(0))
        actual = row.monthly_ydelse_start_after_tax
        expected = exp["ydelse_start"]
        tol = ref_case["tol"]["horizon_ydelse_start"]
        assert abs(actual - expected) / expected < tol, (
            f"{ref_case['id']}: horizon monthly_ydelse_start_after_tax {actual} should be within "
            f"{tol * 100}% of {expected}"
        )

    # ── Horizon 0% shock: monthly_ydelse_end_after_tax ───────────────────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_horizon_ydelse_slut(self, ref_case):
        exp = ref_case["expected"].get("horizon_0pct", {})
        if "ydelse_slut" not in exp:
            pytest.skip(
                "no horizon monthly_ydelse_end_after_tax reference for this case"
            )
        result = calculate(ref_case["input"])
        row = _horizon_row(result, 0, Decimal(0))
        actual = row.monthly_ydelse_end_after_tax
        expected = exp["ydelse_slut"]
        tol = ref_case["tol"]["horizon_ydelse_slut"]
        assert abs(actual - expected) / expected < tol, (
            f"{ref_case['id']}: horizon monthly_ydelse_end_after_tax {actual} should be within "
            f"{tol * 100}% of {expected}"
        )

    # ── Horizon 0% shock: indfrielse ─────────────────────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_horizon_indfrielse(self, ref_case):
        exp = ref_case["expected"].get("horizon_0pct", {})
        if "indfrielse" not in exp:
            pytest.skip("no horizon indfrielse reference for this case")
        result = calculate(ref_case["input"])
        row = _horizon_row(result, 0, Decimal(0))
        actual = row.indfrielse
        expected = exp["indfrielse"]
        tol = ref_case["tol"]["horizon_indfrielse"]
        assert abs(actual - expected) / expected < tol, (
            f"{ref_case['id']}: horizon indfrielse {actual} should be within "
            f"{tol * 100}% of {expected}"
        )

    # ── Horizon 0% shock: periodeomkostning ──────────────────────

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_horizon_periodeomkostning(self, ref_case):
        exp = ref_case["expected"].get("horizon_0pct", {})
        if "periodeomkostning" not in exp:
            pytest.skip("no horizon periodeomkostning reference for this case")
        result = calculate(ref_case["input"])
        row = _horizon_row(result, 0, Decimal(0))
        actual = row.periodeomkostning
        expected = exp["periodeomkostning"]
        tol = ref_case["tol"]["horizon_periodeomkostning"]
        assert abs(actual - expected) / expected < tol, (
            f"{ref_case['id']}: horizon periodeomkostning {actual} "
            f"should be within {tol * 100}% of {expected}"
        )

    # ── Shocked scenarios: rente/afdrag/ydelse at +2% and -2% ──

    @pytest.mark.parametrize("ref_case", _ref_case_params())
    def test_horizon_shocked(self, ref_case):
        """Verify horizon metrics under +2% and -2% rate shocks.

        Cases with horizon_+2pct or horizon_-2pct keys are tested.
        Each shocked scenario can contain rente, afdrag, ydelse, and
        restgaeld references.
        """
        shock_refs = {
            Decimal("0.02"): ref_case["expected"].get("horizon_+2pct", {}),
            Decimal("-0.02"): ref_case["expected"].get("horizon_-2pct", {}),
        }
        if not any(shock_refs.values()):
            pytest.skip("no shocked horizon references for this case")
        result = calculate(ref_case["input"])
        for shock, exp_shock in shock_refs.items():
            if not exp_shock:
                continue
            row = _horizon_row(result, 0, shock)
            for metric, expected in exp_shock.items():
                tol_key = f"horizon_{metric}_shocked"
                tol = ref_case["tol"].get(tol_key, Decimal("0.20"))
                actual = getattr(row, metric)
                assert abs(actual - expected) / expected < tol, (
                    f"{ref_case['id']} shock={shock} {metric}: "
                    f"{actual} should be within {tol * 100}% of {expected}"
                )


# ── Cross-case ordering invariants (not parameterized) ─────────────


class TestReferenceOrdering:
    """Verify ordering invariants across reference alternatives.

    These tests build a single CalculatorInput with multiple alternatives
    and check that hovedstol and ÅOP are ordered correctly. They are NOT
    parameterized by REFERENCE_CASES because they test cross-case
    relationships, not per-case values.
    """

    def test_hovedstol_ordering(self):
        """Hovedstol ordering: F1 < F5 < 4% fixed.

        Lower price → larger discount → needs more hovedstol for same provenu.
        """
        inp = CalculatorInput(
            desired_provenu=Decimal(2500000),
            start_date=date(2026, 10, 10),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            alternatives=[
                FinancingAlternative(
                    label="F1",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F1,
                            rate=Decimal("0.0308"),
                            kurs=Decimal("98.26"),
                            maturity_years=31,
                            udstedelsesomkostninger_kr=Decimal(44357),
                            bidragssats=Decimal("0.0095"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
                FinancingAlternative(
                    label="F5",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F5,
                            rate=Decimal("0.0348"),
                            kurs=Decimal("91.30"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(46867),
                            bidragssats=Decimal("0.0095"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
                FinancingAlternative(
                    label="4% fixed",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.04"),
                            kurs=Decimal("93.84"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(45867),
                            bidragssats=Decimal("0.0070"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        )
        result = calculate(inp)
        h = [a.total_hovedstol for a in result.alternatives]
        assert h[0] < h[2], f"F1 hovedstol {h[0]} should be < fixed {h[2]}"
        assert h[1] < h[2], f"F5 hovedstol {h[1]} should be < fixed {h[2]}"

    def test_aap_ordering(self):
        """ÅOP ordering: F1 < F5 < 4% fixed.

        Higher rate + larger discount → higher ÅOP.
        """
        inp = CalculatorInput(
            desired_provenu=Decimal(2500000),
            start_date=date(2026, 10, 10),
            horizon_years=5,
            tax_rate=Decimal("0.336"),
            alternatives=[
                FinancingAlternative(
                    label="F1",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F1,
                            rate=Decimal("0.0308"),
                            kurs=Decimal("98.26"),
                            maturity_years=31,
                            udstedelsesomkostninger_kr=Decimal(44357),
                            bidragssats=Decimal("0.0095"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
                FinancingAlternative(
                    label="F5",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.F5,
                            rate=Decimal("0.0348"),
                            kurs=Decimal("91.30"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(46867),
                            bidragssats=Decimal("0.0095"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
                FinancingAlternative(
                    label="4% fixed",
                    components=[
                        LoanSpec(
                            component=LoanComponent.REALKREDIT,
                            loan_type=LoanType.FIXED,
                            rate=Decimal("0.04"),
                            kurs=Decimal("93.84"),
                            maturity_years=30,
                            udstedelsesomkostninger_kr=Decimal(45867),
                            bidragssats=Decimal("0.0070"),
                            provenu_share=Decimal(1),
                        ),
                    ],
                ),
            ],
        )
        result = calculate(inp)
        a = [a.aap_before_tax for a in result.alternatives]
        assert a[0] < a[1] < a[2], (
            f"ÅOP ordering should be F1 ({a[0]}) < F5 ({a[1]}) < fixed ({a[2]})"
        )


# ─── Tax deduction (rentefradrag) ────────────────────────────────────


class TestTaxDeduction:
    """The invented 5,000,000 kr. loan at 4% with 0.45% bidrag is interest-only,
    so every year of the first ten has 200,000 kr. interest and 22,500 kr.
    bidrag. The tax value per year is:

    one person   50,000 × 0.336 + 172,500 × 0.256 = 60,960 kr.
    couple      100,000 × 0.336 + 122,500 × 0.256 = 64,960 kr.
    flat        222,500 × 0.336                   = 74,760 kr.
    """

    @staticmethod
    def _loan(share="1", **overrides) -> LoanSpec:
        return LoanSpec(
            **{
                "component": LoanComponent.REALKREDIT,
                "loan_type": LoanType.F1,
                "rate": Decimal("0.04"),
                "maturity_years": 30,
                "bidragssats": Decimal("0.0045"),
                "interest_only_years": 10,
                "provenu_share": Decimal(share),
                **overrides,
            }
        )

    @staticmethod
    def _input(*loans, provenu=5_000_000, **overrides) -> CalculatorInput:
        return CalculatorInput(
            desired_provenu=Decimal(provenu),
            start_date=date(2026, 1, 1),
            alternatives=[FinancingAlternative(label="A", components=list(loans))],
            **overrides,
        )

    @staticmethod
    def _tax_value(result_part) -> Decimal:
        return (
            result_part.monthly_ydelse_before_tax - result_part.monthly_ydelse_after_tax
        )

    @pytest.mark.parametrize("ppy", [1, 4, 12])
    @pytest.mark.parametrize(
        ("tax", "tax_value"),
        [
            ({}, 60960),
            ({"tax_deduction": "one_person"}, 60960),
            ({"tax_deduction": "couple"}, 64960),
            ({"tax_deduction": "flat"}, 74760),
        ],
        ids=["default", "one_person", "couple", "flat"],
    )
    def test_across_limit_matches_hand_arithmetic(self, ppy, tax, tax_value):
        inp = self._input(self._loan(payments_per_year=ppy), **tax)
        result = calculate(inp)
        alt = result.alternatives[0]
        assert round(self._tax_value(alt) * 12, 6) == tax_value

        after_tax_cost = 222500 - tax_value
        row = _horizon_row(result, 0, Decimal(0))
        assert row.monthly_ydelse_start_after_tax == alt.monthly_ydelse_after_tax
        assert round(row.monthly_ydelse_end_after_tax * 12, 6) == after_tax_cost
        assert round(row.rente_and_bidrag_total_after_tax, 6) == 5 * after_tax_cost

        year = alt.years[0]
        assert round(year.bidrag_before_tax, 6) == 22500
        assert round(year.ydelse_after_tax, 6) == after_tax_cost

    def test_shock_moves_interest_across_limit(self):
        """2,000,000 kr.: 89,000 kr. per year at 4%, 129,000 kr. at 6%."""
        loan = self._loan()
        inp = self._input(loan, provenu=2_000_000, tax_deduction=TaxDeduction.COUPLE)
        loan.rate_fixed_until = inp.start_date
        result = calculate(inp)
        unchanged = _horizon_row(result, 0, Decimal(0))
        shocked = _horizon_row(result, 0, Decimal("0.02"))
        assert round(unchanged.rente_and_bidrag_total_after_tax, 6) == 5 * (
            89000 - 29904
        )
        assert round(shocked.rente_and_bidrag_total_after_tax, 6) == 5 * (
            129000 - 33600 - 7424
        )
        assert (
            round(shocked.monthly_ydelse_end_after_tax * 12, 6) == 129000 - 33600 - 7424
        )

    def test_limit_applies_to_each_year(self):
        """An amortizing loan that drops below the limit gets tax_rate from then on."""
        inp = self._input(
            self._loan(interest_only_years=0),
            provenu=2_500_000,
            tax_deduction=TaxDeduction.COUPLE,
        )
        years = calculate(inp).alternatives[0].years
        assert years[0].rente_before_tax + years[0].bidrag_before_tax > 100000
        assert years[-1].rente_before_tax + years[-1].bidrag_before_tax < 100000
        for y in years:
            deductible = y.rente_before_tax + y.bidrag_before_tax
            expected = deductible * Decimal("0.336") - max(
                deductible - 100000, Decimal(0)
            ) * Decimal("0.08")
            assert round(y.ydelse_before_tax - y.ydelse_after_tax, 6) == round(
                expected, 6
            )

        row = _horizon_row(calculate(inp), 0, Decimal(0))
        five_years = sum(y.ydelse_after_tax for y in years[:5])
        assert round(row.ydelse_total_after_tax, 6) == round(five_years, 6)

    def test_below_limit_all_choices_agree(self):
        """1,000,000 kr.: 44,500 kr. in the first year."""
        loan = self._loan(interest_only_years=0)
        one_person, couple, flat = (
            calculate(self._input(loan, provenu=1_000_000, tax_deduction=choice))
            for choice in TaxDeduction
        )
        totals = [
            r.alternatives[0].model_dump(exclude={"scenarios", "years"})
            for r in (one_person, couple, flat)
        ]
        assert totals[0] == totals[1] == totals[2]
        rows = [_horizon_row(r, 0, Decimal(0)) for r in (one_person, couple, flat)]
        assert rows[0] == rows[1] == rows[2]

    def test_rate_above_limit_is_never_negative(self):
        """50,000 × 0.05 = 2,500 kr.; the rest has no tax value."""
        alt = calculate(
            self._input(self._loan(), tax_rate=Decimal("0.05"))
        ).alternatives[0]
        assert round(self._tax_value(alt) * 12, 6) == 2500

    def test_two_loans_share_one_limit(self):
        """Realkredit 71,200 kr. (quarterly) + bank 54,000 kr. (monthly): each
        loan is below the limit, together they are 25,200 kr. above it."""
        inp = self._input(
            self._loan("0.64"),
            self._loan(
                "0.36",
                component=LoanComponent.BANK,
                rate=Decimal("0.06"),
                bidragssats=Decimal(0),
                payments_per_year=12,
            ),
            provenu=2_500_000,
            tax_deduction=TaxDeduction.COUPLE,
        )
        result = calculate(inp)
        alt = result.alternatives[0]
        realkredit, bank = (self._tax_value(comp) * 12 for comp in alt.components)
        total = Decimal("33600") + Decimal("25200") * Decimal("0.256")
        assert round(realkredit + bank, 6) == total
        assert round(realkredit / bank, 6) == round(Decimal(71200) / 54000, 6)
        assert alt.monthly_ydelse_after_tax == sum(
            c.monthly_ydelse_after_tax for c in alt.components
        )
        row = _horizon_row(result, 0, Decimal(0))
        assert round(row.rente_and_bidrag_total_after_tax, 6) == 5 * (125200 - total)

    def test_t_loan(self):
        """The fixed payment stays; only the tax value follows the limit."""
        loan = self._loan(
            loan_type=LoanType.T,
            interest_only_years=0,
            fixed_monthly_ydelse=Decimal(80000),
        )
        alt = calculate(
            self._input(loan, tax_deduction=TaxDeduction.COUPLE)
        ).alternatives[0]
        assert alt.monthly_ydelse_before_tax == 80000 + Decimal(22500) / 12
        assert round(self._tax_value(alt) * 12, 6) == 64960

    def test_mcp_tool_passes_the_choice_on(self):
        from boligregner.mcp_server import calculate_mortgage

        result = calculate_mortgage(
            preset="default", tax_deduction="couple", include_years=True
        )
        expected = calculate(
            PRESETS["default"].model_copy(update={"tax_deduction": TaxDeduction.COUPLE})
        )
        assert result == expected.model_dump(mode="json")


# ─── Payment period ──────────────────────────────────────────────────


class TestMonthlyYdelse:
    """Every ydelse is per month, whatever the loan's payments_per_year.

    The invented loans are interest-only at 4% + 0.6% bidrag, so the after-tax
    payment follows by hand: 1,200,000 kr. costs 55,200 kr. a year before tax.
    """

    @staticmethod
    def _loan(ppy, share="1", **overrides) -> LoanSpec:
        return LoanSpec(
            **{
                "component": LoanComponent.REALKREDIT,
                "loan_type": LoanType.F1,
                "rate": Decimal("0.04"),
                "maturity_years": 30,
                "bidragssats": Decimal("0.006"),
                "payments_per_year": ppy,
                "provenu_share": Decimal(share),
                **overrides,
            }
        )

    @staticmethod
    def _input(*loans) -> CalculatorInput:
        return CalculatorInput(
            desired_provenu=Decimal(1_200_000),
            start_date=date(2026, 1, 1),
            tax_deduction=TaxDeduction.FLAT,
            alternatives=[FinancingAlternative(label="A", components=list(loans))],
        )

    @pytest.mark.parametrize("ppy", [1, 4, 12])
    def test_twelve_months_equal_first_year_of_schedule(self, ppy):
        """Rente + afdrag is level; bidrag starts at 7,200 kr. a year and falls."""
        inp = self._input(self._loan(ppy))
        alt = calculate(inp).alternatives[0]
        year = alt.years[0]
        assert round(alt.monthly_ydelse_before_tax * 12 - 7200, 6) == round(
            _rente_and_afdrag(year), 6
        )

    @pytest.mark.parametrize("ppy", [1, 4, 12])
    def test_horizon_payments_are_monthly(self, ppy):
        inp = self._input(self._loan(ppy, interest_only_years=10))
        row = _horizon_row(calculate(inp), 0, Decimal(0))
        assert (
            round(row.monthly_ydelse_end_after_tax, 6)
            == Decimal(55200) * Decimal("0.664") / 12
        )

    def test_quarterly_and_monthly_loan_add_up(self):
        """Realkredit 960,000 kr. (quarterly) + bank 240,000 kr. (monthly)."""
        inp = self._input(
            self._loan(4, "0.8"),
            self._loan(12, "0.2", component=LoanComponent.BANK, bidragssats=Decimal(0)),
        )
        result = calculate(inp)
        alt = result.alternatives[0]
        quarterly = _annuity_payment(Decimal(960_000), Decimal("0.01"), 120) + 1440
        monthly = _annuity_payment(
            Decimal(240_000), _monthly_rate(Decimal("0.04")), 360
        )
        assert round(alt.monthly_ydelse_before_tax, 6) == round(
            quarterly / 3 + monthly, 6
        )

        # 960,000 kr. × 0.6% bidrag at the start of the year
        year = alt.years[0]
        assert round(alt.monthly_ydelse_before_tax * 12 - 5760, 6) == round(
            _rente_and_afdrag(year), 6
        )
        # 44,160 kr. + 9,600 kr. interest + bidrag at the start of the year
        tax_value = Decimal(53760) * Decimal("0.336") / 12
        assert (
            round(alt.monthly_ydelse_before_tax - alt.monthly_ydelse_after_tax, 6)
            == tax_value
        )
        row = _horizon_row(result, 0, Decimal(0))
        assert row.monthly_ydelse_start_after_tax == alt.monthly_ydelse_after_tax

    def test_fixed_ydelse_is_monthly(self):
        """8,000 kr./md is 24,000 kr. a quarter, and bidrag is 600 kr./md."""
        inp = self._input(
            self._loan(4, loan_type=LoanType.T, fixed_monthly_ydelse=Decimal(8000))
        )
        alt = calculate(inp).alternatives[0]
        assert alt.monthly_ydelse_before_tax == 8600
        assert alt.components[0].terminsydelse == 3 * 8600
        # ln(2) / ln(1.01) = 69.7 quarters
        assert alt.components[0].actual_maturity_years == Decimal("17.5")
        assert round(_rente_and_afdrag(alt.years[0]), 6) == 12 * 8000

    @pytest.mark.parametrize("ppy", [1, 4, 12])
    def test_terminsydelse_is_the_amount_per_payment(self, ppy):
        """Annuity of 1,200,000 kr. + bidrag of 7,200 kr. a year."""
        loan = calculate(self._input(self._loan(ppy))).alternatives[0].components[0]
        annuity = _annuity_payment(Decimal(1_200_000), Decimal("0.04") / ppy, 30 * ppy)
        assert loan.payments_per_year == ppy
        assert round(loan.terminsydelse, 6) == round(annuity + Decimal(7200) / ppy, 6)

    @pytest.mark.parametrize(
        "old_name", ["fixed_ydelse", "price", "issue_costs_pct", "redemption_price"]
    )
    def test_unknown_loan_field_is_rejected(self, old_name):
        """A misspelled or old name must not fall back to a default."""
        with pytest.raises(ValueError, match="Extra inputs are not permitted"):
            self._loan(4, **{old_name: Decimal(1)})


# ─── Bidrag ──────────────────────────────────────────────────────────


def test_bidrag_follows_the_restgaeld():
    """Bidrag falls with the restgæld, and ÅOP counts the same payments."""
    alt = calculate(
        CalculatorInput.model_validate(
            {
                "desired_provenu": 1_200_000,
                "start_date": "2026-10-02",
                "alternatives": [
                    {
                        "label": "A",
                        "components": [
                            {
                                "component": "realkredit",
                                "loan_type": "f1",
                                "rate": "0.04",
                                "bidragssats": "0.006",
                                "maturity_years": 10,
                                "payments_per_year": 1,
                            }
                        ],
                    }
                ],
            }
        )
    ).alternatives[0]
    restgaeld = [alt.total_hovedstol, *(y.restgaeld for y in alt.years)]
    for before, year in zip(restgaeld, alt.years):
        assert abs(year.bidrag_before_tax - before * Decimal("0.006")) < Decimal("0.01")
    # Without costs, ÅOP is rate + bidragssats
    assert abs(alt.aap_before_tax - Decimal("0.046")) < Decimal("1e-9")


# ─── The date of a rate change ───────────────────────────────────────


class TestRateFixedUntil:
    """A renteændring starts at the first refinancing or fixing after the start."""

    @staticmethod
    def _calculate(loan_type, until=None, start="2026-10-02", **overrides):
        loan = {
            "component": "realkredit",
            "loan_type": loan_type,
            "maturity_years": 30,
            "rate_fixed_until": until,
        }
        if loan_type in ("cita", "cibor", "destr"):
            loan |= {"reference_rate": "0.03", "margin": "0.005"}
        else:
            loan |= {"rate": "0.035"}
        if loan_type == "t":
            loan |= {"fixed_monthly_ydelse": "12000"}
        data = {
            "desired_provenu": 2_500_000,
            "start_date": start,
            "alternatives": [{"label": "A", "components": [loan | overrides]}],
        }
        return calculate(CalculatorInput.model_validate(data)).alternatives[0]

    @pytest.mark.parametrize(
        "loan_type, start, until",
        [
            ("f1", "2026-10-02", date(2027, 10, 2)),
            ("f3", "2026-10-02", date(2029, 10, 2)),
            ("f5", "2028-02-29", date(2033, 3, 1)),
            ("t", "2026-10-02", date(2027, 10, 2)),
            ("cita", "2026-10-02", date(2027, 1, 1)),
            ("cita", "2026-01-01", date(2026, 7, 1)),
            ("cibor", "2026-02-10", date(2026, 4, 1)),
            ("cibor", "2026-12-31", date(2027, 1, 1)),
            ("destr", "2026-10-02", None),
            ("fixed", "2026-10-02", None),
        ],
    )
    def test_default_date(self, loan_type, start, until):
        alt = self._calculate(loan_type, start=start)
        assert alt.components[0].rate_fixed_until == until

    def test_rente_does_not_change_before_the_date(self):
        """An F5 that is refinanced at the horizon has the same rente at every shock."""
        low, base, high = self._calculate("f5").scenarios
        assert (
            low.rente_and_bidrag_total_after_tax
            == base.rente_and_bidrag_total_after_tax
            == high.rente_and_bidrag_total_after_tax
        )
        # The payment after the horizon has the new rate
        assert (
            low.monthly_ydelse_end_after_tax
            < base.monthly_ydelse_end_after_tax
            < high.monthly_ydelse_end_after_tax
        )

    def test_earlier_date_gives_more_rente_at_a_higher_rate(self):
        dates = ["2026-10-02", "2028-10-01", "2030-10-01"]
        rente = [
            self._calculate("f5", until).scenarios[2].rente_and_bidrag_total_after_tax
            for until in dates
        ]
        assert rente == sorted(rente, reverse=True)
        assert len(set(rente)) == 3

    def test_tlaan_payment_rises_only_when_it_must(self):
        """At +2% the 12,000 kr. no longer pay off the debt in 30 years."""
        low, base, high = self._calculate("t").scenarios
        assert high.ydelse_total_after_tax > base.ydelse_total_after_tax
        assert low.restgaeld < base.restgaeld

    @pytest.mark.parametrize("loan_type", ["fixed", "destr"])
    def test_date_is_rejected_without_a_rate_period(self, loan_type):
        with pytest.raises(ValueError, match="rate_fixed_until is not for"):
            self._calculate(loan_type, "2027-01-01")

    def test_date_before_the_start_is_rejected(self):
        with pytest.raises(ValueError, match="is before start_date"):
            self._calculate("f1", "2026-10-01")


# ─── The end of a loan ───────────────────────────────────────────────


def _callable_bond(coupon: str, years: int, interest_only_years: int = 0):
    periods = list(
        _amortize(
            Decimal(100),
            [Decimal(coupon)] * (years * 4),
            4,
            interest_only_periods=interest_only_years * 4,
        )
    )
    return CallableBond(
        [rente + afdrag for rente, afdrag, _ in periods],
        [Decimal(100), *(restgaeld for _, _, restgaeld in periods)],
        payments_per_year=4,
    )


class TestKursOfAFixedLoan:
    """The rules of the price model in kurs.py, and what a redemption costs."""

    BONDS = [
        pytest.param(_callable_bond("0.04", 30), "96.04", id="4%"),
        pytest.param(_callable_bond("0.01", 30), "64.03", id="deep discount"),
        pytest.param(_callable_bond("0.05", 30), "100.39", id="above par"),
        pytest.param(_callable_bond("0.05", 30, 10), "99.82", id="afdragsfri"),
        pytest.param(_callable_bond("0", 20), "80", id="no coupon"),
    ]

    @pytest.mark.parametrize("bond, kurs", BONDS)
    def test_yield_at_issue_gives_the_kurs(self, bond, kurs):
        """Also when the yield is more than twice the coupon (1% at kurs 64)."""
        expected = min(Decimal(kurs), Decimal("99.99"))
        kurs_at_issue = bond.kurs(bond.yield_at_issue(Decimal(kurs)))
        assert abs(kurs_at_issue - expected) < Decimal("0.0001")

    @pytest.mark.parametrize("bond, kurs", BONDS)
    def test_kurs_falls_smoothly_from_par(self, bond, kurs):
        """Never above 100, never rising with the rate, and no jump, also at 0%."""
        bond_yield = bond.yield_at_issue(Decimal(kurs))
        prices = [
            bond.kurs(bond_yield + Decimal(bp) / 10000, payments_made=20)
            for bp in range(-300, 301, 10)
        ]
        assert max(prices) <= 100
        for before, after in zip(prices, prices[1:]):
            # 0.1 percentage point times a duration of at most 20 years
            assert 0 <= before - after < 2

    def test_an_obligation_is_capped_at_100_after_a_fall(self):
        bond = _callable_bond("0.04", 30)
        bond_yield = bond.yield_at_issue(Decimal("96.04"))
        assert bond.kurs(bond_yield - Decimal("0.02"), payments_made=20) == 100

    @pytest.mark.parametrize("coupon_rate", [None, Decimal("0.04")])
    def test_indfrielse_is_continuous_and_never_rises(self, coupon_rate):
        """With omkostninger and tax too, for both kinds of FIXED loan."""
        input = PRESETS["default"].model_copy(deep=True)
        input.alternatives = input.alternatives[2:]
        input.alternatives[0].components[0].coupon_rate = coupon_rate
        input.rate_shocks = [Decimal(bp) / 10000 for bp in range(-200, 201, 10)]
        indfrielser = [r.indfrielse for r in calculate(input).alternatives[0].scenarios]
        restgaeld = calculate(input).alternatives[0].scenarios[0].restgaeld
        for before, after in zip(indfrielser, indfrielser[1:]):
            assert 0 <= before - after < restgaeld * Decimal("0.02")

    def test_payoff_of_a_kontantlaan_follows_the_obligationsrestgaeld(self):
        """Redeemed at 100 it costs as much as the obligationslån behind it."""
        obligation, _, kontant = (
            calculate(case["input"]).alternatives[0].scenarios[0]
            for case in REFERENCE_CASES
            if case["id"].startswith("dec2026_")
        )
        assert kontant.restgaeld < obligation.restgaeld * Decimal("0.97")
        difference = abs(kontant.indfrielse - obligation.indfrielse)
        assert difference < obligation.indfrielse * Decimal("0.001")

    def test_kursgevinst_takes_away_the_tax_value_of_the_same_year(self):
        """50,000 kr. at 33.6%, and 25.6% above that."""
        tax = _TaxRule(Decimal("0.336"), Decimal(50000))
        gain = Decimal(100000)
        assert tax.tax_on_gain(gain, Decimal(200000)) == gain * Decimal("0.256")
        assert tax.tax_on_gain(gain, Decimal(120000)) == Decimal(
            70000 * Decimal("0.256") + 30000 * Decimal("0.336")
        )
        assert tax.tax_on_gain(gain, Decimal(0)) == gain * Decimal("0.336")

    def test_only_a_kontantlaan_pays_tax_on_the_kursgevinst(self):
        obligation, _, kontant = (
            calculate(case["input"]).alternatives[0].scenarios[2]
            for case in REFERENCE_CASES
            if case["id"].startswith("dec2026_")
        )
        assert obligation.indfrielsesomkostninger_after_tax < 10000
        assert kontant.indfrielsesomkostninger_after_tax > 200000


class TestIndfrielsesomkostninger:
    """What it costs to redeem a loan, and the tax when the home is sold."""

    @staticmethod
    def _scenario(loan, bank=None, shock="0.02", **input):
        loan = {"component": "realkredit", "maturity_years": 30} | loan
        components = [loan]
        if bank:
            components = [
                loan | {"provenu_share": "0.8"},
                {"component": "bank", "maturity_years": 30, "provenu_share": "0.2"}
                | bank,
            ]
        data = {
            "desired_provenu": 2_500_000,
            "start_date": "2026-12-27",
            "rate_shocks": [shock],
            "alternatives": [{"label": "A", "components": components}],
        }
        result = calculate(CalculatorInput.model_validate(data | input))
        return result.alternatives[0].scenarios[0]

    F1 = {"loan_type": "f1", "rate": "0.036"}
    CITA = {"loan_type": "cita", "reference_rate": "0.025", "margin": "0.002"}
    KONTANTLAAN = {
        "loan_type": "fixed",
        "rate": "0.0435",
        "coupon_rate": "0.04",
        "kurs": "96.04",
    }

    @pytest.mark.parametrize(
        "loan",
        [
            F1,
            CITA,
            {"loan_type": "t", "rate": "0.036", "fixed_monthly_ydelse": "12000"},
            {"loan_type": "destr", "reference_rate": "0.02", "margin": "0.002"},
        ],
        ids=lambda loan: loan["loan_type"],
    )
    def test_redemption_at_100_costs_only_the_gebyr(self, loan):
        row = self._scenario(loan)
        assert row.indfrielsesomkostninger_after_tax == 1000
        assert row.indfrielse == row.restgaeld + 1000

    def test_another_kurs_adds_kurtage(self):
        row = self._scenario(self.F1 | {"indfrielseskurs": "101"})
        amount = row.restgaeld * Decimal("1.01")
        assert row.indfrielsesomkostninger_after_tax == 1000 + amount * Decimal("0.002")

    def test_a_flexlaan_below_100_has_a_taxable_kursgevinst(self):
        """A flexlån is a kontantlån; CITA is an obligationslån, without this tax."""
        for loan, taxed in ((self.F1, True), (self.CITA, False)):
            loan = loan | {"indfrielseskurs": "98"}
            kept = self._scenario(loan, tax_deduction="flat")
            sold = self._scenario(loan, tax_deduction="flat", home_sold_at_horizon=True)
            tax = kept.indfrielse - sold.indfrielse
            gain = kept.restgaeld * Decimal("0.02")
            assert tax == pytest.approx(gain * Decimal("0.336") if taxed else 0)

    def test_a_sale_only_removes_the_tax_on_the_kursgevinst(self):
        kept = self._scenario(self.KONTANTLAAN)
        sold = self._scenario(self.KONTANTLAAN, home_sold_at_horizon=True)
        saved = kept.indfrielse - sold.indfrielse
        assert saved > 50_000
        assert kept.periodeomkostning - sold.periodeomkostning == pytest.approx(saved)
        # The gebyr and the kurtage stay
        assert 1000 < sold.indfrielsesomkostninger_after_tax < 10_000
        assert sold.restgaeld == kept.restgaeld

    def test_a_sale_changes_nothing_without_a_kursgevinst(self):
        for loan, shock in (
            ({"loan_type": "fixed", "rate": "0.04", "kurs": "96"}, "0.02"),
            (self.KONTANTLAAN, "-0.02"),
            (self.F1, "0.02"),
        ):
            assert self._scenario(loan, shock=shock) == self._scenario(
                loan, shock=shock, home_sold_at_horizon=True
            )

    @pytest.mark.parametrize("loan_type", ["f1", "fixed"])
    def test_a_bank_loan_adds_no_omkostninger(self, loan_type):
        row = self._scenario(self.F1, bank={"loan_type": loan_type, "rate": "0.05"})
        assert row.indfrielsesomkostninger_after_tax == 1000
        assert row.indfrielse == row.restgaeld + 1000


class TestLoanEndsWithinHorizon:
    """The horizon and the yearly table agree on a loan that is paid off early."""

    LOANS = {
        "fixed_at_horizon": {
            "loan_type": "fixed",
            "rate": "0.04",
            "maturity_years": 10,
        },
        "fixed_before_horizon": {
            "loan_type": "fixed",
            "rate": "0.04",
            "maturity_years": 5,
        },
        "f1_before_horizon": {"loan_type": "f1", "rate": "0.03", "maturity_years": 5},
        "tlaan_before_horizon": {
            "loan_type": "t",
            "rate": "0.03",
            "maturity_years": 30,
            "fixed_monthly_ydelse": "30000",
        },
    }

    @staticmethod
    def _calculate(loan, **input):
        data = {
            "desired_provenu": 2_500_000,
            "start_date": "2026-10-02",
            "horizon_years": 10,
            "alternatives": [
                {
                    "label": "A",
                    "components": [
                        {"component": "realkredit", "bidragssats": "0.006"} | loan
                    ],
                }
            ],
        }
        result = calculate(CalculatorInput.model_validate(data | input))
        return result.alternatives[0]

    @pytest.mark.parametrize("name", LOANS)
    @pytest.mark.parametrize("tax_deduction", ["flat", "one_person"])
    def test_horizon_matches_the_yearly_table(self, name, tax_deduction):
        alt = self._calculate(self.LOANS[name], tax_deduction=tax_deduction)
        scenario = next(s for s in alt.scenarios if s.rate_shock == 0)
        table = sum(y.ydelse_after_tax for y in alt.years[:10])
        assert abs(scenario.ydelse_total_after_tax - table) < Decimal("0.01")
        assert abs(scenario.afdrag_total - alt.total_hovedstol) < Decimal("0.01")

    @pytest.mark.parametrize("name", LOANS)
    def test_nothing_is_left_to_pay(self, name):
        for scenario in self._calculate(self.LOANS[name]).scenarios:
            assert scenario.restgaeld == 0
            assert scenario.indfrielse == 0
            assert scenario.monthly_ydelse_end_after_tax == 0

    def test_loan_without_a_provenu(self):
        alt = self._calculate(self.LOANS["fixed_at_horizon"], desired_provenu=0)
        assert alt.total_hovedstol == 0
        assert all(s.periodeomkostning == 0 for s in alt.scenarios)


# ─── Strict input ────────────────────────────────────────────────────


class TestStrictInput:
    """Input that would give a wrong result without a warning is an error."""

    @staticmethod
    def _data(**loan) -> dict:
        """The default preset as JSON, with changes to its first loan (DESTR)."""
        data = PRESETS["default"].model_dump(mode="json")
        data["alternatives"][0]["components"][0].update(loan)
        return data

    def test_preset_survives_json(self):
        assert CalculatorInput.model_validate(self._data()) == PRESETS["default"]

    @pytest.mark.parametrize("level", ["input", "alternative", "loan"])
    def test_unknown_field(self, level):
        data = self._data()
        alternative = data["alternatives"][0]
        target = {
            "input": data,
            "alternative": alternative,
            "loan": alternative["components"][0],
        }[level]
        target["horizon_year"] = 20
        with pytest.raises(ValueError, match="Extra inputs are not permitted"):
            CalculatorInput.model_validate(data)

    @pytest.mark.parametrize(
        "loan, message",
        [
            ({"provenu_share": "0.5"}, "must sum to 1, not 0.5"),
            ({"provenu_share": "1.1"}, "must sum to 1, not 1.1"),
            ({"udstedelsesomkostninger_kr": "1000"}, "not both"),
            ({"coupon_rate": "0.01"}, "coupon_rate is not for DESTR, only for FIXED"),
            ({"rate": "0.034"}, "rate is not for DESTR"),
            ({"margin": None}, "DESTR requires margin"),
            (
                {"loan_type": "f1", "reference_rate": None, "margin": None},
                "F1 requires rate",
            ),
        ],
    )
    def test_contradictory_loan(self, loan, message):
        with pytest.raises(ValueError, match=message):
            CalculatorInput.model_validate(self._data(**loan))

    @pytest.mark.parametrize("loan_type", LoanType)
    def test_fields_of_each_loan_type(self, loan_type):
        """LOAN_RULES decides which fields a type needs, allows and rejects."""
        values = {
            "rate": "0.03",
            "reference_rate": "0.03",
            "margin": "0.002",
            "fixed_monthly_ydelse": "12000",
            "rate_fixed_until": "2028-10-01",
            "coupon_rate": "0.02",
            "indfrielseskurs": "99",
        }
        rules = LOAN_RULES[loan_type]
        assert set(values) == set().union(*(r.fields for r in LOAN_RULES.values()))
        loan = {"component": "realkredit", "loan_type": loan_type, "maturity_years": 30}
        full = loan | {field: values[field] for field in rules.fields}
        LoanSpec.model_validate(full)
        for field in rules.required:
            with pytest.raises(ValueError, match=f"requires {field}"):
                LoanSpec.model_validate(full | {field: None})
        for field in set(values) - rules.fields:
            with pytest.raises(ValueError, match=f"{field} is not for"):
                LoanSpec.model_validate(full | {field: values[field]})

    @pytest.mark.parametrize(
        "ejendomsvaerdi, is_valid", [(3125000, True), (3000000, False)]
    )
    def test_missing_bank_loan(self, ejendomsvaerdi, is_valid):
        """Realkredit covers 80% of a private home; the provenu is 2,500,000 kr."""
        data = self._data()
        data |= {"ejendomsvaerdi": ejendomsvaerdi, "ejendomstype": "private"}
        if is_valid:
            result = calculate(CalculatorInput.model_validate(data))
            assert result.alternatives[0].total_kontant >= 2500000
        else:
            with pytest.raises(
                ValueError, match="'30 år DESTR' needs a bank loan of 100000 kr"
            ):
                CalculatorInput.model_validate(data)

    def test_bank_loan_covers_the_rest(self):
        data = self._data(provenu_share="0.8")
        data |= {"ejendomsvaerdi": 3000000, "ejendomstype": "private"}
        data["alternatives"] = data["alternatives"][:1]
        loans = data["alternatives"][0]["components"]
        loans.append({**loans[0], "component": "bank", "provenu_share": "0.2"})
        for loan in loans:
            loan["udstedelsesomkostninger_pct"] = 0
        result = calculate(CalculatorInput.model_validate(data))
        kontant = [c.kontant for c in result.alternatives[0].components]
        assert kontant == [2400000, 100000]

    def test_indfrielseskurs_of_a_fixed_loan(self):
        data = self._data()
        data["alternatives"][2]["components"][0]["indfrielseskurs"] = "99"
        with pytest.raises(ValueError, match="indfrielseskurs is not for FIXED"):
            CalculatorInput.model_validate(data)

    @pytest.mark.parametrize(
        "horizon_years, last_day", [(4, date(2032, 2, 28)), (5, date(2033, 2, 28))]
    )
    def test_start_on_29_february(self, horizon_years, last_day):
        data = self._data() | {
            "start_date": "2028-02-29",
            "horizon_years": horizon_years,
        }
        result = calculate(CalculatorInput.model_validate(data))
        assert result.horizon_date == last_day

    def test_shares_with_a_float_rounding_error(self):
        """The page calculates 1 - share in JavaScript, which gives such errors."""
        data = self._data(provenu_share=str(1 - 0.9))
        loans = data["alternatives"][0]["components"]
        loans.append({**loans[0], "component": "bank", "provenu_share": "0.9"})
        CalculatorInput.model_validate(data)


class TestMcpTool:
    @staticmethod
    def _call(**arguments):
        return asyncio.run(mcp.call_tool("calculate_mortgage", arguments))

    @pytest.mark.parametrize(
        "loan",
        [
            {"loan_type": "fixed", "rate": 0.04, "kurs": 94.52},
            {"loan_type": "f1", "rate": 0.036, "interest_only_years": 10},
            {"loan_type": "t", "rate": 0.036, "fixed_monthly_ydelse": 12000},
            {"loan_type": "cita", "reference_rate": 0.0315, "margin": 0.0025},
            {"loan_type": "cibor", "reference_rate": 0.0315, "margin": 0.0025},
            {"loan_type": "destr", "reference_rate": 0.0315, "margin": 0.0025},
        ],
        ids=lambda loan: loan["loan_type"],
    )
    def test_same_result_as_the_engine(self, loan):
        arguments = {
            "desired_provenu": 2500000.0,
            "start_date": "2026-10-02",
            "alternatives": [
                {
                    "label": "A",
                    "components": [
                        {"component": "realkredit", "maturity_years": 30, **loan}
                    ],
                }
            ],
        }
        expected = calculate(CalculatorInput.model_validate(arguments))
        result = self._call(**arguments, include_years=True).structured_content
        assert result == expected.model_dump(mode="json")

    def test_arguments_match_the_api(self):
        """The tool lists the fields of CalculatorInput by hand. Add new ones there."""
        (tool,) = [
            t for t in asyncio.run(mcp.list_tools()) if t.name == "calculate_mortgage"
        ]
        only_in_the_tool = {"preset", "include_years"}
        arguments = set(tool.input_schema["properties"]) - only_in_the_tool
        assert arguments == set(CalculatorInput.model_fields)

    @pytest.mark.parametrize(
        "name, value",
        [
            ("desired_provenu", 3000000),
            ("start_date", "2027-01-01"),
            ("horizon_years", 7),
            ("tax_rate", 0.25),
            ("tax_deduction", "couple"),
            ("rate_shocks", [0.01]),
        ],
    )
    def test_argument_reaches_the_engine(self, name, value):
        data = PRESETS["default"].model_dump() | {name: value}
        expected = calculate(CalculatorInput.model_validate(data))
        arguments = {"preset": "default", "include_years": True, name: value}
        result = self._call(**arguments).structured_content
        assert CalculatorResult.model_validate(result) == expected

    def test_argument_overrides_the_preset(self):
        expected = calculate(PRESETS["default"].model_copy(update={"horizon_years": 7}))
        result = self._call(
            preset="default", horizon_years=7, include_years=True
        ).structured_content
        assert result == expected.model_dump(mode="json")

    def test_years_are_left_out_by_default(self):
        expected = calculate(PRESETS["default"]).model_dump(mode="json")
        for alternative in expected["alternatives"]:
            del alternative["years"]
        assert self._call(preset="default").structured_content == expected

    @pytest.mark.parametrize(
        "arguments, message",
        [
            ({"preset": "default", "horizon_year": 20}, "Extra inputs"),
            ({"preset": "unknown"}, "Unknown preset"),
            ({"desired_provenu": 2500000}, "Field required"),
        ],
    )
    def test_mistake_is_an_error(self, arguments, message):
        with pytest.raises(ToolError, match=message):
            self._call(**arguments)
