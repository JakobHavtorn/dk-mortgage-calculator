"""The reference cases: inputs and results from boligregner.dk.

Data only. test_engine.py checks the engine against them, and
scripts/correctness_report.py prints the deviations. To add a case, append one dict
to REFERENCE_CASES: its id, its input, the expected values and their tolerances.
"""

from datetime import date
from decimal import Decimal

from boligregner.models import (
    CalculatorInput,
    FinancingAlternative,
    LoanComponent,
    LoanSpec,
    LoanType,
    TaxDeduction,
)


def horizon_row(result, alt_index, shock):
    """Extract a single horizon scenario row by rate_shock value."""
    alternative = result.alternatives[alt_index]
    return next(s for s in alternative.scenarios if s.rate_shock == shock)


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


# "F1 oktober" and the like name the month of the refinancing. For the April 2023
# cases the date is inferred: 1 July 2023 fits the reference values best.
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
