# AGENTS.md

Guide for AI agents working on this repository.

## Project overview

dk-mortgage-calculator is an open-source Danish realkredit (mortgage) calculator. It compares financing alternatives (F3/F5 flexlån, fixed-rate obligations, T-lån, afdragsfrihed) with 5-year horizon analysis under configurable rate-shock scenarios.

## Architecture

**Deep module design.** The engine (`engine.py`) is the single source of truth: `calculate(CalculatorInput) -> CalculatorResult`. Each alternative in the result has its loans, its horizon scenarios and its yearly table. Everything else is a thin adapter:

- `loan_types.py` — `LoanType`, and `LOAN_RULES`: the fields, the rate rule, the default date of the first rate change and the longest term of each type
- `models.py` — Pydantic schemas (LoanSpec, CalculatorInput, CalculatorResult, etc.)
- `engine.py` — All mortgage math: hovedstol derivation, annuity amortization, ÅOP via IRR, horizon analysis, rate shocks, afdragsfrihed, T-lån
- `kurs.py` — The kurs of a callable fixed-rate obligation after a renteændring. The only place with a price model
- `presets.py` — `PRESETS`, and `build_default_preset()`, which builds a validated `CalculatorInput` from `LoanTerms` (rates, kurs, bidragssats, udstedelsesomkostninger) per loan type
- `market_terms.py` — A request in which a loan asks for `market_terms`: fills in the terms it leaves out, and lists them in the result with their source
- `market_data.py` — `MarketData`: downloads a source when needed and keeps its reading in memory
- `market_sources.py` — The web sources (`SOURCES`): download and parser for each
- `price_lists.py` — Costs of a new loan per institute, copied from the price lists with their date
- `http_server.py` — FastAPI HTTP adapter: POST /api/calculate, GET /api/presets, page routes
- `http_cli.py` — uvicorn launcher for `http_server.app` (the `boligregner` console script)
- `page_facts.py` — Domain facts for the page scripts, taken from `loan_types.py` and `models.py`: loan types with their form fields, belåningsgrænser, tax limits, default rate shocks
- `templates/base.html` — Layout of both pages. It puts `FACTS`, `shared.css` and `shared.js` inline in the page (no build step)
- `templates/shared.js`, `templates/shared.css`, `templates/theme_toggle.html` — Code and styles that both pages use: formatting, theme, calculation in the URL, API calls, tax note, horizon table
- `templates/results.html` — Overview: the form, the comparison and the charts
- `templates/alternative.html` — Per-alternative subpage with ydelsestabel and CSV export
- `mcp_server.py` / `mcp_cli.py` — MCP tool adapter for AI agents
- `tests/test_pages.py` — Tests of the rendered pages and `page_facts.py`; `tests/shared.test.mjs` tests `shared.js`
- `tests/test_engine.py` — Engine tests
- `tests/reference_cases.py` — `REFERENCE_CASES`: inputs and results from boligregner.dk. Data only, for `test_engine.py` and the correctness report
- `tests/test_presets.py` — Tests of the preset builder
- `tests/test_market_data.py` — Tests of the market data, offline on excerpts of the pages (`tests/fixtures/`)
- `scripts/correctness_report.py` — Diagnostic report comparing engine output to boligregner.dk reference data (run via `make report`)

## Loan types and features

### Hovedstol derivation

All realkredit loans fall into two classes:

- **Kontantlån** (F1/F3/F5, T, CIBOR/DESTR, and FIXED with `coupon_rate` set): hovedstol = kursværdi at par =
  `round_up_1000(provenu + udst.omk)`. Amortization runs on this par hovedstol.
  `obligationshovedstol` (the nominal bond amount) is tracked separately for bond
  pricing and redemption. `kursvaerdi = hovedstol` (at par).
- **Obligationslån** (CITA, and FIXED without `coupon_rate`): hovedstol = obligationshovedstol =
  `round_up_1000(provenu / (kurs/100 - udstedelsesomkostninger_pct))`. The standard derivation.

For FIXED and CITA realkredit, `kurs` in these formulas and in the result is the market kurs of the input minus the kursfradrag of 0.10 (`kurs_after_fradrag()`). The yield for the redemption price follows from the market kurs.

Classification is handled by `is_kontantlaan(spec)` in `engine.py`.

### Loan types

`LOAN_RULES` in `loan_types.py` holds the rules of each type. To add a type, add it to `LoanType` and `LOAN_RULES`. Do not compare `loan_type` in `models.py` or `engine.py`: read `spec.rules`.

