"""MCP server wrapping the boligregner calculation engine as a callable tool.

Exposes two things to an MCP client:

* ``calculate_mortgage`` — a tool that builds a :class:`CalculatorInput` from its
  arguments (optionally starting from a named preset), runs
  :func:`boligregner.calculate`, and returns the full :class:`CalculatorResult`
  as JSON.
* ``boligregner://presets`` — a resource listing the available preset names.

The server is built with the ``mcp`` 2.x SDK (``MCPServer``).
Run it over stdio via :mod:`boligregner.mcp_cli`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools.base import Tool
from pydantic import ConfigDict

from .market_data import MarketData, SourceUnavailable
from .market_terms import AlternativeRequest, CalculationRequest, calculate_request
from .models import TaxDeduction
from .presets import PRESETS

market_data = MarketData()

# ─── Tools ───────────────────────────────────────────────────────────


def calculate_mortgage(
    desired_provenu: float | None = None,
    alternatives: list[AlternativeRequest] | None = None,
    start_date: str | None = None,
    horizon_years: int | None = None,
    tax_rate: float | None = None,
    rate_shocks: list[float] | None = None,
    preset: str | None = None,
    ejendomsvaerdi: float | None = None,
    ejendomstype: str | None = None,
    tax_deduction: TaxDeduction | None = None,
    home_sold_at_horizon: bool | None = None,
    include_years: bool = False,
) -> dict[str, Any]:
    """Calculate Danish mortgage financing alternatives with 5-year horizon
    analysis. Returns comparison table and periodeomkostninger for -2%/0%/+2%
    rate scenarios.

    Pass ``preset`` to start from a built-in configuration (call ``list_presets``
    for the names); any other argument you supply overrides the preset.  When no
    preset is given, ``desired_provenu``, ``alternatives``, and ``start_date``
    are required.

    Parameters
    ----------
    desired_provenu:
        Net cash the borrower wants (kr), e.g. 2500000.
    alternatives:
        List of financing alternatives.  Each is ``{"label": str,
        "components": [{...}]}``. A component is a loan with the fields of
        :class:`~boligregner.models.LoanSpec`, the same as in the HTTP API.
        ``component``, ``loan_type`` and ``maturity_years`` are required.
        Add ``market_terms`` with ``"rd"`` (Realkredit Danmark) or ``"nordea"`` to a
        realkreditlån to use what that institute offers today for the rate, kurs,
        bidragssats and costs that you leave out. For another institute, give all
        terms. The first call with it takes some seconds.
        CITA/CIBOR/DESTR loans need ``reference_rate`` and ``margin``; all other
        loans need ``rate``. A T-lån also needs ``fixed_monthly_ydelse``.
    start_date:
        Loan start date as ``YYYY-MM-DD``.
    horizon_years:
        Horizon period for the analysis (default 5).
    tax_rate:
        Tax value of interest + bidrag up to the yearly limit (default 0.336).
    rate_shocks:
        Rate-shock scenarios (default [-0.02, 0, 0.02]).
    preset:
        Built-in preset name to load first.
    ejendomsvaerdi:
        Property value in kr. When set with ejendomstype, the realkredit/
        banklån split is auto-computed from the LTV bracket.
    ejendomstype:
        Property type: ``"private"`` (80% LTV), ``"leisure"`` (75%), or
        ``"business"`` (70%). Required when ejendomsvaerdi is set.
    tax_deduction:
        Yearly limit for ``tax_rate``: ``"one_person"`` (50,000 kr. of interest
        + bidrag, default), ``"couple"`` (100,000 kr.) or ``"flat"`` (no limit,
        as boligregner.dk appears to do). The rest gets ``tax_rate`` minus 0.08.
    home_sold_at_horizon:
        True when the loans are redeemed because the home is sold: a kursgevinst on
        a kontantlån is then tax-free. Default false: it is taxed.
    include_years:
        True adds ``years`` to each alternative: rente, bidrag, afdrag, ydelse and
        restgæld for each year of the full term. It makes the result about 4 times
        as long.

    Returns
    -------
    dict
        The calculation result: ``desired_provenu``, ``start_date``,
        ``horizon_date``, ``tax_rate``, ``tax_deduction``, ``alternatives``. Each
        alternative has totals, its loans (``components``) and its horizon analysis
        (``scenarios``, one row per rate shock). ``monthly_ydelse_*`` are kr. per month,
        also for loans that pay quarterly. ``terminsydelse`` on each loan is
        the amount per payment, ``payments_per_year`` times a year. Both are the
        first payment. For a loan with afdragsfrihed,
        ``monthly_ydelse_with_afdrag_before_tax`` is the amount once afdrag starts.
        For a T-lån, ``fixed_monthly_ydelse`` is the actual payment: higher than the
        input if that was too low to pay off the loan within ``maturity_years``.
        ``market_terms`` lists each value that was filled in, with its source and
        date. Tell the user about them, above all if ``status`` is ``"stale"``.
    """
    if preset is not None and preset not in PRESETS:
        raise ToolError(
            f"Unknown preset {preset!r}. Available: {', '.join(sorted(PRESETS))}."
        )
    base = {} if preset is None else PRESETS[preset].model_dump()
    arguments = {
        "desired_provenu": desired_provenu,
        "alternatives": alternatives,
        "start_date": start_date,
        "horizon_years": horizon_years,
        "tax_rate": tax_rate,
        "tax_deduction": tax_deduction,
        "home_sold_at_horizon": home_sold_at_horizon,
        "rate_shocks": rate_shocks,
        "ejendomsvaerdi": ejendomsvaerdi,
        "ejendomstype": ejendomstype,
    }
    overrides = {name: value for name, value in arguments.items() if value is not None}
    try:
        request = CalculationRequest.model_validate(base | overrides)
        result = calculate_request(request, market_data)
    except (ValueError, SourceUnavailable) as exc:
        # Pydantic's ValidationError is a ValueError. Give the agent a readable message.
        raise ToolError(str(exc)) from exc
    exclude = None if include_years else {"alternatives": {"__all__": {"years"}}}
    return result.model_dump(mode="json", exclude=exclude)


def list_presets() -> dict[str, Any]:
    """List the built-in mortgage calculation presets.

    Returns
    -------
    dict
        ``{"presets": [{"name": str, "description": str}, ...]}`` describing each
        ready-made configuration available for the ``preset`` argument of
        ``calculate_mortgage``.
    """
    presets = []
    for name in sorted(PRESETS):
        preset = PRESETS[name]
        alts = ", ".join(a.label for a in preset.alternatives)
        presets.append(
            {
                "name": name,
                "description": f"{len(preset.alternatives)} alternative(s): {alts}.",
                "desired_provenu": str(preset.desired_provenu),
                "start_date": preset.start_date.isoformat(),
                "horizon_years": preset.horizon_years,
                "alternatives": [a.label for a in preset.alternatives],
            }
        )
    return {"presets": presets}


# ─── Server ──────────────────────────────────────────────────────────


def _strict_tool(fn: Callable[..., Any]) -> Tool:
    """Make a tool that rejects unknown arguments.

    The MCP SDK ignores them, so a misspelled name would give a wrong result
    without a warning.
    """
    tool = Tool.from_function(fn)
    arguments = tool.fn_metadata.arg_model

    class StrictArguments(arguments):
        model_config = ConfigDict(extra="forbid", title=arguments.__name__)

    tool.fn_metadata.arg_model = StrictArguments
    tool.parameters = StrictArguments.model_json_schema(by_alias=True)
    return tool


mcp = MCPServer(
    name="dk-mortgage-calculator",
    title="dk-mortgage-calculator",
    description=(
        "Danish realkredit mortgage calculator: compare financing alternatives "
        "with 5-year horizon (periodeomkostning) analysis."
    ),
    tools=[_strict_tool(calculate_mortgage), _strict_tool(list_presets)],
)


# ─── Resource ─────────────────────────────────────────────────────────


@mcp.resource("boligregner://presets")
def presets_resource() -> str:
    """List available preset names as a plain-text resource."""
    return ", ".join(sorted(PRESETS))
