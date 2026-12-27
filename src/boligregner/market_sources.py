"""The public web sources of today's loan terms: one `Source` each in `SOURCES`.

A source has one function that downloads (`_fetch_*`) and one that reads the text
(`parse_*`). A parser raises an error for anything it does not expect. It never
guesses, because a wrong number is worse than no number. `market_data.py` handles
the errors.

docs/market-data-sources.md describes the sources, and those that we do not use.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum
from html.parser import HTMLParser
from typing import Any
from urllib.request import Request, urlopen

from .models import LoanType

_USER_AGENT = "mortgage-calculator/1.0"
_TIMEOUT_SECONDS = 15
_MAX_BYTES = 5_000_000


class Institute(str, Enum):
    """The institutes that lend against a home in Denmark."""

    JYSKE = "jyske"
    NORDEA = "nordea"
    NYKREDIT = "nykredit"  # also Totalkredit
    RD = "rd"


@dataclass(frozen=True)
class Reading:
    """What a source said.

    `as_of` is the date that the source gives for its numbers, or None if it gives
    none. A rate can have a date in the future: the date it applies from.
    """

    data: Any
    as_of: date | None


@dataclass(frozen=True)
class Source:
    """One web source: where it is, and the function that downloads and reads it."""

    name: str
    url: str
    fetch: Callable[[], Reading]


# ─── DESTR: Danmarks Statistik ───────────────────────────────────────

_STATBANK_API = "https://api.statbank.dk/v1/data"


def _fetch_destr() -> Reading:
    # "(-n+10)" is the latest 10 days. "(10)" would be only the 10th latest day.
    query = {
        "table": "DNRENTD",
        "format": "CSV",
        "variables": [
            {"code": "INSTRUMENT", "values": ["DESNAA"]},
            {"code": "LAND", "values": ["DK"]},
            {"code": "OPGOER", "values": ["E"]},
            {"code": "TID", "values": ["(-n+10)"]},
        ],
    }
    return parse_destr(_download(_STATBANK_API, query))


def parse_destr(csv_text: str) -> Reading:
    """The newest DESTR rate. The latest days can have no rate yet ('..')."""
    rates = {}
    for line in csv_text.splitlines()[1:]:
        *_, day, rate = line.split(";")
        if rate != "..":
            year, month, day_of_month = _match(r"(\d{4})M(\d\d)D(\d\d)", day)
            rates[date(int(year), int(month), int(day_of_month))] = rate
    if not rates:
        raise ValueError("no DESTR rate")
    newest = max(rates)
    # DESTR can be negative, as in 2022.
    return Reading(_percentage(rates[newest], lowest=-5), newest)


# ─── The offers of an institute ──────────────────────────────────────


@dataclass(frozen=True)
class Obligation:
    """A fixed-rate bond that is open for new loans. Its kurs belongs to its coupon.

    The kurs is what the institute pays out, so after its kursfradrag.
    """

    maturity_years: int
    interest_only_years: int
    coupon: Decimal
    kurs: Decimal


@dataclass(frozen=True)
class Offers:
    """What an institute offers for a new loan today."""

    obligations: tuple[Obligation, ...] = ()
    # Kontantlånsrente per loan type, with afdrag (True) and without.
    flex_rates: Mapping[tuple[LoanType, bool], Decimal] = field(default_factory=dict)


# ─── Realkredit Danmark ──────────────────────────────────────────────

# The page reads its numbers from these addresses. It shows the "tilbudskurs", which
# Realkredit Danmark uses in a loan offer: the Nasdaq reference kurs of the last
# trading day minus its kursfradrag.
_RD_PAGE = "https://rd.dk/kurser-og-renter"
_RD_FIXED_API = "https://rd.dk/api/Rates/GetOpenOffers"
_RD_FLEX_API = "https://rd.dk/api/Rates/GetVariableLoans"
_RD_KURSFRADRAG = Decimal("0.25")


def _rd_date(offers: list[dict]) -> date:
    day, month, year = _match(
        r"(\d\d)-(\d\d)-(\d{4}) .*", max(offer["lastModified"] for offer in offers)
    )
    return date(int(year), int(month), int(day))


def _fetch_rd_fixed() -> Reading:
    return parse_rd_fixed(_download(_RD_FIXED_API))


def parse_rd_fixed(text: str) -> Reading:
    """The fixed-rate obligationer that the page shows as open for a loan offer."""
    obligations = []
    offers = []
    for offer in json.loads(text, parse_float=Decimal):
        # -1 means no price. Realkredit Danmark makes no offer when the kurs before
        # the kursfradrag is above 100.
        today = _number(offer["prices"][0]["price"], lowest=-1, highest=200)
        kurs = Decimal(offer["offerprice"])
        if min(today, kurs) <= 0 or kurs + _RD_KURSFRADRAG > 100:
            continue
        terms_without_afdrag = int(offer["numberOfTermsWithoutRepayment"])
        obligations.append(
            Obligation(
                maturity_years=int(Decimal(offer["termToMaturityYears"])),
                # In quarters. FlexLife has 119 of its 120.
                interest_only_years=(terms_without_afdrag + 1) // 4,
                coupon=_percentage(offer["nominelInterestRate"].replace(".", ",")),
                kurs=kurs,
            )
        )
        offers.append(offer)
    if not obligations:
        raise ValueError("no obligation is open")
    return Reading(Offers(obligations=tuple(obligations)), _rd_date(offers))


def _fetch_rd_flex() -> Reading:
    return parse_rd_flex(_download(_RD_FLEX_API))


def parse_rd_flex(text: str) -> Reading:
    """The offered kontantlånsrente until the first refinancing."""
    offers = {offer["name"]: offer for offer in json.loads(text)}
    used = {
        (loan_type, with_afdrag): f"FlexLoan_{loan_type.value.upper()}_{suffix}"
        for loan_type in (LoanType.F1, LoanType.F3, LoanType.F5)
        for with_afdrag, suffix in (
            (True, "WithInstallment"),
            (False, "WithoutInstallment"),
        )
    }
    missing = set(used.values()) - offers.keys()
    if missing:
        raise ValueError(f"no {', '.join(sorted(missing))}")
    rates = {
        key: _percentage(offers[name]["offerrate"].replace(".", ","))
        for key, name in used.items()
    }
    return Reading(
        Offers(flex_rates=rates), _rd_date([offers[n] for n in used.values()])
    )


# ─── CITA: Realkredit Danmark ────────────────────────────────────────

_FLEXKORT_PAGE = "https://rd.dk/laantyper/flexkort/renteudvikling"


@dataclass(frozen=True)
class CitaLoan:
    """The kuponrente of a loan on 6-month CITA, and the rentetillæg in it."""

    coupon: Decimal
    margin: Decimal


def _fetch_flexkort() -> Reading:
    return parse_flexkort(_download(_FLEXKORT_PAGE))


def parse_flexkort(html: str) -> Reading:
    """The bond that is open for new loans, at its newest fixing.

    The table has a column per bond, and a row per fixing with the newest first.
    """
    rows = {row[0]: row[1:] for row in _find_table(_tables(html), "Årgang").rows if row}
    is_open = [i for i, text in enumerate(rows["Åbent for tilbud"]) if text == "Ja"]
    if len(is_open) != 1:
        raise ValueError(f"{len(is_open)} bonds are open for new loans, not 1")
    (column,) = is_open
    fixings = {
        date(int(day[6:]), int(day[3:5]), int(day[:2])): values[column].strip("()")
        for day, values in rows.items()
        if re.fullmatch(r"\d\d-\d\d-\d{4}", day) and values[column]
    }
    if not fixings:
        raise ValueError("no fixing for the bond that is open")
    newest = max(fixings)
    return Reading(
        CitaLoan(
            coupon=_percentage(fixings[newest], lowest=-5),
            margin=_percentage(rows["Rentetillæg"][column], lowest=-5),
        ),
        newest,
    )


# ─── Nordea ──────────────────────────────────────────────────────────

_NORDEA_PAGE = (
    "https://www.nordea.dk/privat/produkter/boliglaan/"
    "hvad-koster-det-at-laane-en-halv-million.html"
)
# Nordea Kredit gives no new F1 loans.
_NORDEA_FLEX_NAMES = {
    "F3": (LoanType.F3, True),
    "F5": (LoanType.F5, True),
    "S3 Frihed10": (LoanType.F3, False),
    "S5 Frihed10": (LoanType.F5, False),
}


def _fetch_nordea() -> Reading:
    return parse_nordea(_download(_NORDEA_PAGE))


def parse_nordea(html: str) -> Reading:
    """The fixed-rate obligationer, and the kontantrente of F3 and F5."""
    tables = _tables(html)
    obligations = []
    for loan in _loans(_find_table(tables, "Lån", "Kuponrente", "Kurs")):
        years, afdragsfri = _match(
            r"(\d+)-årigt Obligationslån(?: Frihed(\d+))?", loan["Lån"]
        )
        obligations.append(
            Obligation(
                maturity_years=int(years),
                interest_only_years=int(afdragsfri or 0),
                coupon=_percentage(loan["Kuponrente"]),
                kurs=_number(loan["Kurs"], lowest=50, highest=110),
            )
        )
    rates = {
        loan["Lån"]: _percentage(loan["Kontantrente"])
        for loan in _loans(_find_table(tables, "Lån", "Kontantrente", "Kurs"))
    }
    missing = _NORDEA_FLEX_NAMES.keys() - rates.keys()
    if missing or not obligations:
        raise ValueError(f"no {', '.join(sorted(missing)) or 'obligation'}")
    # Each table has its own date. Take the oldest.
    dates = [
        date(int(year), _month(month), int(day))
        for day, month, year in re.findall(
            r"Kurser og beregninger pr\. (\d+)\. (\w+) (\d{4})", html
        )
    ]
    if not dates:
        raise ValueError("no date")
    flex_rates = {key: rates[name] for name, key in _NORDEA_FLEX_NAMES.items()}
    return Reading(Offers(tuple(obligations), flex_rates), min(dates))


# ─── Bidragssatser: Mybanker ─────────────────────────────────────────

_MYBANKER_PAGE = "https://www.mybanker.dk/sammenlign/bolig/bidragssatser"

_INSTITUTE_HEADINGS = {
    Institute.JYSKE: "Jyske Realkredit",
    Institute.NORDEA: "Nordea Kredit",
    Institute.NYKREDIT: "Nykredit/Totalkredit",
    Institute.RD: "Realkredit Danmark",
}

# The column of each loan type. Every institute has its own names.
_BIDRAG_COLUMNS = {
    LoanType.FIXED: r"Fastforrentet lån",
    LoanType.F1: r"Flekslån F1(-F2)?",
    LoanType.F3: r"Flekslån F(2-F4|3(-F4)?)",
    LoanType.F5: r"Flekslån F5(-F\d+)?( & Kort Rente)?",
    LoanType.CITA: r"F-kort|Flekskort|.*& Kort Rente",
}
# Jyske Realkredit has no CITA loan for private homes.
_NOT_OFFERED = {(Institute.JYSKE, LoanType.CITA)}

# The part of the property value that each row covers.
_LTV_BANDS = {
    "0-40%": (Decimal(0), Decimal("0.4")),
    "40-60%": (Decimal("0.4"), Decimal("0.6")),
    "Over 60%": (Decimal("0.6"), Decimal("0.8")),
}

# Bidragssats per LTV band, in the order of _LTV_BANDS. The key has True for a loan
# with afdrag.
BidragssatsTable = dict[tuple[Institute, LoanType, bool], list[Decimal]]


def _fetch_bidragssatser() -> Reading:
    return parse_bidragssatser(_download(_MYBANKER_PAGE))


def parse_bidragssatser(html: str) -> Reading:
    """The bidragssatser of all institutes, for private homes.

    Each institute has a table. Its first row has a name per loan type, its second
    row has "Med afdrag" and "Uden afdrag" under each name.
    """
    # The page has soft hyphens and footnote marks in the headings.
    tables = {t.heading.replace("\xad", "").rstrip("*"): t for t in _tables(html)}
    bidragssatser: BidragssatsTable = {}
    for institute, heading in _INSTITUTE_HEADINGS.items():
        if heading not in tables:
            raise ValueError(f"no bidragssatser of {heading}")
        names, afdrag, *bands = tables[heading].rows
        names = [name for name in names[1:] if name]
        if afdrag[1:] != ["Med afdrag", "Uden afdrag"] * (len(names) // 2):
            raise ValueError(f"unknown columns for {heading}")
        if [band[0] for band in bands] != list(_LTV_BANDS):
            raise ValueError(f"unknown LTV bands for {heading}")
        for loan_type, pattern in _BIDRAG_COLUMNS.items():
            if (institute, loan_type) in _NOT_OFFERED:
                continue
            for with_afdrag in (True, False):
                suffix = "Med afdrag" if with_afdrag else "Uden afdrag"
                columns = [
                    index
                    for index, name in enumerate(names, start=1)
                    if re.fullmatch(pattern, name) and afdrag[index] == suffix
                ]
                if len(columns) != 1:
                    raise ValueError(
                        f"no single {loan_type.value} column for {heading}"
                    )
                bidragssatser[institute, loan_type, with_afdrag] = [
                    _percentage(band[columns[0]], highest=5) for band in bands
                ]
    return Reading(bidragssatser, as_of=None)


def average_bidragssats(
    per_band: list[Decimal], bottom: Decimal, top: Decimal
) -> Decimal:
    """The bidragssats of a loan that covers this part of the property value."""
    bidrag = sum(
        sats * max(Decimal(0), min(top, band_top) - max(bottom, band_bottom))
        for sats, (band_bottom, band_top) in zip(
            per_band, _LTV_BANDS.values(), strict=True
        )
    )
    return (bidrag / (top - bottom)).quantize(Decimal("0.000001"), ROUND_HALF_UP)


# ─── The sources ─────────────────────────────────────────────────────

DESTR = Source(
    "Danmarks Statistik, DNRENTD",
    "https://www.statistikbanken.dk/DNRENTD",
    _fetch_destr,
)
RD_FIXED = Source("Realkredit Danmark, tilbudskurser", _RD_PAGE, _fetch_rd_fixed)
RD_FLEX = Source("Realkredit Danmark, FlexLån K", _RD_PAGE, _fetch_rd_flex)
FLEXKORT = Source("Realkredit Danmark, FlexKort", _FLEXKORT_PAGE, _fetch_flexkort)
NORDEA = Source("Nordea, kurser og renter", _NORDEA_PAGE, _fetch_nordea)
BIDRAGSSATSER = Source("Mybanker, bidragssatser", _MYBANKER_PAGE, _fetch_bidragssatser)

SOURCES = (DESTR, RD_FIXED, RD_FLEX, FLEXKORT, NORDEA, BIDRAGSSATSER)

# The sources with the offers of each institute. An institute that is missing has no
# page that we can read: Totalkredit shows its prices only to browsers, and Jyske
# blocks automated requests.
FIXED_OFFERS = {Institute.NORDEA: NORDEA, Institute.RD: RD_FIXED}
FLEX_OFFERS = {Institute.NORDEA: NORDEA, Institute.RD: RD_FLEX}
CITA_OFFERS = {Institute.RD: FLEXKORT}


# ─── Download ────────────────────────────────────────────────────────


def _download(url: str, json_body: dict | None = None) -> str:
    """The text at the URL. With a body, the request is a POST."""
    headers = {"User-Agent": _USER_AGENT}
    data = None
    if json_body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(json_body).encode()
    request = Request(url, data=data, headers=headers)
    with urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
        body = response.read(_MAX_BYTES + 1)
    if len(body) > _MAX_BYTES:
        raise ValueError(f"more than {_MAX_BYTES} bytes")
    return body.decode("utf-8-sig")


# ─── Numbers and dates ───────────────────────────────────────────────

_MONTHS = "jan feb mar apr maj jun jul aug sep okt nov dec".split()


def _month(name: str) -> int:
    """The number of a Danish month: 'dec' and 'december' give 12."""
    return _MONTHS.index(name[:3].lower()) + 1


def _match(pattern: str, text: str) -> tuple[str, ...]:
    match = re.fullmatch(pattern, text)
    if match is None:
        raise ValueError(f"unexpected text {text!r}")
    return match.groups()


def _number(text: str, *, lowest: int, highest: int) -> Decimal:
    """A Danish number, such as '95,90'. A value outside the limits is an error."""
    (whole, decimals) = _match(r"(-?\d+)(?:,(\d+))?", text)
    number = Decimal(f"{whole}.{decimals or 0}")
    if not lowest <= number <= highest:
        raise ValueError(f"{text} is not between {lowest} and {highest}")
    return number


def _percentage(text: str, *, lowest: int = 0, highest: int = 20) -> Decimal:
    """A Danish percentage as a fraction: '4,00%' gives 0.0400."""
    return _number(text.removesuffix("%"), lowest=lowest, highest=highest) / 100


# ─── Tables in HTML ──────────────────────────────────────────────────


@dataclass(frozen=True)
class _Table:
    heading: str  # the last <h2> or <h3> before the table
    rows: list[list[str]]


def _find_table(tables: list[_Table], *columns: str) -> _Table:
    """The first table that has these columns in its first row."""
    for table in tables:
        if table.rows and set(columns) <= set(table.rows[0]):
            return table
    raise ValueError(f"no table with the columns {', '.join(columns)}")


def _loans(table: _Table) -> list[dict[str, str]]:
    """The rows of a table by the names in its first row."""
    header, *rows = table.rows
    return [dict(zip(header, row, strict=True)) for row in rows]


def _tables(html: str) -> list[_Table]:
    parser = _TableParser()
    parser.feed(html)
    return parser.tables


class _TableParser(HTMLParser):
    """Collects the tables of a page. A cell with colspan is repeated."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[_Table] = []
        self._heading = ""
        self._text: list[str] = []
        self._colspan = 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self.tables.append(_Table(self._heading, []))
        elif tag == "tr" and self.tables:
            self.tables[-1].rows.append([])
        elif tag in ("td", "th", "h2", "h3"):
            self._text = []
            self._colspan = int(dict(attrs).get("colspan") or 1)

    def handle_data(self, data: str) -> None:
        self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        text = " ".join("".join(self._text).split())
        if tag in ("h2", "h3"):
            self._heading = text
        elif tag in ("td", "th") and self.tables and self.tables[-1].rows:
            self.tables[-1].rows[-1].extend([text] * self._colspan)
