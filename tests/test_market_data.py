"""Tests of the market data. They run offline, on excerpts of the pages.

The files in tests/fixtures/ are from 27 December 2026. They have the tables and
headings of the pages, without scripts and attributes.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from boligregner import http_server, market_sources, mcp_server
from boligregner.engine import calculate
from boligregner.market_data import MarketData
from boligregner.market_sources import (
    BIDRAGSSATSER,
    DESTR,
    FLEXKORT,
    NORDEA,
    RD_FIXED,
    RD_FLEX,
    SOURCES,
    CitaLoan,
    Institute,
    Obligation,
    average_bidragssats,
    parse_bidragssatser,
    parse_destr,
    parse_flexkort,
    parse_nordea,
    parse_rd_fixed,
    parse_rd_flex,
)
from boligregner.market_terms import (
    CalculationRequest,
    CalculationResponse,
    MarketLoan,
    TermStatus,
    calculate_request,
    fill_market_terms,
)
from boligregner.models import CalculatorInput, LoanSpec, LoanType
from boligregner.price_lists import PRICE_LISTS

FIXTURES = Path(__file__).parent / "fixtures"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


READINGS = {
    DESTR: lambda: parse_destr(_read("dst_destr.csv")),
    RD_FIXED: lambda: parse_rd_fixed(_read("rd_fixed.json")),
    RD_FLEX: lambda: parse_rd_flex(_read("rd_flex.json")),
    FLEXKORT: lambda: parse_flexkort(_read("rd_flexkort.html")),
    NORDEA: lambda: parse_nordea(_read("nordea_kurser.html")),
    BIDRAGSSATSER: lambda: parse_bidragssatser(_read("mybanker_bidragssatser.html")),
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


class TestParseRdFixed:
    def test_obligationer_that_are_open_for_an_offer(self):
        """Not 5% above 100, not 1% without a price today, and not a closed bond."""
        reading = parse_rd_fixed(_read("rd_fixed.json"))
        assert set(reading.data.obligations) == {
            Obligation(10, 0, Decimal("0.02"), Decimal("92.7044")),
            Obligation(20, 0, Decimal("0.03"), Decimal("92.05")),
            Obligation(20, 0, Decimal("0.04"), Decimal("97.9737")),
            Obligation(30, 0, Decimal("0.04"), Decimal("95.8616")),
            Obligation(30, 10, Decimal("0.04"), Decimal("94.4057")),
            Obligation(30, 30, Decimal("0.04"), Decimal("92.6037")),
        }
        assert reading.as_of == date(2026, 12, 23)

    @pytest.mark.parametrize("text", ["", "[]", "[{}]", "<html>"])
    def test_unexpected_answer(self, text):
        with pytest.raises((ValueError, KeyError)):
            parse_rd_fixed(text)


class TestParseRdFlex:
    def test_offered_rates(self):
        reading = parse_rd_flex(_read("rd_flex.json"))
        assert reading.data.flex_rates == {
            (LoanType.F1, True): Decimal("0.0338"),
            (LoanType.F3, True): Decimal("0.032452"),
            (LoanType.F5, True): Decimal("0.03304"),
            (LoanType.F1, False): Decimal("0.0338"),
            (LoanType.F3, False): Decimal("0.032228"),
            (LoanType.F5, False): Decimal("0.0328"),
        }
        assert reading.as_of == date(2026, 12, 23)

    @pytest.mark.parametrize(
        ("old", "new", "message"),
        [
            ("FlexLoan_F3_With", "FlexLoan_F4_With", "no FlexLoan_F3_WithInstallment"),
            ('"offerrate": "3.38"', '"offerrate": "-"', "unexpected text '-'"),
            ('"offerrate": "3.38"', '"offerrate": "338"', "not between 0 and 20"),
        ],
    )
    def test_unexpected_answer(self, old, new, message):
        with pytest.raises(ValueError, match=message):
            parse_rd_flex(_read("rd_flex.json").replace(old, new))


class TestParseFlexkort:
    PAGE = "rd_flexkort.html"

    def test_bond_that_is_open_at_its_newest_fixing(self):
        reading = parse_flexkort(_read(self.PAGE))
        assert reading.data == CitaLoan(
            coupon=Decimal("0.0302"), margin=Decimal("0.005")
        )
        assert reading.as_of == date(2027, 1, 1)

    @pytest.mark.parametrize(
        ("old", "new", "message"),
        [
            ("<td>Ja</td>", "<td>Nej</td>", "0 bonds are open"),
            ("<td>Nej</td>", "<td>Ja</td>", "3 bonds are open"),
            ("3,02", "302", "not between"),
        ],
    )
    def test_unexpected_page(self, old, new, message):
        with pytest.raises(ValueError, match=message):
            parse_flexkort(_read(self.PAGE).replace(old, new))


class TestParseNordea:
    PAGE = "nordea_kurser.html"

    def test_coupon_and_kurs_of_each_obligation(self):
        reading = parse_nordea(_read(self.PAGE))
        four = Decimal("0.04")
        assert reading.data.obligations == (
            Obligation(15, 0, four, Decimal("97.93")),
            Obligation(20, 0, four, Decimal("97.93")),
            Obligation(30, 0, four, Decimal("95.90")),
            Obligation(30, 10, four, Decimal("94.55")),
            Obligation(30, 30, four, Decimal("92.68")),
        )
        assert reading.as_of == date(2026, 12, 21)

    def test_kontantrente_of_f3_and_f5(self):
        """Nordea has no F1 for new loans."""
        assert parse_nordea(_read(self.PAGE)).data.flex_rates == {
            (LoanType.F3, True): Decimal("0.0317"),
            (LoanType.F5, True): Decimal("0.0329"),
            (LoanType.F3, False): Decimal("0.0314"),
            (LoanType.F5, False): Decimal("0.0327"),
        }

    @pytest.mark.parametrize(
        ("old", "new", "message"),
        [
            ("30-årigt Obligationslån<", "30 år<", "unexpected text '30 år'"),
            ("95,90", "", "unexpected text ''"),
            ("Kuponrente<", "Rente<", "no table"),
            ("Kontantrente<", "Rente<", "no table"),
            ("<td>F3<", "<td>F4<", "no F3"),
        ],
    )
    def test_unexpected_page(self, old, new, message):
        with pytest.raises(ValueError, match=message):
            parse_nordea(_read(self.PAGE).replace(old, new))


class TestParseBidragssatser:
    PAGE = "mybanker_bidragssatser.html"

    @pytest.mark.parametrize(
        ("institute", "with_afdrag", "without"),
        [
            # FIXED, F1, F3, F5 and CITA. Jyske Realkredit has no CITA loan.
            (
                Institute.JYSKE,
                ("0.5625", "0.7500", "0.9250", "0.7750", None),
                ("0.7175", "1.0175", "1.1925", "0.9300", None),
            ),
            (
                Institute.NYKREDIT,
                ("0.7375", "1.1750", "1.0750", "0.8750", "0.9000"),
                ("0.9050", "1.4250", "1.3250", "1.1250", "1.1500"),
            ),
            (
                Institute.NORDEA,
                ("0.5375", "1.0500", "0.9500", "0.7500", "0.7500"),
                ("0.7125", "1.2413", "1.1413", "0.9413", "0.9413"),
            ),
            (
                Institute.RD,
                ("0.5105", "0.9725", "0.9225", "0.7225", "0.8063"),
                ("0.7105", "1.1725", "1.1225", "0.9225", "1.0063"),
            ),
        ],
    )
    def test_average_is_the_overview_of_the_page(self, institute, with_afdrag, without):
        """The page has the averages for 0-80% in its first table. We do not read it."""
        bidragssatser = parse_bidragssatser(_read(self.PAGE)).data
        types = (LoanType.FIXED, LoanType.F1, LoanType.F3, LoanType.F5, LoanType.CITA)
        for afdrag, percentages in ((True, with_afdrag), (False, without)):
            for loan_type, percent in zip(types, percentages):
                key = institute, loan_type, afdrag
                if percent is None:
                    assert key not in bidragssatser
                    continue
                average = average_bidragssats(
                    bidragssatser[key], Decimal(0), Decimal("0.8")
                )
                assert average == Decimal(percent) / 100

    @pytest.mark.parametrize(
        ("bottom", "top", "expected"),
        [("0", "0.2", "0.01"), ("0", "0.4", "0.01"), ("0", "0.5", "0.012")]
        + [("0.4", "0.6", "0.02"), ("0.5", "0.7", "0.025")],
    )
    def test_average_has_only_the_bands_of_the_loan(self, bottom, top, expected):
        per_band = [Decimal("0.01"), Decimal("0.02"), Decimal("0.03")]
        average = average_bidragssats(per_band, Decimal(bottom), Decimal(top))
        assert average == Decimal(expected)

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


# ─── Price lists ─────────────────────────────────────────────────────


class TestUdstedelsesomkostninger:
    def test_costs_of_a_loan_at_par(self):
        """2.5 million kr. at Realkredit Danmark. The loan also pays its own costs."""
        costs = PRICE_LISTS[Institute.RD].udstedelsesomkostninger(
            Decimal(2_500_000), Decimal(100)
        )
        hovedstol = 2_542_000  # 2,541,413 rounded up
        provision = (2_500_000 + float(costs)) * 0.0015
        assert float(costs) == pytest.approx(
            4000 + provision + 1825 + hovedstol * 0.0125, abs=1
        )

    def test_a_low_kurs_needs_a_larger_pantebrev(self):
        prices = PRICE_LISTS[Institute.RD]
        at_par = prices.udstedelsesomkostninger(Decimal(2_500_000), Decimal(100))
        below = prices.udstedelsesomkostninger(Decimal(2_500_000), Decimal(80))
        assert 7000 < below - at_par < 9000

    @pytest.mark.parametrize(
        ("kursvaerdi", "provision"),
        [(1_000_000, 1500), (2_500_000, 3000), (3_000_000, 3000), (5_000_000, 5000)],
    )
    def test_afregningsprovision_of_nordea(self, kursvaerdi, provision):
        prices = PRICE_LISTS[Institute.NORDEA]
        assert prices.afregningsprovision(Decimal(kursvaerdi)) == provision


# ─── Market terms ────────────────────────────────────────────────────


class _Market:
    """`MarketData` on the fixtures, with a clock and with sources that can fail."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 27, 12, tzinfo=UTC)
        self.down = set()
        self.downloads = []
        self.data = MarketData(
            {source: self._fetch(source) for source in SOURCES}, lambda: self.now
        )

    def _fetch(self, source):
        def fetch():
            self.downloads.append(source)
            if source in self.down:
                raise TimeoutError("timed out")
            return READINGS[source]()

        return fetch

    def fill(self, *loans, **input):
        """The filled loans, and per loan its terms by name."""
        filled, terms = fill_market_terms(_request(*loans, **input), self.data)
        return filled.alternatives[0].components, [
            {t.name: t for t in terms if t.component == i} for i in range(len(loans))
        ]


