"""Loans on today's market terms: a request in which a loan can leave out its terms.

A loan with `market_terms` names an institute. `calculate_request()` fills in the terms
that the loan does not give, and lists them in the result with their source. A value
that the caller gives always wins. The engine gets an ordinary `CalculatorInput`, and a
request without such loans does not use the network.
"""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    create_model,
)

from .engine import (
    KURSFRADRAG,
    calculate,
    is_kontantlaan,
    kurs_after_fradrag,
    provenu_shares,
)
from .market_data import MarketData
from .market_sources import (
    BIDRAGSSATSER,
    CITA_OFFERS,
    DESTR,
    FIXED_OFFERS,
    FLEX_OFFERS,
    Institute,
    Obligation,
    Offers,
    Source,
    average_bidragssats,
)
from .models import (
    CalculatorInput,
    CalculatorResult,
    Ejendomstype,
    FinancingAlternative,
    LoanComponent,
    LoanSpec,
    LoanType,
)
from .price_lists import PRICE_LISTS

# ─── The request ─────────────────────────────────────────────────────

_STRICT = ConfigDict(extra="forbid")


def _fields_of(model: type[BaseModel], **changed: Any) -> dict[str, Any]:
    """The fields of an input model, for a request model. None is written twice."""
    fields = {n: (f.annotation, copy(f)) for n, f in model.model_fields.items()}
    return fields | changed


# The rules between the fields apply after the terms are filled in, in LoanSpec.
MarketLoan = create_model(
    "MarketLoan",
    __config__=_STRICT,
    __doc__="""A realkreditlån on the market terms of an institute.

    It has the fields of LoanSpec. Leave out rate, kurs, reference_rate, margin,
    bidragssats and udstedelsesomkostninger to get today's values.
    """,
    **_fields_of(
        LoanSpec,
        component=(Literal[LoanComponent.REALKREDIT], ...),
        market_terms=(
            Institute,
            Field(
                ...,
                description="The institute whose offers apply. Its "
                "presence asks for market terms: each term that this loan does not "
                "give is filled in, and the result lists it.",
            ),
        ),
    ),
)


def _kind_of_loan(loan: Any) -> str:
    asks = "market_terms" in loan if isinstance(loan, dict) else type(loan) != LoanSpec
    return "market" if asks else "loan"


_LoanRequest = Annotated[
    Annotated[LoanSpec, Tag("loan")] | Annotated[MarketLoan, Tag("market")],
    Discriminator(_kind_of_loan),
]
AlternativeRequest = create_model(
    "AlternativeRequest",
    __config__=_STRICT,
    __doc__="One financing proposal. Each loan can ask for market terms.",
    **_fields_of(
        FinancingAlternative,
        components=(
            list[_LoanRequest],
            copy(FinancingAlternative.model_fields["components"]),
        ),
    ),
)
CalculationRequest = create_model(
    "CalculationRequest",
    __config__=_STRICT,
    __doc__="A CalculatorInput in which a loan can ask for market terms.",
    **_fields_of(
        CalculatorInput,
        alternatives=(
            list[AlternativeRequest],
            copy(CalculatorInput.model_fields["alternatives"]),
        ),
    ),
)


# ─── The result ──────────────────────────────────────────────────────


class TermStatus(str, Enum):
    """How current a market term is."""

    LIVE = "live"  # the source, read successfully within the last hours
    STALE = "stale"  # the source, but it fails now: the last value it gave
    PRICE_LIST = "price_list"  # a price list that we copied on its date


class MarketTerm(BaseModel):
    """One term that the request left out, and where its value comes from."""

    alternative: int = Field(description="Index in `alternatives`, from 0.")
    component: int = Field(description="Index in `components`, from 0.")
    name: str = Field(description="The name of the field in `LoanSpec`.")
    value: Decimal
    status: TermStatus
    source: str
    url: str
    as_of: date | None = Field(
        description="The date that the source gives for the value. It can be in the "
        "future: the date a rate applies from. None if the source gives no date."
    )
    retrieved_at: datetime | None = Field(
        description="When we read the source. None for a price list."
    )
    problem: str | None = Field(description="Why a value is stale.")


class CalculationResponse(CalculatorResult):
    """The result, and the market terms that it uses."""

    market_terms: list[MarketTerm] = Field(
        description="The terms that were filled in. Empty if no loan asked for them."
    )


# ─── Fill in the terms ───────────────────────────────────────────────

# T-lån: the rate of a loan that is refinanced each year, as F1. DESTR
# or CIBOR: no source has a bidragssats, so we use the other short rate, CITA.
_SAME_RATE_AS = {LoanType.T: LoanType.F1}
_SAME_BIDRAG_AS = {
    LoanType.T: LoanType.F1,
    LoanType.DESTR: LoanType.CITA,
    LoanType.CIBOR: LoanType.CITA,
}

# The part of the property value that realkredit covers when we do not know the value.
_DEFAULT_LTV = Decimal("0.8")


