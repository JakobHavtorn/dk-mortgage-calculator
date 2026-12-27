"""The kurs of a callable fixed-rate obligation at a later date.

One price model for every renteændring. The borrower can redeem at kurs 100 at
each payment (konverteringsret), so the obligation is an annuity minus a call
option. The kurs is the value of the payments on a lattice of future rates:

  - The rate curve is flat, at a yield that gives the kurs at issue.
  - A renteændring moves the whole curve by the same number of percentage points.
  - Rates move around the curve as in Ho and Lee (1986), with VOLATILITY.
  - The borrower redeems at kurs 100 when that is cheaper than to continue.

The kurs is therefore continuous in the renteændring, never rises with the rate,
and is at most 100. It does not follow a straight bond: near kurs 100 the option
is worth much, and it loses that value when the rate rises.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

_ZERO = Decimal(0)
_ONE = Decimal(1)
_TWO = Decimal(2)
_PAR = Decimal(100)

# Standard deviation of the yearly change in the rate. The one fitted number in
# the model: see "Kurs of fixed-rate loans" in docs/correctness-gaps.md.
VOLATILITY = Decimal("0.007")

# At kurs 100 or more the yield is not unique: every low yield gives kurs 100.
# This limit selects the highest of them.
_HIGHEST_KURS_WITH_A_YIELD = Decimal("99.99")
_KURS_TOLERANCE = Decimal("0.000001")
_FIRST_YIELD_STEP = Decimal("0.05")


@dataclass(frozen=True)
class CallableBond:
    """The payments on an obligation, without bidrag.

    ``restgaeld`` has one more item than ``payments``: it starts with the
    hovedstol, and item i is the restgæld after i payments.
    """

    payments: Sequence[Decimal]
    restgaeld: Sequence[Decimal]
    payments_per_year: int

    def kurs(self, bond_yield: Decimal, payments_made: int = 0) -> Decimal:
        """The kurs after some payments, in percent of the restgæld then.

        ``bond_yield`` is the level of the curve, with continuous compounding.
        """
        payments = self.payments[payments_made:]
        restgaeld = self.restgaeld[payments_made:]
        period = _ONE / Decimal(self.payments_per_year)
        discount = (-bond_yield * period).exp()
        # Ho-Lee: the discount factor in state j at time i is discount × 2 δ^j /
        # (1 + δ^i). On average it gives exactly the flat curve.
        delta = (-_TWO * VOLATILITY * period * period.sqrt()).exp()
        powers = [_ONE]
        for _ in payments:
            powers.append(powers[-1] * delta)

        values = [_ZERO] * (len(payments) + 1)
        for i in reversed(range(len(payments))):
            # Half of 2 δ^j / (1 + δ^i), for the mean of the two next states
            weight = discount / (_ONE + powers[i])
            twice_payment = payments[i] * _TWO
            values = [
                min(
                    weight * powers[j] * (values[j] + values[j + 1] + twice_payment),
                    restgaeld[i],
                )
                for j in range(i + 1)
            ]
        return values[0] / restgaeld[0] * _PAR

    def yield_at_issue(self, kurs: Decimal) -> Decimal:
        """The yield that gives this kurs at issue."""
        target = min(kurs, _HIGHEST_KURS_WITH_A_YIELD)

        def excess(bond_yield: Decimal) -> Decimal:
            return self.kurs(bond_yield) - target

        low, step = _ZERO, _FIRST_YIELD_STEP
        while (above := excess(low)) < _ZERO:
            low, step = low - step, step * _TWO
        high, step = low + _FIRST_YIELD_STEP, _FIRST_YIELD_STEP
        while (below := excess(high)) > _ZERO:
            low, above = high, below
            step *= _TWO
            high += step

        # False position (Illinois): halve the value of an end that stays, so
        # both ends move.
        while True:
            middle = (low * below - high * above) / (below - above)
            error = excess(middle)
            if abs(error) < _KURS_TOLERANCE:
                return middle
            if error > _ZERO:
                low, above, below = middle, error, below / _TWO
            else:
                high, below, above = middle, error, above / _TWO
