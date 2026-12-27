"""Domain facts that the page scripts need, as JSON-ready data.

base.html puts them in the pages as `FACTS`, so the limits and the loan rules
exist only in Python. Amounts and rates are floats: the scripts use them for
the form and its hints, never for the calculation.
"""

from __future__ import annotations

from .engine import MONTHS_BETWEEN_FIXINGS, YEARS_AT_ONE_RATE
from .models import (
    LTV_BRACKETS,
    REFERENCE_RATE_TYPES,
    TAX_NEDSLAG_LIMITS,
    CalculatorInput,
    Ejendomstype,
    LoanType,
)

# In the order of the form.
_LOAN_TYPE_NAMES = {
    LoanType.DESTR: "DESTR (variabel)",
    LoanType.F1: "F1 (1-årlig)",
    LoanType.F3: "F3 (3-årlig)",
    LoanType.F5: "F5 (5-årlig)",
    LoanType.FIXED: "Fast rente (obligation)",
    LoanType.T: "T-lån (fast ydelse)",
    LoanType.CITA: "CITA (variabel)",
    LoanType.CIBOR: "CIBOR (variabel)",
}
_EJENDOMSTYPE_NAMES = {
    Ejendomstype.PRIVATE: "Ejerbolig",
    Ejendomstype.LEISURE: "Fritidsbolig",
    Ejendomstype.BUSINESS: "Erhverv",
}
_FIXING_PERIOD_NAMES = {3: "næste kvartal", 6: "næste halvår"}


def _default_rate_fixed_until(loan_type: LoanType) -> str | None:
    """When the rate first changes if the user gives no date. None if no date applies."""
    if loan_type in YEARS_AT_ONE_RATE:
        return f"{YEARS_AT_ONE_RATE[loan_type]} år"
    if loan_type in MONTHS_BETWEEN_FIXINGS:
        return _FIXING_PERIOD_NAMES[MONTHS_BETWEEN_FIXINGS[loan_type]]
    return None


def _form_fields(loan_type: LoanType) -> list[str]:
    """The LoanSpec fields that the form shows for a loan type, in order."""
    if loan_type in REFERENCE_RATE_TYPES:
        fields = ["reference_rate", "margin"]
    else:
        fields = ["rate"]
    if loan_type == LoanType.FIXED:
        fields.append("kurs")
    if loan_type == LoanType.T:
        fields.append("fixed_monthly_ydelse")
    if _default_rate_fixed_until(loan_type) is not None:
        fields.append("rate_fixed_until")
    return [*fields, "interest_only_years"]


def page_facts() -> dict:
    """Return the facts for the page scripts."""
    default_shocks = CalculatorInput.model_fields["rate_shocks"].get_default(
        call_default_factory=True
    )
    return {
        "loan_types": [
            {
                "value": loan_type.value,
                "name": name,
                "fields": _form_fields(loan_type),
                "default_rate_fixed_until": _default_rate_fixed_until(loan_type),
            }
            for loan_type, name in _LOAN_TYPE_NAMES.items()
        ],
        "ejendomstyper": [
            {
                "value": ejendomstype.value,
                "name": name,
                "ltv_limit": float(LTV_BRACKETS[ejendomstype]),
            }
            for ejendomstype, name in _EJENDOMSTYPE_NAMES.items()
        ],
        "tax_nedslag_limits": {
            deduction.value: None if limit is None else float(limit)
            for deduction, limit in TAX_NEDSLAG_LIMITS.items()
        },
        "default_rate_shocks": [str(shock) for shock in default_shocks],
    }
