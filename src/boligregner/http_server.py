"""FastAPI HTTP server for dk-mortgage-calculator.

Exposes the calculation engine over HTTP and serves a single-page
HTML results renderer (matching boligregner.dk's URL structure).
"""

from __future__ import annotations

from importlib.metadata import version
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from .market_data import MarketData, SourceUnavailable
from .market_terms import (
    CalculationRequest,
    CalculationResponse,
    calculate_request,
)
from .page_facts import page_facts
from .presets import PRESETS

app = FastAPI(
    title="dk-mortgage-calculator",
    description="Open-source Danish realkredit mortgage calculator",
    version=version("dk-mortgage-calculator"),
)

_TEMPLATE_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))
templates.env.globals["page_facts"] = page_facts()

market_data = MarketData()


@app.post("/api/calculate", response_model=CalculationResponse)
def api_calculate(request: CalculationRequest) -> CalculationResponse:
    """Calculate a CalculatorInput. A loan with `market_terms` gets today's terms."""
    try:
        return calculate_request(request, market_data)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except SourceUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


@app.get("/api/presets")
def api_presets() -> dict:
    """Return all presets as a dictionary of CalculatorInput JSON objects."""
    return {
        "presets": {
            name: preset.model_dump(mode="json") for name, preset in PRESETS.items()
        }
    }


@app.get("/api/presets/{name}")
def api_preset(name: str) -> dict:
    """Return a single named preset as CalculatorInput JSON."""
    if name not in PRESETS:
        raise HTTPException(status_code=404, detail=f"Unknown preset '{name}'")
    return PRESETS[name].model_dump(mode="json")


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    """Serve the HTML results page."""
    return templates.TemplateResponse(request, "results.html")


@app.get("/resultater/beregning", response_class=HTMLResponse)
def resultater_beregning(request: Request) -> HTMLResponse:
    """Serve the same HTML page (boligregner.dk URL structure)."""
    return templates.TemplateResponse(request, "results.html")


@app.get("/resultater/alternativ/{alt_index}", response_class=HTMLResponse)
def resultater_alternativ(request: Request, alt_index: int) -> HTMLResponse:
    """Serve the per-alternative subpage (boligregner.dk URL structure)."""
    return templates.TemplateResponse(
        request, "alternative.html", {"alt_index": alt_index}
    )