@dataclass
class _Loan:
    """One loan that asks for market terms, while its terms are filled in."""

    alternative: int
    component: int
    request: BaseModel
    terms: list[MarketTerm] = field(default_factory=list)

    @property
    def given(self) -> dict[str, Any]:
        """The fields that the caller gave."""
        return {
            name: getattr(self.request, name)
            for name in self.request.model_fields_set - {"market_terms"}
            if getattr(self.request, name) is not None
        }

    def fill(self, data: MarketData, source: Source, **values: Any) -> None:
        """Take terms from a source, as functions of its data. A given term stays."""
        for name, value_in in values.items():
            if name in self.given:
                continue
            snapshot = data.read(source)
            self._add(
                name,
                value_in(snapshot.reading.data),
                TermStatus.STALE if snapshot.problem else TermStatus.LIVE,
                source=source.name,
                url=source.url,
                as_of=snapshot.reading.as_of,
                retrieved_at=snapshot.retrieved_at,
                problem=snapshot.problem,
            )

    def _add(self, name: str, value: Decimal, status: TermStatus, **origin) -> None:
        self.terms.append(
            MarketTerm(
                alternative=self.alternative,
                component=self.component,
                name=name,
                value=value,
                status=status,
                **origin,
            )
        )

    def spec(self) -> LoanSpec:
        """The loan with the terms that it has so far."""
        found = {term.name: term.value for term in self.terms}
        return LoanSpec.model_validate(self.given | found)

    def fill_rates(self, data: MarketData) -> None:
        """Fill in the rate and the kurs that the institute offers.

        Raises ValueError if we cannot read an offer of the institute: a rate from
        another institute would make a comparison wrong.
        """
        loan_type = self.request.loan_type
        if loan_type == LoanType.FIXED:
            self._fill_obligation(data)
        elif loan_type == LoanType.CITA:
            # Our reference_rate is what the institute adds its rentetillæg to
            self._fill_offer(
                data,
                CITA_OFFERS,
                reference_rate=lambda loan: loan.coupon - loan.margin,
                margin=lambda loan: loan.margin,
            )
        elif loan_type == LoanType.DESTR:
            self.fill(data, DESTR, reference_rate=lambda rate: rate)
            self._fill_offer(data, {}, margin=None)
        elif loan_type == LoanType.CIBOR:
            self._fill_offer(data, {}, reference_rate=None, margin=None)
        else:
            key = (
                _SAME_RATE_AS.get(loan_type, loan_type),
                self.request.interest_only_years == 0,
            )

            def rate(offers: Offers) -> Decimal:
                if key not in offers.flex_rates:
                    raise self._no_offer("rate")
                return offers.flex_rates[key]

            self._fill_offer(data, FLEX_OFFERS, rate=rate)

    def _fill_offer(
        self, data: MarketData, sources: dict[Institute, Source], **values: Any
    ) -> None:
        """Take terms from the offers of the institute that the loan names."""
        missing = [name for name in values if name not in self.given]
        if not missing:
            return
        if self.request.market_terms not in sources:
            raise self._no_offer(*missing)
        self.fill(data, sources[self.request.market_terms], **values)

    def _no_offer(self, *names: str) -> ValueError:
        return ValueError(
            f"no market value for {' and '.join(names)} of a "
            f"{self.request.loan_type.value.upper()} loan from "
            f"{self.request.market_terms.value}: give it in the request"
        )

    def _fill_obligation(self, data: MarketData) -> None:
        """Take the rate and the kurs from the same obligation.

        A given rate selects the obligation with that coupon. Without one it is the
        highest coupon that is open, so the kurs nearest to 100.
        """
        request, given = self.request, self.given
        if {"rate", "kurs"} <= given.keys():
            return
        if given.keys() & {"kurs", "coupon_rate"}:
            raise ValueError("kurs and coupon_rate belong to a rate: give the rate too")

        def obligation(offers: Offers) -> Obligation:
            fits = [
                o
                for o in offers.obligations
                if o.maturity_years >= request.maturity_years
                and o.interest_only_years >= request.interest_only_years
                and (o.interest_only_years > 0) == (request.interest_only_years > 0)
                and o.coupon == given.get("rate", o.coupon)
            ]
            if not fits:
                raise self._no_offer(*(n for n in ("rate", "kurs") if n not in given))
            return min(
                fits, key=lambda o: (o.maturity_years, o.interest_only_years, -o.coupon)
            )

        self._fill_offer(
            data,
            FIXED_OFFERS,
            rate=lambda offers: obligation(offers).coupon,
            # The offer has the kurs that the institute pays out. The engine needs the
            # market kurs, and subtracts its own kursfradrag.
            kurs=lambda offers: obligation(offers).kurs + KURSFRADRAG,
        )

    def fill_bidragssats(self, data: MarketData, bottom: Decimal, top: Decimal) -> None:
        """Fill in the bidragssats for this part of the property value."""
        request = self.request
        institute = request.market_terms
        loan_type = _SAME_BIDRAG_AS.get(request.loan_type, request.loan_type)
        extra = Decimal(0)
        if institute in PRICE_LISTS and request.payments_per_year == 4:
            extra = PRICE_LISTS[institute].quarterly_bidragstillaeg

        def bidragssats(table) -> Decimal:
            key = institute, loan_type, request.interest_only_years == 0
            if key not in table:
                raise ValueError(
                    f"{institute.value} has no {request.loan_type.value.upper()} loan: "
                    "give bidragssats in the request"
                )
            return average_bidragssats(table[key], bottom, top) + extra

        self.fill(data, BIDRAGSSATSER, bidragssats=bidragssats)

    def fill_costs(self, provenu: Decimal) -> None:
        """Fill in the udstedelsesomkostninger for this provenu."""
        if self.given.keys() & {
            "udstedelsesomkostninger_pct",
            "udstedelsesomkostninger_kr",
        }:
            return
        institute = self.request.market_terms
        if institute not in PRICE_LISTS:
            raise ValueError(
                f"no price list for {institute.value}: "
                "give udstedelsesomkostninger_pct or udstedelsesomkostninger_kr"
            )
        prices = PRICE_LISTS[institute]
        spec = self.spec()
        kurs = Decimal(100) if is_kontantlaan(spec) else kurs_after_fradrag(spec)
        self._add(
            "udstedelsesomkostninger_kr",
            prices.udstedelsesomkostninger(provenu, kurs),
            TermStatus.PRICE_LIST,
            source=prices.name,
            url=prices.url,
            as_of=prices.as_of,
            retrieved_at=None,
            problem=None,
        )


