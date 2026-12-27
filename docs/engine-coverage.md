---
status: active
created_at: 2026-10-11
last_updated: 2026-12-27
---

# Engine Coverage

Maps concepts from the [Danish Mortgage Concepts Guide](danish-mortgage-concepts.md) to
what the dk-mortgage-calculator engine actually implements. The guide describes the Danish
mortgage system; this document tracks the engine's scope.

## Loan types

| Guide concept | Engine `LoanType` | Status |
|---|---|---|
| Fixed-rate bonds (obligationslån) | `FIXED` | ✅ Implemented |
| Cash loans (kontantlån) | `FIXED` with `coupon_rate` | ✅ Implemented |
| F1 (1-year variable) | `F1` | ✅ Implemented |
| F3 (3-year variable) | `F3` | ✅ Implemented |
| F5 (5-year variable) | `F5` | ✅ Implemented |
| F10 (10-year variable) | — | ❌ Not implemented |
| T loan (fixed payment, variable maturity) | `T` | ✅ Implemented |
| CITA (FlexKort®) | `CITA` | ✅ Implemented |
| CIBOR (being phased out) | `CIBOR` | ✅ Implemented |
| DESTR (replacing CIBOR) | `DESTR` | ✅ Implemented |
| Guarantee loans (garantilån) | — | ❌ Not implemented |
| Priority loans (prioritetslån) | — | ❌ Not implemented |

## Core calculations

| Guide concept | Engine implementation | Status |
|---|---|---|
| Hovedstol derivation | `_hovedstol_for_provenu()` — kontantlån vs obligationslån dispatch | ✅ |
| Annuity amortization | `_amortize()` — level payment over term | ✅ |
| Quarterly payments (default) | `payments_per_year=4` on `LoanSpec` | ✅ |
| Monthly payments (bank loans) | `payments_per_year=12` on `LoanSpec` | ✅ |
| Ydelse per month for every loan | `_per_month()` — converts from the payment period | ✅ |
| ÅOP via IRR | `_aap()` — Newton-Raphson IRR on actual cash flows | ✅ |
| Periodeomkostning | `_horizon_scenarios()` — ydelse + indfrielse − provenu after tax | ✅ |
| 5-year horizon with rate shocks | `_horizon_scenarios()` — −2%, 0%, +2% scenarios | ✅ |
| Tax deduction (rentefradrag) | `_TaxRule` — interest + bidrag at `tax_rate`, in the first payment, the horizon and the amortization schedule | ✅ |
| Yearly limit for the 8% nedslag | `tax_deduction` on `CalculatorInput` (default `one_person`) | ✅ |
| Bidrag tax treatment | All bidrag is tax-deductible | ✅ |

## Loan features

| Guide concept | Engine field | Status |
|---|---|---|
| Interest-only (afdragsfrihed) | `LoanSpec.interest_only_years` | ✅ Implemented |
| Deep-discount bonds | `LoanSpec.coupon_rate` on FIXED | ✅ Implemented |
| T loan fixed payment | `LoanSpec.fixed_monthly_ydelse` (kr. per month) | ✅ Implemented |
| Reference-rate loans (CITA/CIBOR/DESTR) | `reference_rate` + `margin` | ✅ Implemented |
| DESTR daily compounding | `_daily_to_monthly()` in `loan_types.py` | ✅ Implemented |
| CITA day count | `_actual_360_to_365()` in `loan_types.py` | ✅ Implemented |
| Date of the first refinancing or fixing | `rate_fixed_until` on `LoanSpec`, with a default per loan type | ✅ Implemented |
| Kurs of a fixed-rate loan at the horizon | `CallableBond` in `kurs.py` — callable at kurs 100, one model for every renteændring | ✅ Implemented |
| Redemption of a fixed-rate kontantlån | `_FixedRateRedemption` — obligationsrestgæld × kurs | ✅ Implemented |
| Tax on the kursgevinst of a kontantlån | `_TaxRule.tax_on_gain()`; tax-free with `home_sold_at_horizon` on `CalculatorInput` | ✅ Implemented |
| Redemption costs of realkredit | 1,000 kr. per loan + 0.2% kurtage when the obligationer are bought | ✅ Implemented |
| LTV-based realkredit/bank split | `ejendomsvaerdi` + `ejendomstype` on `CalculatorInput` | ✅ Implemented |
| Kursfradrag of fixed-rate and CITA loans | `_kurs_after_fradrag()` — 0.10 points | ✅ Implemented |
| Issue costs (pct or nominal) | `udstedelsesomkostninger_pct` or `udstedelsesomkostninger_kr` | ✅ Implemented |
| Custom redemption price | `indfrielseskurs` on `LoanSpec`, not for FIXED | ✅ Implemented |