def _loan(loan_type="f1", **changes) -> dict:
    loan = {
        "component": "realkredit",
        "loan_type": loan_type,
        "maturity_years": 30,
        "market_terms": "rd",
    }
    return loan | changes


def _data(*loans, **input) -> dict:
    return {
        "desired_provenu": 2_500_000,
        "start_date": "2026-12-27",
        "alternatives": [{"label": "A", "components": list(loans)}],
    } | input


def _request(*loans, **input):
    return CalculationRequest.model_validate(_data(*loans, **input))


@pytest.fixture
def market() -> _Market:
    return _Market()


class TestMarketTerms:
    @pytest.mark.parametrize(
        ("loan", "expected"),
        [
            (
                _loan("fixed"),
                {"rate": "0.04", "kurs": "95.9616", "bidragssats": "0.005605"},
            ),
            (_loan("f1"), {"rate": "0.0338", "bidragssats": "0.010225"}),
            (_loan("f3"), {"rate": "0.032452", "bidragssats": "0.009725"}),
            (_loan("f5"), {"rate": "0.03304", "bidragssats": "0.007725"}),
            (
                _loan("t", fixed_monthly_ydelse="12000"),
                {"rate": "0.0338", "bidragssats": "0.010225"},
            ),
            (
                _loan("cita"),
                {
                    "reference_rate": "0.0252",
                    "margin": "0.005",
                    "bidragssats": "0.008563",
                },
            ),
            (
                _loan("destr", margin="0.004"),
                {"reference_rate": "0.02255", "bidragssats": "0.008563"},
            ),
            (
                _loan("cibor", reference_rate="0.025", margin="0.004"),
                {"bidragssats": "0.008563"},
            ),
            (
                _loan("f5", interest_only_years=10),
                {"rate": "0.0328", "bidragssats": "0.009725"},
            ),
            (
                _loan("fixed", interest_only_years=10),
                {"rate": "0.04", "kurs": "94.5057", "bidragssats": "0.007605"},
            ),
            # The shortest obligation that covers the term, at its highest coupon
            (
                _loan("fixed", maturity_years=17),
                {"rate": "0.04", "kurs": "98.0737", "bidragssats": "0.005605"},
            ),
            # A given rate selects the obligation
            (
                _loan("fixed", maturity_years=20, rate="0.03"),
                {"kurs": "92.15", "bidragssats": "0.005605"},
            ),
        ],
    )
    def test_terms_of_each_loan_type(self, market, loan, expected):
        (spec,), (terms,) = market.fill(loan)
        costs = terms.pop("udstedelsesomkostninger_kr")
        assert {name: t.value for name, t in terms.items()} == {
            name: Decimal(value) for name, value in expected.items()
        }
        assert {t.status for t in terms.values()} == {TermStatus.LIVE}
        assert costs.status == TermStatus.PRICE_LIST
        assert costs.as_of == date(2026, 9, 23)
        for name, term in (terms | {costs.name: costs}).items():
            assert getattr(spec, name) == term.value

    def test_the_rates_follow_the_institute(self, market):
        for loan, nordea, rd in (
            (_loan("f3"), "0.0317", "0.032452"),
            (_loan("f5", interest_only_years=10), "0.0327", "0.0328"),
        ):
            for institute, rate in (("nordea", nordea), ("rd", rd)):
                _, (terms,) = market.fill(loan | {"market_terms": institute})
                assert terms["rate"].value == Decimal(rate)

    @pytest.mark.parametrize(
        ("loan_type", "institute"),
        [("f1", "nordea"), ("cita", "nordea")]
        + [(t, i) for t in ("fixed", "f3", "cita") for i in ("nykredit", "jyske")],
    )
    def test_no_rate_from_another_institute(self, market, loan_type, institute):
        message = f"of a {loan_type.upper()} loan from {institute}"
        with pytest.raises(ValueError, match=message):
            market.fill(_loan(loan_type, market_terms=institute))

    def test_own_rate_with_the_bidrag_and_costs_of_the_institute(self, market):
        _, (terms,) = market.fill(_loan("f3", market_terms="nykredit", rate="0.032"))
        assert set(terms) == {"bidragssats", "udstedelsesomkostninger_kr"}
        assert terms["bidragssats"].value == Decimal("0.01075")

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("rate", "0.03"),
            ("bidragssats", "0"),
            ("udstedelsesomkostninger_kr", "1000"),
            ("udstedelsesomkostninger_pct", "0"),
        ],
    )
    def test_a_given_value_wins(self, market, name, value):
        (spec,), (terms,) = market.fill(_loan("f1", **{name: value}))
        assert getattr(spec, name) == Decimal(value)
        assert name not in terms
        if name.startswith("udstedelse"):
            assert "udstedelsesomkostninger_kr" not in terms

    def test_a_source_without_a_missing_term_is_not_read(self, market):
        market.fill(_loan("f1", rate="0.03", bidragssats="0.01"))
        assert market.downloads == []

    def test_null_means_not_given(self, market):
        _, (terms,) = market.fill(_loan("f1", rate=None))
        assert "rate" in terms

    def test_origin_of_a_live_term(self, market):
        _, (terms,) = market.fill(_loan("fixed", market_terms="nordea"))
        term = terms["kurs"]
        assert (term.source, term.url) == (NORDEA.name, NORDEA.url)
        assert term.as_of == date(2026, 12, 21)
        assert term.retrieved_at == market.now
        assert term.problem is None

    def test_the_fixed_loan_pays_out_the_kurs_on_the_page(self, market):
        for institute, kurs in (("nordea", "95.90"), ("rd", "95.8616")):
            request = _request(_loan("fixed", market_terms=institute))
            result = calculate_request(request, market.data)
            assert result.alternatives[0].components[0].kurs == Decimal(kurs)

    def test_the_costs_fit_the_result(self, market):
        """The engine has the same hovedstol as the price list used."""
        nordea = {"market_terms": "nordea"}
        for loan in (_loan("fixed", **nordea), _loan("f3", **nordea)):
            result = calculate_request(_request(loan), market.data)
            component = result.alternatives[0].components[0]
            kursvaerdi = component.kontant + component.udstedelsesomkostninger
            expected = (
                3500
                + PRICE_LISTS[Institute.NORDEA].afregningsprovision(kursvaerdi)
                + 1825
                + component.hovedstol * Decimal("0.0125")
            )
            assert abs(component.udstedelsesomkostninger - expected) <= 15

    def test_bidrag_follows_the_part_of_the_home(self, market):
        """1 of 5 million kr. is within 0-40%."""
        input = {"ejendomsvaerdi": 5_000_000, "ejendomstype": "private"}
        _, (terms,) = market.fill(
            _loan("f3", market_terms="nordea"), desired_provenu=1_000_000, **input
        )
        assert terms["bidragssats"].value == Decimal("0.0060")

    def test_the_second_realkreditlaan_is_on_top_of_the_first(self, market):
        half = {"provenu_share": "0.5", "market_terms": "nordea"}
        _, (first, second) = market.fill(_loan("f3", **half), _loan("f3", **half))
        assert first["bidragssats"].value == Decimal("0.0060")
        # Half in 40-60%, half in 60-80%
        assert second["bidragssats"].value == Decimal("0.0130")

    def test_a_bank_loan_does_not_change_the_bidragssats(self, market):
        bank = {
            "component": "bank",
            "loan_type": "f1",
            "rate": "0.05",
            "maturity_years": 20,
            "provenu_share": "0.2",
        }
        specs, (terms, none) = market.fill(
            _loan("f3", provenu_share="0.8", market_terms="nordea"), bank
        )
        assert terms["bidragssats"].value == Decimal("0.0095")
        assert none == {}
        assert specs[1] == LoanSpec.model_validate(bank)

    def test_realkredit_danmark_adds_to_the_bidragssats_of_quarterly_payments(
        self, market
    ):
        for payments, expected in ((4, "0.010225"), (12, "0.009725")):
            _, (terms,) = market.fill(_loan("f1", payments_per_year=payments))
            assert terms["bidragssats"].value == Decimal(expected)

    @pytest.mark.parametrize(
        ("loan", "input", "message"),
        [
            (_loan("fixed", rate="0.03"), {}, "no market value for kurs"),
            (_loan("fixed", kurs="99"), {}, "belong to a rate"),
            (
                _loan("fixed", maturity_years=35),
                {},
                "no market value for rate and kurs",
            ),
            (
                _loan("fixed", maturity_years=20, interest_only_years=10),
                {},
                None,  # uses the 30-year obligation with afdragsfrihed
            ),
            (_loan("destr"), {}, "no market value for margin of a DESTR loan"),
            (_loan("cibor"), {}, "reference_rate and margin of a CIBOR loan"),
            (_loan("t"), {}, "T requires fixed_monthly_ydelse"),
            (
                _loan(
                    "cita", market_terms="jyske", reference_rate="0.02", margin="0.01"
                ),
                {},
                "jyske has no CITA loan",
            ),
            (
                _loan("f1", market_terms="jyske", rate="0.03"),
                {},
                "no price list for jyske",
            ),
            (
                _loan("f1"),
                {"ejendomsvaerdi": 5_000_000, "ejendomstype": "leisure"},
                "only for ejendomstype 'private'",
            ),
            (_loan("f1", margin="0.01"), {}, "margin is not for F1"),
        ],
    )
    def test_loans_without_a_market_value(self, market, loan, input, message):
        if message is None:
            market.fill(loan, **input)
            return
        with pytest.raises(ValueError, match=message):
            market.fill(loan, **input)

    @pytest.mark.parametrize(
        "changes", [{"market_terms": "danske"}, {"component": "bank"}, {"rat": "0.03"}]
    )
    def test_wrong_request(self, changes):
        with pytest.raises(ValueError):
            _request(_loan("f1", **changes))

    def test_request_without_market_terms(self, market):
        loan = {k: v for k, v in _loan("f1").items() if k != "market_terms"}
        data = _data(loan | {"rate": "0.03"})
        result = calculate_request(CalculationRequest.model_validate(data), market.data)
        expected = calculate(CalculatorInput.model_validate(data))
        assert result.model_dump() == expected.model_dump() | {"market_terms": []}
        assert market.downloads == []
        with pytest.raises(ValueError, match="F1 requires rate"):
            CalculationRequest.model_validate(_data(loan))

    def test_market_loan_has_the_fields_of_a_loan(self):
        assert set(MarketLoan.model_fields) == {*LoanSpec.model_fields, "market_terms"}