- `FIXED` — Fixed-rate obligation (fast rente). Rate shocks affect the redemption price, not amortization. `_FixedRateRedemption` in `engine.py` redeems it through its obligationsrestgæld × the kurs from `kurs.py`, plus omkostninger, and for a kontantlån plus tax on the kursgevinst, unless `home_sold_at_horizon` is set.
- `F3` / `F5` / `F1` — Rentetilpasningslån (flexlån) with 3/5/1-year rate adjustment. A rate shock changes the rate and the payment from the first refinancing (`rate_fixed_until`), redemption at par.
- `T` — T-lån: fixed ydelse (`fixed_monthly_ydelse`, kr. per month), variable duration. The schedule ends when the loan is paid off. Rate shocks change duration, not payment, unless the loan would run past `maturity_years`: then `_amortize()` raises the payment to the annuity that ends there. The `fixed_monthly_ydelse` in the result is the actual payment.
- `CITA` — CITA-referencerente: short-period variable rate loan. Rate = `reference_rate` + `margin` + bidragssats. Rate shocks apply to the reference rate, not the margin. They start at the next 1 January or 1 July without a `rate_fixed_until`. Its rule converts the reference rate from a 360-day to a 365-day year. The first ydelse uses the quoted rate, as on boligregner.dk.
- `CIBOR` — CIBOR-referencerente: same structure as CITA, without the day count, and rate shocks start at the next quarter. Being phased out in favor of DESTR.
- `DESTR` — Compounded overnight rate replacing CIBOR. Same rate model as CITA but uses daily compounding converted to monthly equivalent via `_daily_to_monthly()`.

### Afdragsfrihed

**Afdragsfrihed** (`interest_only_years`): Interest-only period at loan start. Principal=0 during IO, then annuity over remaining term. `terminsydelse` and `monthly_ydelse_*` are the first payment, without afdrag; `monthly_ydelse_with_afdrag_before_tax` on the loan is the annuity payment after the IO period. Available on all loan types — a cross-cutting feature, not a loan type. For a T-lån, `fixed_monthly_ydelse` starts after the IO period, and the term is the IO years plus the time the payment needs, at most `maturity_years` in total.

## Key constraints

### Monetary values
All monetary values in the engine are `Decimal`. Never use `float` for money. Every rente, bidrag, afdrag and restgæld after the first ydelse comes from one `_Schedule` per loan and rate change; do not amortize a loan anywhere else. Bidrag follows the restgæld, also in ÅOP.

