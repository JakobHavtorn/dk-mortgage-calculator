"""The loan types and the rules of each one: its fields, its rate and its term.

LOAN_RULES has one entry per type. To add a type, add it to LoanType and to
LOAN_RULES. The rest of the package reads the rules and does not compare types.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum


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


# ─── Reference rates ─────────────────────────────────────────────────


def _as_quoted(reference_rate: Decimal) -> Decimal:
    return reference_rate


def _actual_360_to_365(reference_rate: Decimal) -> Decimal:
    """CITA is quoted for a year of 360 days, but the loan accrues over 365."""
    return reference_rate * Decimal(360) / Decimal(365)


def _daily_to_monthly(annual_rate: Decimal) -> Decimal:
    """Convert a daily-compounded annual rate to a monthly equivalent.

    Uses the approximation: monthly = (1 + annual/360)^30 - 1.
    """
    return (1 + annual_rate / Decimal(360)) ** 30 - 1


def _compounded_daily(reference_rate: Decimal) -> Decimal:
    return _daily_to_monthly(reference_rate) * Decimal(12)


# ─── Dates ───────────────────────────────────────────────────────────


def add_years(start: date, years: int) -> date:
    """The anniversary of start; 1 March for 29 February in a common year."""
    try:
        return start.replace(year=start.year + years)
    except ValueError:
        return date(start.year + years, 3, 1)


# ─── Rules ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class LoanRules:
    """What makes one loan type different from the others.

    The field names are those of LoanSpec. A field in the rules of some type is
    an error on a type without it; all other fields are for every type.
    """

    required: tuple[str, ...] = ("rate",)
    optional: tuple[str, ...] = ("rate_fixed_until", "indfrielseskurs")
    # The rate never changes: the loan is a callable obligation, see kurs.py.
    fixed_rate: bool = False
    # The hovedstol follows from the kurs after the kursfradrag, as on
    # boligregner.dk. False: a kontantlån, with a hovedstol at par.
    obligationslaan: bool = False
    # When the rate first changes, by default. Both None: no date applies.
    years_at_one_rate: int | None = None
    months_between_fixings: int | None = None
    # The reference rate as quoted → the nominal annual rate that the loan accrues.
    accrued_reference_rate: Callable[[Decimal], Decimal] = _as_quoted
    max_maturity_years: int | None = None

    @property
    def fields(self) -> frozenset[str]:
        """The LoanSpec fields that depend on the type and that this type has."""
        return frozenset(self.required + self.optional)

    def first_rate_change(self, start: date) -> date | None:
        """The default date of the first rate change. None when no date applies."""
        if self.years_at_one_rate is not None:
            return add_years(start, self.years_at_one_rate)
        if self.months_between_fixings is not None:
            months = self.months_between_fixings
            month = ((start.month - 1) // months + 1) * months + 1
            return date(start.year + month // 12, month % 12, 1)
        return None


_REFERENCE_RATE = ("reference_rate", "margin")

LOAN_RULES: dict[LoanType, LoanRules] = {
    # A kontantlån when it has a coupon_rate
    LoanType.FIXED: LoanRules(
        optional=("coupon_rate",), fixed_rate=True, obligationslaan=True
    ),
    LoanType.F1: LoanRules(years_at_one_rate=1),
    LoanType.F3: LoanRules(years_at_one_rate=3),
    LoanType.F5: LoanRules(years_at_one_rate=5),
    LoanType.T: LoanRules(
        required=("rate", "fixed_monthly_ydelse"),
        years_at_one_rate=1,
        # 30 years, plus the part-period before the first regular payment.
        # boligregner.dk includes that part-period: 30 years there is up to 31.
        max_maturity_years=31,
    ),
    LoanType.CITA: LoanRules(
        required=_REFERENCE_RATE,
        months_between_fixings=6,
        accrued_reference_rate=_actual_360_to_365,
        obligationslaan=True,
    ),
    LoanType.CIBOR: LoanRules(required=_REFERENCE_RATE, months_between_fixings=3),
    LoanType.DESTR: LoanRules(
        required=_REFERENCE_RATE,
        optional=("indfrielseskurs",),  # the rate changes every day
        accrued_reference_rate=_compounded_daily,
    ),
}


def types_with(field: str) -> list[LoanType]:
    """The loan types that have a field. Empty when it does not depend on the type."""
    return [t for t, rules in LOAN_RULES.items() if field in rules.fields]
