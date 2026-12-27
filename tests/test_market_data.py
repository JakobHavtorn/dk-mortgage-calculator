"""Tests of the market data. They run offline, on excerpts of the pages.

The files in tests/fixtures/ are from 27 December 2026. They have the tables and
headings of the pages, without scripts and attributes.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from boligregner import http_server, market_sources, mcp_server
from boligregner.engine import calculate
from boligregner.market_data import MarketData, TermStatus
from boligregner.market_sources import (
    SOURCES,
    Institute,
    MarketQuery,
    Obligation,
    average_bidragssats,
    parse_bidragssatser,
    parse_destr,
    parse_f1,
    parse_obligation,
)
from boligregner.models import CalculatorInput, CalculatorResult, LoanType
from boligregner.presets import DEFAULT_TERMS

FIXTURES = Path(__file__).parent / "fixtures"
DESTR, F1, OBLIGATION, BIDRAG = SOURCES


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


READINGS = {
    DESTR: lambda: parse_destr(_read("dst_destr.csv")),
    F1: lambda: parse_f1(_read("rd_flexlaan_k.html")),
    OBLIGATION: lambda: parse_obligation(_read("nordea_obligationslaan.html")),
    BIDRAG: lambda: parse_bidragssatser(_read("mybanker_bidragssatser.html")),
}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def urlopen(request, **_):
        raise AssertionError(f"a test opened {request.full_url}")

    monkeypatch.setattr(market_sources, "urlopen", urlopen)


# ─── Parsers ─────────────────────────────────────────────────────────


class TestParseDestr:
    def test_newest_day_with_a_rate(self):
        reading = parse_destr(_read("dst_destr.csv"))
        assert reading.data == Decimal("0.02255")
        assert reading.as_of == date(2026, 12, 21)  # 22 December is '..'

    def test_negative_rate(self):
        assert parse_destr("TID;INDHOLD\n2022M01D03;-0,5870").data == Decimal(
            "-0.00587"
        )

    @pytest.mark.parametrize("csv", ["", "TID;INDHOLD\n2026M12D22;.."])
    def test_no_rate(self, csv):
        with pytest.raises(ValueError, match="no DESTR rate"):
            parse_destr(csv)


class TestParseF1:
    def test_newest_refinancing_with_afdrag_in_dkk(self):
        reading = parse_f1(_read("rd_flexlaan_k.html"))
        assert reading.data == Decimal("0.0346")
        assert reading.as_of == date(2027, 1, 1)

    @pytest.mark.parametrize(
        ("old", "new", "message"),
        [
            ("Med afdrag", "Afdrag", "no table"),
            ("3,46", "-", "unexpected text '-'"),
            ("3,46", "-0,17", "not between 0 and 20"),
            ("3,46", "346", "not between 0 and 20"),
        ],
    )
    def test_unexpected_page(self, old, new, message):
        with pytest.raises(ValueError, match=message):
            parse_f1(_read("rd_flexlaan_k.html").replace(old, new))


class TestParseObligation:
    PAGE = "nordea_obligationslaan.html"

    def test_coupon_and_kurs_of_the_30_year_obligation(self):
        reading = parse_obligation(_read(self.PAGE))
        assert reading.data == Obligation(Decimal("0.04"), Decimal("95.90"))
        assert reading.as_of == date(2026, 12, 21)

    @pytest.mark.parametrize(
        ("old", "new", "message"),
        [
            ("30-årigt Obligationslån<", "30 år<", "no 30-year obligation"),
            ("95,90", "", "unexpected text ''"),
            ("Kurs<", "Pris<", "no table"),
        ],
    )
    def test_unexpected_page(self, old, new, message):
        with pytest.raises(ValueError, match=message):
            parse_obligation(_read(self.PAGE).replace(old, new))


class TestParseBidragssatser:
    PAGE = "mybanker_bidragssatser.html"

    @pytest.mark.parametrize(
        ("institute", "fixed", "f1", "short"),
        [
            (Institute.JYSKE, "0.5625", "0.7500", "0.7500"),
            (Institute.NYKREDIT, "0.7375", "1.1750", "0.9000"),
            (Institute.NORDEA, "0.5375", "1.0500", "0.7500"),
            (Institute.RD, "0.5105", "0.9725", "0.8063"),
        ],
    )
    def test_average_is_the_overview_of_the_page(self, institute, fixed, f1, short):
        """The page has the averages for 0-80% in its first table. We do not read it."""
        bidragssatser = parse_bidragssatser(_read(self.PAGE)).data
        for loan_type, percent in [
            (LoanType.FIXED, fixed),
            (LoanType.F1, f1),
            (LoanType.DESTR, short),
        ]:
            per_band = bidragssatser[institute, loan_type]
            average = average_bidragssats(per_band, ltv=Decimal("0.8"))
            assert average == Decimal(percent) / 100

    @pytest.mark.parametrize(
        ("ltv", "expected"), [("0.2", "0.01"), ("0.4", "0.01"), ("0.5", "0.012")]
    )
    def test_average_has_only_the_bands_of_the_loan(self, ltv, expected):
        per_band = [Decimal("0.01"), Decimal("0.02"), Decimal("0.03")]
        assert average_bidragssats(per_band, Decimal(ltv)) == Decimal(expected)

    @pytest.mark.parametrize(
        ("old", "new", "message"),
        [
            ("<h3>Nordea Kredit", "<h3>Nordea", "no bidragssatser of Nordea Kredit"),
            ("Flekslån F1-F2", "Flekslån F2", "no single f1 column"),
            ("Over 60%", "60-75%", "unknown LTV bands"),
            ("<td>Uden afdrag", "<td>Uden", "unknown columns"),
        ],
    )
    def test_unexpected_page(self, old, new, message):
        with pytest.raises(ValueError, match=message):
            parse_bidragssatser(_read(self.PAGE).replace(old, new))


# ─── Preset ──────────────────────────────────────────────────────────


class _Market:
    """`MarketData` on the fixtures, with a clock and with sources that can fail."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 27, 12, tzinfo=UTC)
        self.down = set()
        self.downloads = []
        self.data = MarketData(
            [replace(source, fetch=self._fetch(source)) for source in SOURCES],
            clock=lambda: self.now,
        )

    def _fetch(self, source):
        def fetch():
            self.downloads.append(source.name)
            if source in self.down:
                raise TimeoutError("timed out")
            return READINGS[source]()

        return fetch

    def terms(self, **query) -> dict:
        preset = self.data.preset(MarketQuery(**query))
        return {(term.loan_type, term.name): term for term in preset.terms}


