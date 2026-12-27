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
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum
from html.parser import HTMLParser
from typing import Any
from urllib.request import Request, urlopen

from pydantic import BaseModel, ConfigDict, Field

from .engine import KURSFRADRAG
from .models import LoanType

_USER_AGENT = "mortgage-calculator/1.0"
_TIMEOUT_SECONDS = 15
_MAX_BYTES = 5_000_000


class Institute(str, Enum):
    """The institutes whose bidragssatser we know."""

    JYSKE = "jyske"
    NORDEA = "nordea"
    NYKREDIT = "nykredit"  # also Totalkredit
    RD = "rd"


class MarketQuery(BaseModel):
    """What the terms depend on, apart from the market."""

    model_config = ConfigDict(extra="forbid")

    institute: Institute = Field(
        default=Institute.NORDEA,
        description="The institute that sets the bidragssats. The other terms do not "
        "depend on it: the obligation is always from Nordea, and the F1 rate from "
        "Realkredit Danmark.",
    )
    ltv: Decimal = Field(
        default=Decimal("0.8"),
        gt=0,
        le=Decimal("0.8"),
        description="Loan-to-value (belåningsgrad): the realkredit loan as a fraction "
        "of the property value. The bidragssats rises with it.",
    )


@dataclass(frozen=True)
class Reading:
    """What a source said.

    `as_of` is the date that the source gives for its numbers, or None if it gives
    none. An F1 rate can have a date in the future: the date it applies from.
    """

    data: Any
    as_of: date | None


# The value of each term, as in `LoanTerms`.
Terms = Mapping[tuple[LoanType, str], Decimal]


@dataclass(frozen=True)
class Source:
    """One web source, and the terms it gives.

    `provides` names the terms, also when the source fails. `terms` makes their
    values from the data of a `Reading`.
    """

    name: str
    url: str
    provides: tuple[tuple[LoanType, str], ...]
    fetch: Callable[[], Reading]
    terms: Callable[[Any, MarketQuery], Terms]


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


# ─── F1: Realkredit Danmark ──────────────────────────────────────────

_RD_PAGE = "https://rd.dk/laantyper/flexlaan-k/renteudvikling"


def _fetch_f1() -> Reading:
    return parse_f1(_download(_RD_PAGE))


def parse_f1(html: str) -> Reading:
    """The F1 kontantlånsrente of the newest refinancing date, with afdrag.

    The first table is for loans in DKK, with the newest date first. A later table
    has the same columns for EUR.
    """
    header, newest = _find_table(_tables(html), "Ref. dato", "F1 - Med afdrag").rows[:2]
    row = dict(zip(header, newest, strict=True))
    month, year = _match(r"(\w{3})-(\d\d)", row["Ref. dato"])
    return Reading(
        _percentage(row["F1 - Med afdrag"]), date(2000 + int(year), _month(month), 1)
    )


# ─── Fixed rate: Nordea ──────────────────────────────────────────────

_NORDEA_PAGE = (
    "https://www.nordea.dk/privat/produkter/boliglaan/"
    "hvad-koster-det-at-laane-en-halv-million.html"
)


@dataclass(frozen=True)
class Obligation:
    """A bond. Its kurs is only valid together with its coupon.

    The kurs is the one on the page, after the kursfradrag.
    """

    coupon: Decimal
    kurs: Decimal


def _fetch_obligation() -> Reading:
    return parse_obligation(_download(_NORDEA_PAGE))


def parse_obligation(html: str) -> Reading:
    """The 30-year obligation with afdrag: coupon and kurs from the same row."""
    header, *rows = _find_table(_tables(html), "Lån", "Kuponrente", "Kurs").rows
    loans = [dict(zip(header, row, strict=True)) for row in rows]
    loan = next((x for x in loans if x["Lån"] == "30-årigt Obligationslån"), None)
    if loan is None:
        raise ValueError("no 30-year obligation")
    day, month, year = re.search(
        r"Kurser og beregninger pr\. (\d+)\. (\w+) (\d{4})", html
    ).groups()
    return Reading(
        Obligation(
            coupon=_percentage(loan["Kuponrente"]),
            kurs=_number(loan["Kurs"], lowest=50, highest=110),
        ),
        date(int(year), _month(month), int(day)),
    )


