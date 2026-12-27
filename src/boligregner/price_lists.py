"""What it costs to take out a realkreditlån, from the price lists of the institutes.

The price lists are PDF files that change about once a year, so we copy the numbers
here with their date instead of downloading them. Check them when a year changes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, Decimal

from .market_sources import Institute

# Tinglysningsafgift on a new pantebrev, from 1 January 2026:
# https://skat.dk/erhverv/afgifter-paa-varer-og-ydelser-punktafgifter/nyhedsbrev-afgifter/tinglysningsafgift-ny-afgiftssats-pr-1-januar-2026
_TINGLYSNING_FIXED = Decimal(1825)
_TINGLYSNING_RATE = Decimal("0.0125")


def _provision(kursvaerdi: Decimal) -> Decimal:
    return kursvaerdi * Decimal("0.0015")


def _provision_nordea(kursvaerdi: Decimal) -> Decimal:
    """0.15% up to 3,000 kr., and 0.10% above 3 million kr."""
    return min(
        kursvaerdi * Decimal("0.0015"),
        max(Decimal(3000), kursvaerdi * Decimal("0.0010")),
    )


@dataclass(frozen=True)
class PriceList:
    """The prices of one institute for a private home."""

    name: str
    url: str
    as_of: date
    laanesagsgebyr: Decimal
    afregningsprovision: Callable[[Decimal], Decimal]  # of the kursværdi
    # Added to the bidragssats when the borrower pays each quarter.
    quarterly_bidragstillaeg: Decimal = Decimal(0)

    def udstedelsesomkostninger(self, provenu: Decimal, kurs: Decimal) -> Decimal:
        """The costs of a new loan with this provenu, in whole kr.

        ``kurs`` is the paid-out kurs, 100 for a kontantlån. The loan also pays for
        its own costs, so repeat until the hovedstol fits. Each step adds at most
        about 2% of the last one, so it ends.
        """
        costs = Decimal(0)
        while True:
            kursvaerdi = provenu + costs
            hovedstol = (kursvaerdi / kurs / 10).to_integral_value(ROUND_CEILING) * 1000
            new = (
                self.laanesagsgebyr
                + self.afregningsprovision(kursvaerdi)
                + _TINGLYSNING_FIXED
                + hovedstol * _TINGLYSNING_RATE
            ).quantize(Decimal(1), ROUND_CEILING)
            if new == costs:
                return costs
            costs = new


# Jyske Realkredit is missing: its price list is not open to automated requests.
PRICE_LISTS = {
    Institute.NORDEA: PriceList(
        name="Nordea Kredit, prisliste",
        url="https://www.nordea.dk/Images/144-97716/Nordea%20Kredit%20Prisliste%2011.%20september%202026.pdf",
        as_of=date(2026, 9, 11),
        laanesagsgebyr=Decimal(3500),
        afregningsprovision=_provision_nordea,
    ),
    Institute.NYKREDIT: PriceList(
        name="Totalkredit, prisblad",
        url="https://www.totalkredit.dk/siteassets/dokumenter/privat/prisblad/prisblad--privat.pdf",
        as_of=date(2026, 7, 1),
        laanesagsgebyr=Decimal(4000),
        afregningsprovision=_provision,
    ),
    Institute.RD: PriceList(
        name="Realkredit Danmark, prisblad",
        url="https://rd.dk/-/media/pdf/rd/sp/Privat/Prisblad-privat.pdf",
        as_of=date(2026, 9, 23),
        laanesagsgebyr=Decimal(4000),
        afregningsprovision=_provision,
        quarterly_bidragstillaeg=Decimal("0.0005"),
    ),
}