@pytest.fixture
def market() -> _Market:
    return _Market()


class TestMarketPreset:
    LIVE = {
        (LoanType.DESTR, "reference_rate"): Decimal("0.02255"),
        (LoanType.DESTR, "bidragssats"): Decimal("0.0075"),
        (LoanType.F1, "rate"): Decimal("0.0346"),
        (LoanType.F1, "bidragssats"): Decimal("0.0105"),
        (LoanType.FIXED, "rate"): Decimal("0.04"),
        (LoanType.FIXED, "kurs"): Decimal("96.00"),  # 95.90 + kursfradrag
        (LoanType.FIXED, "bidragssats"): Decimal("0.005375"),
    }

    def test_status_of_each_term(self, market):
        terms = market.terms()
        live = {k: t.value for k, t in terms.items() if t.status == TermStatus.LIVE}
        assert live == self.LIVE
        for key in terms.keys() - live.keys():
            loan_type, name = key
            assert terms[key].status == TermStatus.DEFAULT
            assert terms[key].value == getattr(DEFAULT_TERMS[loan_type], name)
            assert terms[key].problem == "No source gives this term."

    def test_origin_of_a_live_term(self, market):
        term = market.terms()[LoanType.FIXED, "kurs"]
        assert term.source == OBLIGATION.name
        assert term.url == OBLIGATION.url
        assert term.as_of == date(2026, 12, 21)
        assert term.retrieved_at == market.now
        assert term.problem is None

    def test_the_fixed_loan_pays_out_the_kurs_on_the_page(self, market):
        result = calculate(market.data.preset(MarketQuery()).calculation)
        kurs = {
            loan.loan_type: loan.kurs
            for alternative in result.alternatives
            for loan in alternative.components
        }
        assert kurs[LoanType.FIXED] == Decimal("95.90")

    def test_the_loans_have_the_terms(self, market):
        preset = market.data.preset(MarketQuery())
        loans = {
            loan.loan_type: loan
            for alternative in preset.calculation.alternatives
            for loan in alternative.components
        }
        for term in preset.terms:
            assert getattr(loans[term.loan_type], term.name) == term.value
        assert preset.calculation.start_date == date(2026, 12, 27)
        assert len(calculate(preset.calculation).alternatives) == 3

    def test_query_changes_only_the_bidragssats(self, market):
        nordea = market.terms()
        rd = market.terms(institute="rd", ltv="0.4")
        assert rd[LoanType.FIXED, "bidragssats"].value == Decimal("0.00206")
        changed = {
            name
            for (loan_type, name) in rd
            if rd[loan_type, name] != nordea[loan_type, name]
        }
        assert changed == {"bidragssats"}

    @pytest.mark.parametrize("ltv", ["0", "0.81"])
    def test_ltv_outside_the_realkredit_limit(self, ltv):
        with pytest.raises(ValueError, match="ltv"):
            MarketQuery(ltv=ltv)

    @pytest.mark.parametrize("source", SOURCES, ids=lambda s: s.name)
    def test_source_that_never_worked_gives_defaults(self, market, source):
        market.down = {source}
        terms = market.terms()
        for loan_type, name in source.provides:
            term = terms[loan_type, name]
            assert term.status == TermStatus.DEFAULT
            assert term.value == getattr(DEFAULT_TERMS[loan_type], name)
            assert term.source == source.name
            assert term.problem == "TimeoutError: timed out"
            assert term.as_of is None and term.retrieved_at is None
        live = {key for key, t in terms.items() if t.status == TermStatus.LIVE}
        assert live == self.LIVE.keys() - set(source.provides)

    def test_source_that_stops_working_gives_its_last_value(self, market):
        first = market.terms()[LoanType.F1, "rate"]
        market.now += timedelta(hours=7)
        market.down = {F1}
        stale = market.terms()[LoanType.F1, "rate"]
        assert stale == first.model_copy(
            update={"status": TermStatus.STALE, "problem": "TimeoutError: timed out"}
        )