def fill_market_terms(
    request: CalculationRequest, data: MarketData
) -> tuple[CalculatorInput, list[MarketTerm]]:
    """The input for the engine, and the terms that were filled in.

    Raises ValueError if a loan needs a term that no source has, and
    SourceUnavailable if the source fails.
    """
    loans = [
        [
            _Loan(a, c, loan) if isinstance(loan, MarketLoan) else loan
            for c, loan in enumerate(alternative.components)
        ]
        for a, alternative in enumerate(request.alternatives)
    ]

    def to_input() -> CalculatorInput:
        fields = {n: getattr(request, n) for n in request.model_fields_set}
        fields["alternatives"] = [
            FinancingAlternative(
                label=alternative.label,
                components=[x.spec() if isinstance(x, _Loan) else x for x in parts],
            )
            for alternative, parts in zip(request.alternatives, loans, strict=True)
        ]
        return CalculatorInput(**fields)

    filled = [loan for parts in loans for loan in parts if isinstance(loan, _Loan)]
    for loan in filled:
        loan.fill_rates(data)
    input = to_input()
    if not filled:
        return input, []
    # The bidragssats and the costs depend on the size of the loan.
    for alternative, parts in zip(input.alternatives, loans, strict=True):
        shares = provenu_shares(input, alternative.components)
        for loan, share, (bottom, top) in zip(
            parts, shares, _property_parts(input, alternative, shares), strict=True
        ):
            if isinstance(loan, _Loan):
                if "bidragssats" not in loan.given:
                    _check_home(input, share)
                    loan.fill_bidragssats(data, bottom, top)
                loan.fill_costs(input.desired_provenu * share)
    return to_input(), [term for loan in filled for term in loan.terms]


def _check_home(input: CalculatorInput, share: Decimal) -> None:
    if input.ejendomstype not in (None, Ejendomstype.PRIVATE):
        raise ValueError(
            "the market has a bidragssats only for ejendomstype 'private': "
            "give bidragssats in the request"
        )
    if share <= 0:
        raise ValueError("a loan with market_terms needs a provenu_share above 0")


def _property_parts(
    input: CalculatorInput, alternative: FinancingAlternative, shares: list[Decimal]
) -> list[tuple[Decimal, Decimal]]:
    """The part of the property value that each loan covers, from bottom to top.

    The first realkreditlån has the lowest part. Without a property value, realkredit
    covers 80%, the most for a private home. A bank loan covers nothing here.
    """
    is_realkredit = [
        loan.component == LoanComponent.REALKREDIT for loan in alternative.components
    ]
    covered = [s if r else Decimal(0) for s, r in zip(shares, is_realkredit)]
    if input.ejendomsvaerdi:
        scale = input.desired_provenu / input.ejendomsvaerdi
    else:
        scale = _DEFAULT_LTV / (sum(covered) or 1)
    parts, bottom = [], Decimal(0)
    for part in covered:
        parts.append((bottom, bottom + part * scale))
        bottom += part * scale
    return parts


def calculate_request(
    request: CalculationRequest, data: MarketData
) -> CalculationResponse:
    """Fill in the market terms and calculate. See `fill_market_terms` for errors."""
    input, terms = fill_market_terms(request, data)
    return CalculationResponse(**dict(calculate(input)), market_terms=terms)
