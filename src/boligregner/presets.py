"""Ready-made calculations: `PRESETS`, built from loan terms.

`build_default_preset()` builds the preset from any terms. The input models validate
the result, so terms that do not fit the loan type are an error. To use other terms,
replace those of one or more loan types:

    build_default_preset(
        DEFAULT_TERMS
        | {LoanType.F1: replace(DEFAULT_TERMS[LoanType.F1], rate=Decimal("0.025"))}
    )
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal

from .models import (
    CalculatorInput,
    FinancingAlternative,
    LoanComponent,
    LoanSpec,
    LoanType,
)


@dataclass(frozen=True)
class LoanTerms:
    """The terms that the market and the institute set for a loan type.

    The fields have the names and units of `LoanSpec`. `rate` is for FIXED, T and
    F1/F3/F5; `reference_rate` and `margin` are for CITA/CIBOR/DESTR.
    """

    bidragssats: Decimal
    udstedelsesomkostninger_pct: Decimal
    kurs: Decimal = Decimal(100)
    rate: Decimal | None = None
    reference_rate: Decimal | None = None
    margin: Decimal | None = None


DEFAULT_TERMS: dict[LoanType, LoanTerms] = {
    LoanType.DESTR: LoanTerms(
        reference_rate=Decimal("0.0315"),
        margin=Decimal("0.0025"),
        bidragssats=Decimal("0.006"),
        udstedelsesomkostninger_pct=Decimal("0.0177"),
    ),
    LoanType.F1: LoanTerms(
        rate=Decimal("0.036"),
        bidragssats=Decimal("0.006"),
        udstedelsesomkostninger_pct=Decimal("0.0177"),
    ),
    LoanType.FIXED: LoanTerms(
        rate=Decimal("0.04"),
        kurs=Decimal("94.52"),
        bidragssats=Decimal("0.006"),
        udstedelsesomkostninger_pct=Decimal("0.0171"),
    ),
}


def build_default_preset(
    terms: Mapping[LoanType, LoanTerms], start_date: date = date(2026, 10, 2)
) -> CalculatorInput:
    """Compare DESTR, F1 and a fixed-rate obligation over 30 years on these terms.

    Raises a ValueError if the terms do not fit the loan type.
    """
    return CalculatorInput(
        desired_provenu=Decimal(2500000),
        start_date=start_date,
        horizon_years=5,
        tax_rate=Decimal("0.336"),
        alternatives=[
            _realkredit_alternative(loan_type, terms[loan_type])
            for loan_type in (LoanType.DESTR, LoanType.F1, LoanType.FIXED)
        ],
    )


def _realkredit_alternative(
    loan_type: LoanType, terms: LoanTerms
) -> FinancingAlternative:
    """One 30-year realkredit loan, without a bank loan."""
    loan = LoanSpec(
        component=LoanComponent.REALKREDIT,
        loan_type=loan_type,
        maturity_years=Decimal(30),
        **asdict(terms),
    )
    if loan_type == LoanType.FIXED:
        name = f"{_percent(loan.nominal_rate)} obligation"
    else:
        name = loan_type.value.upper()
    return FinancingAlternative(label=f"30 år {name}", components=[loan])


def _percent(fraction: Decimal) -> str:
    """A fraction as a Danish percentage: 0.035 gives '3,5%'."""
    return f"{(fraction * 100).normalize():f}%".replace(".", ",")


PRESETS: dict[str, CalculatorInput] = {"default": build_default_preset(DEFAULT_TERMS)}
