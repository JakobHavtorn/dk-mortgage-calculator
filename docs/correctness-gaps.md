---
status: active
created_at: 2026-10-07
last_updated: 2026-12-27
---

# Remaining Correctness Gaps vs boligregner.dk

This document explains the deviations between the engine and boligregner.dk:
which gaps are open, what causes them, and which decisions we made.

The report has the current value for each case. Do not copy its tables to this document:

```bash
make report
```

## Current state

35 reference cases, December 2026. Largest deviation per loan type, with its sign:

| Loan type (cases) | ÅOP (pp) | Horizon rente, 0% | Horizon rente, ±2% |
|---|---|---|---|
| Fixed (15) | −0.01 | +0.15% | +0.1% |
| F3 (2) | −0.02 | −0.08% | −1.1% |
| F5 (1) | −0.05 | −0.03% | −0.5% |
| F1 (8) | −0.12 | −2.52% | −3.4% |
| T (6) | +0.06 | +0.97% | +1.1% |
| CITA (3) | −0.02 | +0.37% | +2.4% |

Hovedstol is exact for every loan except:

- **7 of the 13 obligationslån:** 1,000 kr. too high. The site shows the kurs with
  two decimals, and that rounding is large enough to explain each difference.
- **CITA:** 1,000 to 4,000 kr. too high, see [gap 1](#gap-1-hovedstol-of-cita).

For the indfrielse, see [Kurs of fixed-rate loans](#kurs-of-fixed-rate-loans-62).

## Open gaps

| Gap | Next step |
|---|---|
| [1. Hovedstol of CITA](#gap-1-hovedstol-of-cita) | Can be fixed now |
| [2. F1 rate after the first refinancing](#gap-2-f1-rate-after-the-first-refinancing) | Needs the rate that the site uses |
| [3. ÅOP of F1, F5 and T-lån](#gap-3-åop-of-f1-f5-and-t-lån) | Needs the cash flow that the site uses |
| [4. Costs and tax at the indfrielse](#gap-4-costs-and-tax-at-the-indfrielse) | Needs more reference values |
| [5. Loans without reference cases](#gap-5-loans-without-reference-cases) | Needs reference cases (#16) |

### Gap 1: Hovedstol of CITA

The engine treats CITA as a kontantlån, so its hovedstol is provenu + omkostninger.
The site seems to treat it as an obligationslån: it divides that amount by the kurs
after the kursfradrag, here 100.13 − 0.10 = 100.03.

| Case | Engine | Divided by 100.03% | boligregner.dk |
|---|---|---|---|
| cita_30 | 2,544,000 | 2,543,022 | 2,543,000 |
| cita_30_6m | 6,604,000 | 6,601,059 | 6,601,000 |
| cita_30_afr_12m | 12,184,000 | 12,180,108 | 12,180,000 |

All three cases have the same kurs. CIBOR and DESTR have no reference cases, so we
do not know if the same is true for them.

### Gap 2: F1 rate after the first refinancing

At 0%, F1 from October 2026 has too little horizon rente (5 cases), and F1 from
April 2023 has too much (3 cases). The site probably uses another rate after the
first refinancing. The reference pages do not show it.

Afdragsfrihed does not make this gap larger: `f1_oct_afr_12m` deviates as much as
`f1_oct`. The same is true for CITA.

### Gap 3: ÅOP of F1, F5 and T-lån

ÅOP is too low for F1 from October 2026 and for F5, and too high for F1 from
April 2023 and for T-lån. The site does not document its cash flow.

- **Bidrag is not the cause for F1.** The October cases deviate by 0.11 to 0.12 pp
  at a bidragssats of 0.38%, 0.60% and 0.95%.
- **F1 has the same signs as in gap 2.** One cause for both is possible, but not tested.

### Gap 4: Costs and tax at the indfrielse

- **Fixed-rate loans:** at kurs 100 the site adds 565 to 891 kr. that the engine
  omits. For a kontantlån at +2%, 6,200 kr. of the omkostninger are not explained.
  See [What the pages show](#what-the-pages-show).
- **Other loans:** the engine has no indfrielsesomkostninger, because no reference
  case shows them. A fixed-rate loan therefore looks at least 1,000 kr. more
  expensive in a comparison.

### Gap 5: Loans without reference cases

- CIBOR and DESTR have no reference cases.
- Nothing tests the redemption of a fixed-rate loan with a kurs above 100, a deep
  discount or afdragsfrihed.
- No reference case holds an after-tax ydelse for F1, F3, F5, T or CITA.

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

| Renteændring | Indfrielseskurs (points) | Indfrielse | Periodeomkostning |
|---|---|---|---|
| −2% | −0.01 to −0.02 | −0.01% to +0.02% | −0.06% to +0.02% |
| 0% | −0.10 to −0.12 | −0.07% to −0.10% | −0.4% to −0.5% |
| +2% | −0.11 to −0.19 | −0.10% to −0.20% | −1.4% to −1.7% |

Before this model, the largest deviations were 11.8 points of kurs and 105% of the
periodeomkostning (the kontantlån at +2%).

The [kursfradrag](#kursfradrag-of-fixed-rate-loans) removed more than half of the
deviation of the indfrielse at −2% and 0%. For the kontantlån at +2% it made the
omkostninger worse (−1.1% → −1.8%): the old obligationsrestgæld was too low, and
that hid part of the tax that we cannot explain.

### Data that would test the model

- The same loans on a day with another rate level or volatility.
- A loan with kurs above 100, one with a deep discount (1% or 2%), and one with
  afdragsfrihed. The model covers them, but no reference value tests them.
- Other renteændringer, such as −1% and +1%.
- A second kontantlån, to find the rule for the tax.

---

## Deliberate difference: yearly limit for the tax deduction (#40)

boligregner.dk appears to use a flat 33.6% without the yearly limit in the
tax law. This is inferred from the reference data, not from the site's own
documentation: horizon rente at 0% fits the flat rate and not the
limits (25.6% above them). The loans of 6 to 12 million kr. show it best:

| Case | `flat` | `couple` | `one_person` |
|------|--------|----------|--------------|
| fixed_5pct_30yr_afr | +0.11% | +10.51% | +11.34% |
| fixed_1pct_6m | +0.08% | +8.45% | +10.29% |
| cita_30_6m | +0.35% | +6.91% | +9.68% |

The engine follows the tax law by default (`tax_deduction="one_person"`).
The reference cases and the correctness report set `tax_deduction="flat"`,
so the deviations in this document compare like with like.

---

## Resolved gaps

### Kursfradrag of fixed-rate loans

boligregner.dk pays out the kurs minus 0.10. The pages of December 2026 show it:
kursværdi / obligationshovedstol is 95.94 at a kurs of 96.04, and 91.73 at 91.83.
The comparison page shows the same values as "Gns.kurs".

The engine now does the same for every FIXED realkreditlån. A kontantlån keeps its
hovedstol, but has more obligationer to redeem. The yield at issue still follows
from the market kurs. Before, the hovedstol of an obligationslån was 2,000 to
12,000 kr. too low.

The low hovedstol had hidden a small part of the rente: at ±2% the mean deviation
of fixed-rate loans is now 0.09%, and was 0.05%.

### Kontantlån hovedstol and deep-discount bonds (#24)

Flexlån (F1/F3/F5), T-lån, reference-rate loans (CITA/CIBOR/DESTR) and FIXED
loans with `coupon_rate` are kontantlån: hovedstol equals kursværdi at par, not
the inflated obligationshovedstol.

### Bidrag tax treatment (#24, #40)

All bidrag is tax-deductible, in the horizon and in every after-tax ydelse.

### Split mode (#25)

The annuity uses the nominal rate, and bidrag is charged separately.

### Fractional maturity (#35)

`maturity_years` accepts a `Decimal`. Before, a loan of 30.5 years was cut to 30
years, and its ydelse was up to 1.35% too high.

### Bidrag on the restgæld (#36, #58, #59)

ÅOP, the horizon and the yearly table use the same payments, with bidrag on the
restgæld before each payment. Before, the horizon charged bidrag on the original
hovedstol. That was too high, and it hid part of the F1 deviation in gap 2.

### CITA day count (#37, #60)

CITA is quoted for a 360-day year, but the loan accrues over 365 days.
The engine multiplies the reference rate by 360/365, for the horizon,
the yearly table and ÅOP. The first ydelse keeps the quoted rate, because that
fits the reference (+0.04%).

PR #37 also converted from annual to quarterly compounding. That step
compensated for bidrag on the original hovedstol. With bidrag on the restgæld
it makes the fit worse, so it is gone.

### The date of a rate change (#60)

boligregner.dk changes the rate at the refinancing date: "F5 januar" keeps its
rate until 1 January 2031. The engine changed the rate at the start, and its
horizon rente at ±2% was up to 42% wrong. It now uses `rate_fixed_until`.

For the April 2023 cases the date, 1 July 2023, is inferred from the values.