class TestDownloads:
    def test_reading_is_kept_for_six_hours(self, market):
        market.fill(_loan())
        market.now += timedelta(hours=5, minutes=59)
        market.fill(_loan(payments_per_year=12))
        assert market.downloads == [RD_FLEX, BIDRAGSSATSER]
        market.now += timedelta(minutes=1)
        market.fill(_loan())
        assert len(market.downloads) == 4

    def test_source_that_stops_working_gives_its_last_value(self, market):
        _, (first,) = market.fill(_loan())
        market.now += timedelta(hours=7)
        market.down = {RD_FLEX}
        _, (stale,) = market.fill(_loan())
        assert stale["rate"] == first["rate"].model_copy(
            update={"status": TermStatus.STALE, "problem": "TimeoutError: timed out"}
        )
        assert stale["bidragssats"].status == TermStatus.LIVE

    def test_failed_source_waits_before_the_next_try(self, market):
        market.down = {RD_FLEX}
        for minutes, downloads in ((0, 1), (14, 1), (1, 2)):
            market.now += timedelta(minutes=minutes)
            with pytest.raises(Exception, match="FlexLån K fails: TimeoutError"):
                market.fill(_loan())
            assert market.downloads.count(RD_FLEX) == downloads

    def test_concurrent_callers_share_one_download(self, market):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: market.fill(_loan()), range(8)))
        assert market.downloads == [RD_FLEX, BIDRAGSSATSER]


