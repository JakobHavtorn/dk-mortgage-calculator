"""dk-mortgage-calculator — open-source Danish realkredit mortgage calculator."""

from .engine import PRESETS, calculate
from .models import (
    CalculatorInput,
    CalculatorResult,
    FinancingAlternative,
    LoanComponent,
    LoanSpec,
    LoanType,
    TaxDeduction,
)

__all__ = [
    "calculate",
    "CalculatorInput",
    "CalculatorResult",
    "FinancingAlternative",
    "LoanSpec",
    "LoanType",
    "LoanComponent",
    "TaxDeduction",
]