# ─── Bidragssatser: Mybanker ─────────────────────────────────────────

_MYBANKER_PAGE = "https://www.mybanker.dk/sammenlign/bolig/bidragssatser"

_INSTITUTE_HEADINGS = {
    Institute.JYSKE: "Jyske Realkredit",
    Institute.NORDEA: "Nordea Kredit",
    Institute.NYKREDIT: "Nykredit/Totalkredit",
    Institute.RD: "Realkredit Danmark",
}

# The column of each loan type. Every institute has its own names. The last pattern
# has the loans on a short reference rate: Mybanker puts these four in one column of
# its overview. We use them for DESTR, because no source has a DESTR column.
_BIDRAG_COLUMNS = {
    LoanType.FIXED: r"Fastforrentet lån",
    LoanType.F1: r"Flekslån F1(-F2)?",
    LoanType.DESTR: r"F-kort|Flekskort|Jyske Frihed|.*& Kort Rente",
}

# The part of the property value that each row covers.
_LTV_BANDS = {
    "0-40%": (Decimal(0), Decimal("0.4")),
    "40-60%": (Decimal("0.4"), Decimal("0.6")),
    "Over 60%": (Decimal("0.6"), Decimal("0.8")),
}

# Bidragssats per LTV band, in the order of _LTV_BANDS.
BidragssatsTable = dict[tuple[Institute, LoanType], list[Decimal]]


def _fetch_bidragssatser() -> Reading:
    return parse_bidragssatser(_download(_MYBANKER_PAGE))


def parse_bidragssatser(html: str) -> Reading:
    """The bidragssatser of all institutes, for loans with afdrag.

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
            columns = [
                index
                for index, name in enumerate(names, start=1)
                if re.fullmatch(pattern, name) and afdrag[index] == "Med afdrag"
            ]
            if len(columns) != 1:
                raise ValueError(f"no single {loan_type.value} column for {heading}")
            bidragssatser[institute, loan_type] = [
                _percentage(band[columns[0]], highest=5) for band in bands
            ]
    return Reading(bidragssatser, as_of=None)


def average_bidragssats(per_band: list[Decimal], ltv: Decimal) -> Decimal:
    """The bidragssats of the whole loan: the average of the bands that it covers."""
    bidrag = sum(
        sats * max(Decimal(0), min(ltv, top) - bottom)
        for sats, (bottom, top) in zip(per_band, _LTV_BANDS.values(), strict=True)
    )
    return (bidrag / ltv).quantize(Decimal("0.000001"), ROUND_HALF_UP)


# ─── The sources ─────────────────────────────────────────────────────

SOURCES = (
    Source(
        name="Danmarks Statistik, DNRENTD",
        url="https://www.statistikbanken.dk/DNRENTD",
        provides=((LoanType.DESTR, "reference_rate"),),
        fetch=_fetch_destr,
        terms=lambda rate, _: {(LoanType.DESTR, "reference_rate"): rate},
    ),
    Source(
        name="Realkredit Danmark, FlexLån K",
        url=_RD_PAGE,
        provides=((LoanType.F1, "rate"),),
        fetch=_fetch_f1,
        terms=lambda rate, _: {(LoanType.F1, "rate"): rate},
    ),
    Source(
        name="Nordea, 30-årigt obligationslån",
        url=_NORDEA_PAGE,
        provides=((LoanType.FIXED, "rate"), (LoanType.FIXED, "kurs")),
        fetch=_fetch_obligation,
        terms=lambda obligation, _: {
            (LoanType.FIXED, "rate"): obligation.coupon,
            # Nordea shows the kurs that it pays out. The engine needs the market
            # kurs and subtracts the kursfradrag itself.
            (LoanType.FIXED, "kurs"): obligation.kurs + KURSFRADRAG,
        },
    ),
    Source(
        name="Mybanker, bidragssatser",
        url=_MYBANKER_PAGE,
        provides=tuple((loan_type, "bidragssats") for loan_type in _BIDRAG_COLUMNS),
        fetch=_fetch_bidragssatser,
        terms=lambda bidragssatser, query: {
            (loan_type, "bidragssats"): average_bidragssats(
                bidragssatser[query.institute, loan_type], query.ltv
            )
            for loan_type in _BIDRAG_COLUMNS
        },
    ),
)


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