class TestDownloads:
    def test_reading_is_kept_for_six_hours(self, market):
        market.terms()
        market.now += timedelta(hours=5, minutes=59)
        market.terms(institute="rd")
        assert len(market.downloads) == len(SOURCES)
        market.now += timedelta(minutes=1)
        market.terms()
        assert len(market.downloads) == 2 * len(SOURCES)

    def test_failed_source_waits_before_the_next_try(self, market):
        market.down = {F1}
        market.terms()
        market.now += timedelta(minutes=14)
        market.terms()
        assert market.downloads.count(F1.name) == 1
        market.down = set()
        market.now += timedelta(minutes=1)
        assert market.terms()[LoanType.F1, "rate"].status == TermStatus.LIVE
        assert market.downloads.count(F1.name) == 2
        assert market.downloads.count(DESTR.name) == 1

    def test_concurrent_callers_share_one_download(self, market):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: market.terms(), range(8)))
        assert len(market.downloads) == len(SOURCES)


# ─── Adapters ────────────────────────────────────────────────────────


class TestHttp:
    @pytest.fixture
    def client(self, market, monkeypatch) -> TestClient:
        monkeypatch.setattr(http_server, "market_data", market.data)
        return TestClient(http_server.app)

    def test_market_preset(self, client, market):
        response = client.get("/api/market-preset", params={"institute": "rd"})
        expected = market.data.preset(MarketQuery(institute="rd"))
        assert response.json() == expected.model_dump(mode="json")
        calculation = client.post("/api/calculate", json=response.json()["calculation"])
        assert calculation.status_code == 200

    @pytest.mark.parametrize(
        "params", [{"institute": "danske"}, {"ltv": "0.9"}, {"lvt": "0.6"}]
    )
    def test_wrong_query(self, client, params):
        assert client.get("/api/market-preset", params=params).status_code == 422

    def test_all_sources_down(self, client, market):
        market.down = set(SOURCES)
        terms = client.get("/api/market-preset").json()["terms"]
        assert {term["status"] for term in terms} == {"default"}

    def test_pages_and_fixed_preset_do_not_download(self, client, market):
        for path in ("/", "/resultater/alternativ/1", "/api/presets/default"):
            assert client.get(path).status_code == 200
        assert market.downloads == []


class TestMcp:
    @pytest.fixture(autouse=True)
    def market_data(self, market, monkeypatch):
        monkeypatch.setattr(mcp_server, "market_data", market.data)

    @staticmethod
    def _call(name: str, **arguments) -> dict:
        result = asyncio.run(mcp_server.mcp.call_tool(name, arguments))
        return result.structured_content

    def test_calculation_goes_into_calculate_mortgage(self, market):
        preset = self._call("get_market_preset", institute="rd", ltv=0.6)
        expected = market.data.preset(
            MarketQuery(institute="rd", ltv="0.6")
        ).calculation
        assert CalculatorInput.model_validate(preset["calculation"]) == expected
        given = {k: v for k, v in preset["calculation"].items() if v is not None}
        result = self._call("calculate_mortgage", **given, include_years=True)
        assert CalculatorResult.model_validate(result) == calculate(expected)

    def test_wrong_ltv(self):
        with pytest.raises(Exception, match="less than or equal to 0.8"):
            self._call("get_market_preset", ltv=0.9)