## Calculation assumptions

Some assumptions that boligregner.dk hardcodes are parameterized in this engine:

| Assumption | boligregner.dk | Engine |
|---|---|---|
| Horizon duration | Fixed 5 years | `horizon_years` on `CalculatorInput` (default 5) |
| Rate shock scenarios | −1%, 0%, +2% | `rate_shocks` on `CalculatorInput` (default −2%, 0%, +2%) |
| Tax rate | Fixed 33.6% of interest + bidrag; the reference data implies no yearly limit | `tax_rate` on `CalculatorInput` (default 0.336) up to the yearly limit, 8 points less above it |
| Redemption price model | Scanrate OAS model with the market curve | Callable obligation on a Ho-Lee lattice with a flat curve and a volatility of 0.7 percentage points per year (`kurs.py`) |

### Redemption of a loan

`indfrielse` and `indfrielseskurs` include omkostninger, as on boligregner.dk. `indfrielseskurs` is in percent of the restgæld, so it can be above 100: for a kontantlån the obligationsrestgæld is larger than the kontantrestgæld. The kurs of the obligation itself is at most 100. `indfrielsesomkostninger_after_tax` is the gebyr, the kurtage and the tax on the kursgevinst.

The gain on a kontantlån is the kontantrestgæld minus the price of the obligationer. It is capital income ([kursgevinstloven § 22, stk. 3, in the guidance of the tax authority](https://info.skat.dk/data.aspx?oid=2347459)), so the engine subtracts it from the interest + bidrag of the last year. A gain above them is taxed at `tax_rate`. The real rate for positive capital income can be higher.

The gain is tax-free when the borrower sells the home and redeems the loan from 6 months before to 6 months after the binding sale agreement (§ 22, stk. 3, 2. pkt.). Set `home_sold_at_horizon` for that. The default is false, because boligregner.dk always adds the tax. The law gives a buyer the same exemption, for the first redemption in that period.

Every realkreditlån pays the same costs as a fixed-rate loan on boligregner.dk: a gebyr of 1,000 kr., and 0.2% kurtage when the obligationer are bought. For loans other than fixed-rate this is an assumption, because no reference case shows their costs. The price lists support it: they have one gebyr for every loan type.

| Institute | Gebyr per loan | When obligationer are bought |
|---|---|---|
| [Realkredit Danmark, 23 September 2026](https://rd.dk/-/media/pdf/rd/sp/Privat/Prisblad-privat.pdf) | 750 kr. | 0.15% + 0.25 kurspoint |
| [Totalkredit, 1 July 2026](https://www.totalkredit.dk/siteassets/dokumenter/privat/prisblad/prisblad--privat.pdf) | 750 kr. | 0.15% + 0.10 kurspoint |
| boligregner.dk, fixed-rate loans | 1,000 kr. | 0.2% |

### Yearly limit for the tax deduction

`tax_rate` applies up to the yearly limit. The rest gets `tax_rate` minus 0.08, but never less than 0. `tax_deduction` sets the limit:

| `tax_deduction` | Limit per year |
|---|---|
| `one_person` (default) | 50,000 kr. |
| `couple` (married) | 100,000 kr. |
| `flat` | None. Only for comparison with boligregner.dk |

See [the tax rule](danish-mortgage-concepts.md#tax-value-of-interest-and-bidrag-rentefradrag) for rates and sources.

- The limit applies to the interest + bidrag of all loans in an alternative together.
- Each loan gets a share of the tax value in proportion to its interest + bidrag, so the loans add up to the alternative.
- A year is 12 months from the start date, not a calendar year.
- `monthly_ydelse_after_tax`, `monthly_ydelse_start_after_tax` and `monthly_ydelse_end_after_tax` are per month. They test 12 × the interest + bidrag in them against the limit.
- The engine knows no other capital income. If other loans use part of the limit, the result is too optimistic.
- With a limit, after-tax results are not proportional to the loan amount.

## Not implemented

| Guide concept | Notes |
|---|---|
| **F10** (10-year variable) | Not in `LoanType`. In `loan_types.py`, add `F10 = "f10"` to `LoanType` and `LoanType.F10: LoanRules(years_at_one_rate=10)` to `LOAN_RULES`. Then add its name to `_LOAN_TYPE_NAMES` in `page_facts.py`. |
| **Guarantee loans** (garantilån) | Variable rate with a rate cap. Would need a new `LoanType` and cap logic in the rate path. |
| **Priority loans** (prioritetslån) | Bank loans with mortgage-grade security. Would need a new `LoanType` and LTV integration. |
| **Kursskæring** (rate-cut fee) | Fee applied at each refinancing of variable-rate loans. No field or logic in the engine. The guide describes it as a domain concept. |
| **Konvertering** (conversion) | Replacing an existing fixed-rate loan with a new one at a different coupon. The engine computes new loans from scratch, not conversions from an existing loan. |
| **Omlægning** (refinancing) | Replacing an existing loan with new alternatives. Same gap as konvertering — no "existing loan" input. |
| **LTV-based bidragssats** | Real Danish bidrag varies by `(institute, loan_type, LTV_band, afdragsfrihed)`. The engine uses a single flat `bidragssats` field. See `docs/market-data-sources.md` for the planned lookup layer. |
| **Daily bond prices** | The engine uses a static `kurs` on `LoanSpec`. No live market data fetching. See `docs/market-data-plan.md`. |
| **Two-layer financing** (tolagsbelåning) | Historical (2013–2014). RO bonds are no longer used. The engine supports multi-component loans but does not model the SDO/RO split specifically. |
| **Friværdi** (equity) | The guide computes equity as property value − remaining debt. The engine reports `restgæld` (remaining debt) but does not take property value as input for equity calculation (only for LTV split). |
| **Market curve and volatility** | `kurs.py` uses a flat curve and a fixed volatility. boligregner.dk uses market data of the day. |
| **Redemption costs per institute** | Each institute has its own gebyr, kurtage and kurstillæg. The engine uses the costs of boligregner.dk for every realkreditlån. A bank loan has none. |
| **Kurs of a flexlån between refinancings** | The engine redeems F1/F3/F5 at `indfrielseskurs`, 100 by default. That is right at a refinancing. Between two refinancings the borrower pays the market kurs. |
| **Locking effects** (indlåsningseffekter) | When few bonds of a type are issued, investors may buy them all and charge a premium at redemption. The engine assumes fair pricing. |
| **Property value at horizon** | boligregner.dk projects property value at the horizon date (start price × assumed change). The engine does not project property value. |
| **Differencerente** | At par-100 redemption, a difference rate is paid. The engine does not add it. In the reference cases it is at most 891 kr. of 5.3 million (0.02%). |

## See also

- [Danish Mortgage Concepts Guide](danish-mortgage-concepts.md) — domain reference
- [Market Data Sources](market-data-sources.md) — research on open-access data sources
- [Market Data Implementation Plan](market-data-plan.md) — plan for live data integration (not yet implemented)
- [Correctness Gaps](correctness-gaps.md) — remaining deviations from boligregner.dk
