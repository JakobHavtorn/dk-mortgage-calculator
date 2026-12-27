"""dk-mortgage-calculator — open-source Danish realkredit mortgage calculator."""

from .engine import calculate
from .models import (
    CalculatorInput,
    CalculatorResult,
    FinancingAlternative,
    LoanComponent,
    LoanSpec,
    LoanType,
    TaxDeduction,
)
from .presets import PRESETS

__all__ = [
    "PRESETS",
    "calculate",
    "CalculatorInput",
    "CalculatorResult",
    "FinancingAlternative",
    "LoanSpec",
    "LoanType",
    "LoanComponent",
    "TaxDeduction",
]