# ─── Adapters ────────────────────────────────────────────────────────


class TestHttp:
    @pytest.fixture
    def client(self, market, monkeypatch) -> TestClient:
        monkeypatch.setattr(http_server, "market_data", market.data)
        return TestClient(http_server.app)

    def test_result_lists_the_market_terms(self, client, market):
        data = _data(_loan("f1"))
        response = client.post("/api/calculate", json=data)
        assert response.status_code == 200
        expected = calculate_request(
            CalculationRequest.model_validate(data), market.data
        )
        assert response.json() == expected.model_dump(mode="json")
        assert [t["name"] for t in response.json()["market_terms"]] == [
            "rate",
            "bidragssats",
            "udstedelsesomkostninger_kr",
        ]

    def test_no_market_value_is_a_wrong_request(self, client):
        response = client.post("/api/calculate", json=_data(_loan("destr")))
        assert response.status_code == 422
        assert "margin of a DESTR loan" in response.json()["detail"]

    def test_failed_source(self, client, market):
        market.down = {RD_FLEX}
        response = client.post("/api/calculate", json=_data(_loan("f1")))
        assert response.status_code == 503
        assert "FlexLån K fails" in response.json()["detail"]
        # A given rate does not need the source
        data = _data(_loan("f1", rate="0.03"))
        assert client.post("/api/calculate", json=data).status_code == 200

    def test_pages_and_presets_do_not_download(self, client, market):
        for path in ("/", "/resultater/alternativ/1", "/api/presets/default"):
            assert client.get(path).status_code == 200
        preset = client.get("/api/presets/default").json()
        assert client.post("/api/calculate", json=preset).status_code == 200
        assert market.downloads == []


class TestMcp:
    @pytest.fixture(autouse=True)
    def market_data(self, market, monkeypatch):
        monkeypatch.setattr(mcp_server, "market_data", market.data)

    @staticmethod
    def _call(**arguments) -> dict:
        result = asyncio.run(mcp_server.mcp.call_tool("calculate_mortgage", arguments))
        return result.structured_content

    def test_same_result_as_the_api(self, market):
        data = _data(_loan("f5"))
        expected = calculate_request(
            CalculationRequest.model_validate(data), market.data
        )
        result = self._call(**data, include_years=True)
        assert CalculationResponse.model_validate(result) == expected

    @pytest.mark.parametrize("down", [set(), {DESTR}])
    def test_errors_are_readable(self, market, down):
        market.down = down
        message = "DNRENTD fails" if down else "no market value for margin"
        with pytest.raises(Exception, match=message):
            self._call(**_data(_loan("destr")))
