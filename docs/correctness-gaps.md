---
status: active
created_at: 2026-10-07
last_updated: 2026-12-27
---

# Remaining Correctness Gaps vs boligregner.dk

This document is the single source of truth for measured numeric
deviations between the engine and boligregner.dk reference data.
GitHub issue #26 has been closed in favour of this document.

## Current state

35 reference cases. All ÅOP deviations are within the 0.5 pp absolute test
tolerance. Three cases have the indfrielse, see
[Kurs of fixed-rate loans](#kurs-of-fixed-rate-loans-62).

Run the report:

```bash
uv run --extra dev python scripts/correctness_report.py
```

---

## Gap 1: F1/F5 ÅOP and ydelse deviation

### Symptoms (post-PR: fractional maturity fix)

| Case | Metric | Engine | Reference | Deviation |
|------|--------|--------|-----------|----------|
| apr2023_f1_20 | Ydelse | 16,427 | 16,464 | −0.23% |
| apr2023_f1_25 | Ydelse | 14,412 | 14,432 | −0.14% |
| apr2023_f1_30 | Ydelse | 13,096 | 13,106 | −0.08% |
| apr2023_f1_20 | ÅOP | 4.2269% | 4.1800% | +1.12% |
| apr2023_f1_25 | ÅOP | 4.2183% | 4.1600% | +1.40% |
| apr2023_f1_30 | ÅOP | 4.2125% | 4.1500% | +1.51% |
| f1_oct | Ydelse | 12,659 | 12,665 | −0.05% |
| f1_oct_6m | Ydelse | 32,853 | 32,869 | −0.05% |
| f1_oct | ÅOP | 4.2385% | 4.3600% | −2.79% |
| f1_oct_6m | ÅOP | 4.2244% | 4.3500% | −2.89% |
| f1_oct_bidrag_0038 | ÅOP | 3.6467% | 3.7700% | −3.27% |
| f1_oct_bidrag_0060 | ÅOP | 3.8748% | 4.0000% | −3.13% |
| f5_jan | Ydelse | 13,337 | 13,395 | −0.43% |
| f5_jan | ÅOP | 4.6660% | 4.7200% | −1.15% |

The fractional maturity fix eliminates the ydelse overshoot for apr2023
and f5_jan cases (previously +0.76–1.35%, now within ±0.5%). The
remaining ÅOP deviations are within the 0.5 pp test tolerance but still
show a residual pattern:

1. **apr2023 F1** (price 99.03, bidragssats 0.0038): ÅOP overshoots
   (+1.12–1.51%). The compound rate annuity on hovedstol produces a
   slightly higher IRR than boligregner.dk when price ≈ 100.
2. **f1_oct** (price 98.26, bidragssats 0.0095): ÅOP undershoots
   (−2.79% to −2.89%). When price < 100, kontant < hovedstol, so the
   IRR of [kontant, −compound-annuity] undershoots.
3. **f5_jan** (price 91.30, bidragssats 0.0095): ÅOP undershoots
   (−1.15%). The deep discount (price 91.30) makes the undershoot
   worse, but the shorter term (30.5y vs 31y) partially compensates.

The bidragssats isolation cases (`f1_oct_bidrag_0038` vs
`f1_oct_bidrag_0060`) confirm the ÅOP gap widens at lower bidragssats
(−3.27% at 0.0038 vs −3.13% at 0.0060), suggesting the ÅOP IRR
calculation's handling of bidrag is a contributing factor beyond
maturity alone.

### Root cause

**Fractional maturity** (RESOLVED): `maturity_years` was
integer-only, so 30.5-year loans were truncated to 30 years (120
quarters instead of 122). Now `maturity_years` accepts `Decimal` and
the period count uses `_qceil(maturity_years * ppy)`.

**Bidrag on the restgæld**: ÅOP, the horizon and the yearly table use the
same payments, with bidrag on the restgæld before each payment. Until
December 2026 the horizon charged bidrag on the original hovedstol, and ÅOP
had its own cash flow. Mean deviation from the reference cases:

| Loan type | Horizon rente, before | now | ÅOP (pp), before | now |
|---|---|---|---|---|
| Fixed (12) | +0.33% | −0.02% | −0.012 | −0.010 |
| F3 (2) | +0.29% | −0.01% | −0.009 | −0.008 |
| F5 (1) | +1.02% | −0.03% | −0.054 | −0.049 |
| F1 (8) | −0.31% | −1.00% | −0.055 | −0.053 |
| T (1 rente, 6 ÅOP) | +1.99% | +0.97% | +0.063 | +0.049 |
| CITA (3) | +0.25% | −0.44% | +0.020 | −0.042 |

F1 and CITA rente get worse. The old bidrag was too high and hid part of the
difference in their rate model. The tables in this document that give a
deviation per case are older than this change; run the report for current
values.

### Status

Partially resolved. Fractional maturity support eliminates the ydelse
deviation. The residual ÅOP deviation (−3.3% to +1.5% relative, all
within 0.5 pp absolute tolerance) is the best achievable with the
current IRR model. Further improvement would require matching
boligregner.dk's exact ÅOP cashflow construction, which is not publicly
documented.

---

---

## Gap 3: CITA horizon rente (+2.3 to +2.8%) — RESOLVED

| Case | Engine | Reference | Deviation |
|------|--------|-----------|----------|
| cita_30_6m | 731,046 | 723,935 | +0.98% |
| cita_30 | 239,384 | 239,012 | +0.16% |
| cita_30_afr_12m | 1,467,216 | 1,472,975 | −0.39% |

Previous deviations were +2.82%, +2.30%, and +1.33% respectively.
Ydelse remains tight (ydelse +0.04%, unchanged).

### Root cause and fix

CITA is quoted for a 360-day year, but the loan accrues over 365 days.
The rule for CITA in `loan_types.py` multiplies the reference rate by 360/365, for the horizon,
the yearly table and ÅOP. The first ydelse keeps the quoted rate, because that
fits the reference (+0.04%).

PR #37 also converted from annual to quarterly compounding. That step
compensated for bidrag on the original hovedstol. With bidrag on the restgæld
it makes the fit worse, so it is gone: horizon rente now deviates by +0.35% on
average (−0.44% with the step) and ÅOP by at most 0.02 pp (0.04 pp).

---

## Kurs of fixed-rate loans (#62)

Three loans from 27 December 2026 have the indfrielseskurs, the indfrielse and
the periodeomkostning at −2%, 0% and +2%. The pages also show the omkostninger,
so we can separate them from the kurs.

### What the pages show

- **The kurs is at most 100.** At −2% the indfrielse without omkostninger is
  exactly the obligationsrestgæld for all three loans. The old cap of 100.5 was wrong.
- **A kontantlån is redeemed through its obligationsrestgæld.** The 4%
  kontantlån and the 4% obligationslån have the same kurs of the obligation:
  100, 97.05 and 84.07.
- **Omkostninger are 1,000 kr. + 0.2% of the kursværdi** when the obligationer are
  bought. This fits all values without tax to 1 kr. At kurs 100 the site adds
  1,000 kr. and 565 to 891 kr. more, probably differencerente. The engine omits that part.
- **A kontantlån pays tax on the kursgevinst.** At +2% its omkostninger are
  225,600 kr. higher. The law gives 33.6% of (kontantrestgæld − price of the
  obligationer) = 219,500 kr. We cannot explain the other 6,200 kr. (0.13% of the indfrielse).
- **The full renteændring applies.** The site says that short and long rates move
  by the same number of percentage points. The old factor of 95% had no source.

### The model

`kurs.py` prices the obligation as an annuity that the borrower can redeem at
kurs 100 at each payment. The yield follows from the kurs at issue. It stays the
same at 0%, and the renteændring moves it. A price without the option fits badly:
the option has a high value near kurs 100, and loses it when the rate rises.

| Kurs of the obligation, without omkostninger | 4%, 30 years: 0% | +2% | 3%, 20 years: 0% | +2% |
|---|---|---|---|---|
| boligregner.dk | 97.05 | 84.07 | 94.06 | 83.44 |
| Volatility 0 (only the cap) | −0.50 | −4.92 | −0.47 | −1.60 |
| Volatility 0.6 | −0.11 | −0.81 | −0.17 | −0.52 |
| **Volatility 0.7 (engine)** | −0.11 | −0.11 | −0.10 | −0.16 |
| Volatility 0.8 | −0.04 | +0.59 | −0.04 | +0.19 |

The volatility, in percentage points per year, is the only fitted number. The
best fit to the four values is 0.72. We use 0.7, because the data do not support
more digits. Each loan alone gives almost the same value (0.72 and 0.75 at +2%), so one
loan predicts the other. The three loans are from one day, and the two 4% loans
have the same obligation. Thus only four values test the model.

### Deviations

| Case | Renteændring | Indfrielseskurs | Indfrielse | Periodeomkostning |
|---|---|---|---|---|
| dec2026_fast4_30 | −2% | −0.02 | −0.10% | −0.59% |
| | 0% | −0.10 | −0.19% | −1.11% |
| | +2% | −0.11 | −0.21% | −3.04% |
| dec2026_fast3_20 | −2% | −0.01 | −0.10% | −0.59% |
| | 0% | −0.10 | −0.19% | −1.16% |
| | +2% | −0.16 | −0.27% | −2.93% |
| dec2026_kontant4_30 | −2% | −0.13 | −0.11% | −0.53% |
| | 0% | −0.22 | −0.20% | −1.05% |
| | +2% | −0.25 | −0.27% | −2.25% |

Before this model, the largest deviations were 11.8 points of kurs and 105% of the
periodeomkostning (the kontantlån at +2%). For the obligationslån they were 4.2
points and 42%.

About half of the rest comes from the kursfradrag, see [category 4](#4-fixed-rate-obligationshovedstol-kursfradrag).

### Data that would test the model

- The same loans on a day with another rate level or volatility.
- A loan with kurs above 100, one with a deep discount (1% or 2%), and one with
  afdragsfrihed. The model covers them, but no reference value tests them.
- Other renteændringer, such as −1% and +1%.
- A second kontantlån, to find the rule for the tax.

---

## Priority

All three originally identified gaps have been addressed (PRs #35,
#36, #37). No actionable gaps remain — all deviations are within the
0.5 pp absolute test tolerance. The remaining deviations fall into four
systematic categories, each with a consistent signature across cases.

### 1. IRR/ÅOP cashflow construction (F1/F5 + T-lån)

| Cases | Metric | Range | Direction |
|---|---|---|---|
| f1_oct family (5 cases) | ÅOP | −2.79% to −3.27% | under |
| apr2023_f1 (3 cases) | ÅOP | +1.12% to +1.51% | over |
| f5_jan | ÅOP | −1.15% | under |
| apr2023_tlaan (6 cases) | ÅOP | +0.92% to +1.86% | over |

The engine's IRR cashflow model builds payment streams differently than
boligregner.dk. The sign depends on the coupon-to-market-rate gap:
October F1 (3.08%, kurs 98.26) underestimates; April 2023 F1 (3.73%,
kurs 99.03) overestimates. T-lån overestimates after the Gap 2 fix
(PR #36) added bidrag to IRR cashflows — the residual suggests timing
or amount still differs. Not actionable without boligregner.dk's
undocumented IRR cashflow model.

### 2. The date of a rate change (RESOLVED, December 2026)

boligregner.dk changes the rate at the refinancing date: "F5 januar" keeps its
rate until 1 January 2031. The engine changed the rate at the start. It now
uses `rate_fixed_until`. Largest deviation of horizon rente at −2% and +2%:

| Loan type | Before | Now |
|---|---|---|
| F1 (8) | 24.2% | 3.4% |
| F3 (2) | 41.4% | 1.1% |
| F5 (1) | 42.1% | 0.5% |
| T (1) | 4.9% | 1.1% |
| CITA (2) | 7.5% | 2.4% |

For the April 2023 cases the date, 1 July 2023, is inferred from the values.
CIBOR and DESTR have no reference cases.

F1 from October 2026 still has 1.6% to 2.5% too little rente at 0%, while F1
from April 2023 has up to 1.4% too much. The site probably uses another rate
after the first refinancing. The reference pages do not show it.

### 3. Afdragsfrihed amplification

| Case | Metric | Dev | vs non-IO |
|---|---|---|---|
| f1_oct_afr_12m | Horizon rente | −2.21% | f1_oct: −1.00% |
| cita_30_afr_12m | Horizon rente | −0.39% | cita_30: +0.16% |

Afdragsfrihed amplifies the horizon rente deviation and can flip the
sign (CITA). The interest-only period changes the amortization schedule
shape, so any rate-path timing difference has a larger effect on the
5-year rente/afdrag split. This is a feature of category 2, not a
separate root cause, but it identifies afdragsfrihed cases as
higher-sensitivity to rate-path fixes.

### 4. Fixed-rate obligationshovedstol: kursfradrag

| Cases | Metric | Dev |
|---|---|---|
| fixed_4pct, fixed_1pct_6m | Hovedstol | −2,000 (−0.07%) |
| fixed_5pct_*_afr (3 cases) | Hovedstol | −3,000 to −12,000 (−0.08% to −0.10%) |
| fixed_5pct_premium | Hovedstol | −2,000 (−0.08%) |

| dec2026_fast4_30, dec2026_fast3_20 | Hovedstol | −5,000 and −6,000 (−0.09% and −0.10%) |

Every FIXED obligationslån case has a hovedstol that is too low. This is not
rounding: boligregner.dk pays out the kurs minus 0.10. The pages of December 2026
show it. Kursværdi / obligationshovedstol is 95.94 at a kurs of 96.04, and 91.73
at 91.83; the comparison page shows the same values as "Gns.kurs". The engine has
no kursfradrag, so its hovedstol, restgæld and indfrielse are about 0.1% too low.

### Sub-0.5% residuals

Scattered deviations below 0.5% across all loan types are
monthly-equivalent rounding and Decimal precision limits. Not
actionable.

---

## Resolved gaps

### Kontantlån hovedstol (RESOLVED in #24)

Flexlån (F1/F3/F5), T-lån, and reference-rate loans (CITA/CIBOR/DESTR)
are kontantlån — hovedstol equals kursværdi at par, not the inflated
obligationshovedstol. Fixed by `_is_kontantlaan()` +
`_hovedstol_for_provenu()` dispatch. Hovedstol now matches exactly
(0.00%) for all kontantlån types.

### Deep-discount bonds (RESOLVED in #24)

When `coupon_rate` is set on a FIXED loan, the engine treats it as a
kontantlån. `fixed_1pct_6m` (price 64.03) matches with ydelse −0.02%,
ÅOP −0.17%, restgæld −0.01%.

### Bidrag tax treatment (RESOLVED in #24)

All bidrag is tax-deductible: `rente_and_bidrag_total_after_tax` is `(interest + bidrag) *
(1 - tax_rate)` for all loan types, with `tax_deduction="flat"`. Since #40, `monthly_ydelse_after_tax`,
`monthly_ydelse_start_after_tax` and `monthly_ydelse_end_after_tax` deduct bidrag too. No reference case
holds an after-tax ydelse, so that part has no measured deviation.

### Yearly limit for the tax deduction (deliberate difference, #40)

boligregner.dk appears to use a flat 33.6% without the yearly limit in the
tax law. This is inferred from the reference data, not from the site's own
documentation: horizon rente (0% shock) fits the flat rate and not the
limits (25.6% above them).

| Case | `flat` | `couple` | `one_person` |
|------|--------|----------|--------------|
| fixed_5pct_30yr_afr | +0.01% | +10.40% | +11.23% |
| fixed_5pct_15yr_afr | +0.02% | +6.40% | +9.24% |
| fixed_1pct_6m | +0.66% | +9.10% | +10.94% |
| cita_30_6m | +0.98% | +7.62% | +10.39% |

The engine follows the tax law by default (`tax_deduction="one_person"`).
The reference cases and the correctness report set `tax_deduction="flat"`,
so the deviations in this document compare like with like.

### Split mode (RESOLVED in #25)

Hardcoded split mode: annuity at nominal rate, bidrag charged
separately, bidrag tax-deductible.

### T-lån ÅOP bidrag (RESOLVED in #36)

T-lån ÅOP previously excluded bidrag from the IRR cashflow stream,
undershooting by −9 to −10%. The fix amortizes the loan using the
nominal amortization rate (excluding bidragssats) to obtain a
declining balance, then charges bidrag on the post-payment outstanding
balance each period. This matches boligregner.dk's method of computing
bidrag on a declining balance rather than a flat charge on the
original hovedstol.

| Case | Before | After | Reference |
|------|--------|-------|----------|
| apr2023_tlaan_21 | 4.0329% (−9.17%) | 4.5226% (+1.86%) | 4.4400% |
| apr2023_tlaan_22 | 3.9906% (−9.71%) | 4.4828% (+1.42%) | 4.4200% |
| apr2023_tlaan_23 | 3.9747% (−9.87%) | 4.4679% (+1.31%) | 4.4100% |
| apr2023_tlaan_24 | 3.9458% (−10.32%) | 4.4403% (+0.92%) | 4.4000% |
| apr2023_tlaan_25 | 3.9839% (−9.46%) | 4.4754% (+1.71%) | 4.4000% |
| apr2023_tlaan_30 | 3.9260% (−9.95%) | 4.4215% (+1.41%) | 4.3600% |

All T-lån ÅOP deviations reduced from −9/−10% to within +2% of
reference. Ydelse remains exact (0.00%). All 295 tests pass.