### Names
Use Danish for Danish mortgage terms (`hovedstol`, `kurs`, `bidrag`, `ydelse`) and English for everything general (`monthly`, `before_tax`, `rate`, `maturity_years`). Use one name per concept, in input and result. Add each new Danish term to [Names in the code](docs/danish-mortgage-concepts.md#names-in-the-code).

### Strict input
`CalculatorInput`, `FinancingAlternative` and `LoanSpec` reject unknown fields and contradictory values. `LoanSpec` has the fields of all loan types; `LOAN_RULES` says which of them a type needs and allows. Do not ignore or overwrite a value that the caller sent: raise an error. The one exception is a T-lån payment that is too low for `maturity_years`: the engine raises it, and the result has the actual payment. The MCP tool uses the same models; do not define the input a second time.

### Market data
The engine and `PRESETS` never depend on market data. `market_terms.py` fills in a request before the engine sees it, only for a loan with `market_terms`, and never replaces a given value. Every filled value has its source, date and status. If no source has a value, raise an error that names the field; do not use a default. A parser raises an error instead of guessing. Take the coupon and the kurs from the same bond. Do not download at import, in tests or when a page opens.

### Payment period
`_amortize()` and the other primitives work per payment period (`payments_per_year`). The names of amounts per month say so: `fixed_monthly_ydelse` and `monthly_ydelse_*`. `terminsydelse` is the amount per payment of one loan. Convert only with `_per_month()` and `_fixed_payment()` in `engine.py`; adapters and templates show the amounts as they are.

### Backward compatibility
New fields on Pydantic models must default to preserve existing behavior. Existing tests must pass unchanged. Existing presets must produce identical results.

A default may change when the old result was wrong. The PR must then show the effect: the results before and after for each preset, and every existing test it edits.

### No external frontend dependencies
The server sends each page as self-contained HTML with inline CSS/JS; the templates share code with Jinja includes. No CDN fonts, no npm, no JS libraries. The only external resource is the system font stack.

### Shared page code
Put code that both pages use in `shared.js` or `shared.css`, once. Keep Jinja out of `shared.js`, so that Node.js can test it. Do not write a domain fact (a limit, the fields of a loan type) in JavaScript: add it to `page_facts.py` and read it from `FACTS`.

### Danish UI
All user-facing text is in Danish. Number formatting uses `da-DK` locale. API endpoint names are in English; page routes match boligregner.dk's Danish URL structure (`/resultater/beregning`, `/resultater/alternativ/{n}`).

### Calculation in the URL
`results.html` and `alternative.html` pass the `CalculatorInput` between them in the URL fragment (`#beregning=<JSON>`). Treat it as untrusted input. Keep it in the fragment, not in the path or query: the browser does not send the fragment to the server, so the loan figures stay out of server logs. The form has one realkreditlån and at most one banklån per alternative. `checkFormCanShow()` rejects a link that the API accepts but the form would change.

### XSS prevention
All dynamic content inserted into HTML must go through `escapeHtml()`. This includes labels, dates, and numeric values in attribute contexts.

### Do not
- Do not add external dependencies to the frontend (no CDN, no npm)
- Do not use `float` for monetary calculations in the engine
- Do not change the `calculate()` interface signature
- Do not modify http_server.py templates path logic (uses `Path(__file__).parent`)
- Do not use `text-transform: uppercase` on labels (sentence case only)
- Do not hardcode alternative count or color count — both are dynamic
- Do not derive obligationshovedstol for kontantlån (F1/F3/F5/T/CIBOR/DESTR, or FIXED with `coupon_rate`) — use `is_kontantlaan(spec)` to dispatch to the par-based derivation
- Do not treat bidrag as non-deductible for any realkredit loan type
- Do not use `TaxDeduction.FLAT` outside comparisons with boligregner.dk; every reference case asks for it explicitly

## Getting started

### Package management

This project uses `uv` (not pip) with the `hatchling` backend. `hatch-vcs` takes the version from the git tags when the package is installed. To refresh it: `uv sync --extra dev --reinstall-package dk-mortgage-calculator`. Run `make install` to set up the dev environment and pre-commit hooks.

### Running the server

```bash
uv sync --extra dev --reinstall
uv run boligregner --port 8000
```

Or: `make server`.

If `uv run boligregner` fails with ModuleNotFoundError, use:
```bash
PYTHONPATH=src uv run python -m boligregner.http_cli --port 8000
```

## Testing

```bash
uv run pytest tests/ -q
```

Or: `make test`.

Tests verify annuity math, IRR, hovedstol derivation, ÅOP ordering, horizon scenarios, rate shock effects, fixed-obligation price sensitivity, afdragsfrihed, T-lån, CITA/CIBOR/DESTR rate paths, and preset smoke tests.

The tests of the shared page script need Node.js, and nothing else. pytest does not run them:

```bash
make test-js
```

### Correctness report

```bash
uv run python scripts/correctness_report.py
```

Or: `make report`.

Prints a table comparing engine output to the boligregner.dk reference cases defined in `REFERENCE_CASES` (in `tests/reference_cases.py`). Shows absolute and relative deviation per metric. Complements the unit tests, which assert pass/fail within tolerances — the report shows the magnitude of each gap, useful when iterating on correctness.

## Documentation

The `docs/` directory contains the following markdown documents. All have YAML
frontmatter (`status`, `created_at`, `last_updated`) — update `last_updated` when
making material changes.

| File | Status | Purpose |
|------|--------|---------|
| `danish-mortgage-concepts.md` | reference | Domain knowledge about the Danish mortgage system. **Not an engine reference** — describes concepts the engine may not implement. |
| `engine-coverage.md` | active | Maps concepts from the guide to what the engine implements (✅) and does not (❌). |
| `market-data-sources.md` | active | How `market_terms` works, its sources, and the sources we do not use. |
| `correctness-gaps.md` | active | Remaining deviations from boligregner.dk reference cases. |

### When to update docs

- **Add or change a `LoanType` or loan feature**: change the rules in `loan_types.py`, then update `engine-coverage.md` and `AGENTS.md`. If the concept is in the guide, verify the guide still describes the domain accurately.
- **Change reference data or correctness tolerances**: update `correctness-gaps.md`. Reference cases themselves live in `tests/reference_cases.py` as `REFERENCE_CASES` dicts.
- **Add or change a market data source or a price list**: update `market-data-sources.md`.
- **Rename or restructure `docs/`**: update cross-references in `README.md`, `AGENTS.md`, and other docs that link by filename.

### What NOT to do with docs

- Do not edit `danish-mortgage-concepts.md` to match engine behavior — it is a domain knowledge source, not an engine reference.
- Do not create a new doc without YAML frontmatter.

## Conventions

### Commit conventions

Use [Conventional Commits](https://www.conventionalcommits.org/) for all commit messages and PR titles:

```
<type>(<optional scope>)<! for a breaking change>: <description>
```

Types: `feat` and `fix`. Use `fix` for docs, tests and refactoring too.

Examples:
- `feat: add DESTR daily-compounding rate path`
- `fix: clamp negative F5 rate to zero in preset builder`
- `fix!: calculate bidrag on the restgæld`

Rules:
- Lowercase type, imperative mood, no trailing period
- `pr-title.yml` checks the PR title. The squash merge uses it as the commit message, and the release reads it

### Releases

Each merge to `main` makes a release: `release.yml` runs the tests, then semantic-release (`.releaserc.json`) creates a git tag and a GitHub release with notes. Do not create a tag or write a version by hand: the tag is the version. The server reads it from the installed package, see [Package management](#package-management).

| PR title | Version |
|---|---|
| `fix: ...` | 0.1.0 → 0.1.1 |
| `feat: ...` | 0.1.0 → 0.2.0 |
| `fix!: ...`, `feat!: ...` | 0.1.0 → 0.2.0 |

The project stays on 0.x, so a breaking change raises the minor version. To go to 1.0.0, remove the `breaking` rule from `.releaserc.json` in a PR with a `!` in its title.

### Diagrams

Prefer `mermaid` code blocks for diagrams over ASCII art. Mermaid renders on GitHub
and in most Markdown viewers; ASCII art breaks alignment across fonts and is hard to maintain.
