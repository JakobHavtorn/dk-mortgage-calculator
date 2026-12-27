---
status: active
created_at: 2026-10-05
last_updated: 2026-12-27
---

# Market Data

A realkreditlån with `market_terms` can leave out its rate, kurs, bidragssats and costs. The
server fills them in with today's values before it calculates, and the result lists each value
with its source. The engine and `PRESETS` do not use market data.

## How it works

```json
{"component": "realkredit", "loan_type": "f5", "maturity_years": 30, "market_terms": "nordea"}
```

`market_terms` names the institute: `nordea`, `nykredit` (also Totalkredit), `rd` or `jyske`.

```mermaid
flowchart LR
    request["Request with<br>market_terms"] --> terms["<b>market_terms.py</b><br>fill in what the loan<br>does not give"]
    web[Web pages and API] --> sources["<b>market_sources.py</b><br>one Source each:<br>download, parse"]
    sources --> data["<b>market_data.py</b><br>MarketData: keep readings"]
    data --> terms
    prices["<b>price_lists.py</b><br>costs per institute"] --> terms
    terms -- CalculatorInput --> engine["calculate()"]
    engine --> result["Result with<br>market_terms: value, source, date"]
```

- **Every term is from the institute that the loan names.** We never use the rate of another
  institute, because that would make a comparison wrong.
- **A given value wins.** `null` counts as not given. For a fixed-rate loan, a given `rate`
  selects the obligation with that coupon. A given `kurs` needs its `rate`.
- **No guesses.** If no source has a term, the answer is an error (422) that names the field. If
  a source fails and never worked before, the answer is a 503. Give the value to go on.
- **Downloads:** nothing downloads at import, when a page opens, or for a loan without
  `market_terms`. A source downloads at the first request that needs it. The process keeps the
  reading for 6 hours, or waits 15 minutes after a failure. A caller cannot force a download.
- **Parsers** raise an error when a page has an unknown layout or an impossible number.

| Status | Meaning |
|---|---|
| `live` | The source gave the value, at most 6 hours ago |
| `stale` | The source fails now. This is the last value it gave; `problem` says why |
| `price_list` | From a price list that we copied. `as_of` is the date of the list |

`as_of` is the date that the source gives. A rate can have a future date: the date it applies from.

To add a source, write its two functions, add a `Source` to `SOURCES`, and use it in
`market_terms.py`.

## Where each term comes from

Offers for a new loan, read on 27 December 2026:

| Loan | Term | Realkredit Danmark | Nordea | Totalkredit | Jyske |
|---|---|---|---|---|---|
| FIXED, 30 years | `rate`, `kurs` | 4%, 95.86 | 4%, 95.90 | – | – |
| F1 (and T) | `rate` | 3.38% | not offered | – | – |
| F3 | `rate` | 3.25% | 3.17% | – | – |
| F5 | `rate` | 3.30% | 3.29% | – | – |
| CITA | `reference_rate`, `margin` | 2.52% + 0.50% | – | – | not offered |
| All | `bidragssats` | yes | yes | yes | yes |
| All | `udstedelsesomkostninger_kr` | yes | yes | yes | – |

A "–" has no source: the caller gives the value, or gets an error that names it.

- **DESTR:** `reference_rate` is 2.255% from Danmarks Statistik, table DNRENTD, for every
  institute. `margin` has no source.
- **CIBOR:** no source. Realkredit Danmark shows the rate of its Cibor6 loan, but not the
  rentetillæg in it.

| Source | Page |
|---|---|
| Realkredit Danmark, tilbudskurser and FlexLån K | [Kurser og renter](https://rd.dk/kurser-og-renter), from the JSON that the page loads (`/api/Rates/GetOpenOffers`, `/api/Rates/GetVariableLoans`) |
| Realkredit Danmark, FlexKort | [Renteudvikling](https://rd.dk/laantyper/flexkort/renteudvikling) |
| Nordea | [Hvad koster det at låne 500.000 kr.](https://www.nordea.dk/privat/produkter/boliglaan/hvad-koster-det-at-laane-en-halv-million.html) |
| Mybanker | [Bidragssatser](https://www.mybanker.dk/sammenlign/bolig/bidragssatser) |

**Totalkredit** has [a price list](https://www.totalkredit.dk/boliglan/kurser-og-priser/) that a
browser can show. Its data address does not answer our client, so we do not read it. Another page
has [the auction results](https://www.totalkredit.dk/boliglan/mit-laan/rentetilpasning/rentetilpasning-resultater/)
(F1 3.44%, F3 3.44%, F5 3.53%), but those are for existing loans that are refinanced on 1 January
2027, not for a new loan. **Jyske** blocks automated requests (403).

The robots.txt files of Realkredit Danmark, Nordea and Mybanker allow these pages. The Statbank
API has no robots.txt; its data has the CC 4.0 BY licence.

### Fixed rate

- **Term:** the shortest obligation that covers the term. Realkredit Danmark has 10, 20 and 30
  years, Nordea 15, 20 and 30. With afdragsfrihed it is the 30-year obligation for that.
- **Coupon:** the highest one that is open, so the kurs nearest to 100. Realkredit Danmark makes
  no offer above kurs 100. Give `rate` to choose another coupon.
- **Kurs:** both kurser are what the institute pays out. Realkredit Danmark says so: its
  tilbudskurs is the Nasdaq reference kurs minus 0.25. Nordea does not say it, but its
  debitorrenter for 15, 20 and 30 years follow exactly from the kurs on the page, and not from
  one that is 0.10 lower. `LoanSpec.kurs` is the market kurs, so we add the 0.10 that the engine
  subtracts. The loan then pays out the kurs of the institute.

### F1, F3, F5 and T

The rate is the kontantlånsrente that the institute offers today, until the first refinancing. It
is after kursfradrag and before bidrag, as `LoanSpec.rate` needs, with separate values for loans
with and without afdrag. It is not the auction rate that existing loans get at a refinancing: on
27 December, F3 had 3.25% for a new loan and 3.49% from the auction at Realkredit Danmark.

A T-lån is a loan with yearly refinancing here, so it has the F1 rate and bidragssats.

### CITA

The page has the kuponrente (3.02%) and the rentetillæg in it (0.50%) for the bond that is open
for new loans. We use the newest fixing, also when it starts in a few days. `reference_rate` is
the kuponrente minus the rentetillæg.

This is not the quoted CITA rate. By [the terms of Realkredit Danmark](https://www.rd.dk/PDF/Privat/LAANTYPEROGFORRETNINGSBETINGELSER-PRIVATRD.pdf)
(section 15.5, from 2020), the kuponrente is CITA × 365/360 + rentetillæg. The engine multiplies
`reference_rate` by 360/365 after the first ydelse, because that fits boligregner.dk. So the first
ydelse has the kuponrente, and later payments a rate that is 0.03 points lower.

No source has the kurs of the bond, so the loan keeps the default kurs of 100.

### DESTR

`POST https://api.statbank.dk/v1/data` with `INSTRUMENT=DESNAA`, `LAND=DK`, `OPGOER=E`.
`TID=(-n+10)` gives the latest 10 days. `TID=(10)` gives only the 10th latest day. The latest
days can have `..` instead of a rate.

### Bidragssatser

The page has one table per institute, with a row for 0-40%, 40-60% and over 60% of the property
value, and columns with and without afdrag. It has no date.

- **Part of the home:** the bidragssats is the average of the bands that the loan covers, from
  `ejendomsvaerdi`. The first realkreditlån of an alternative has the lowest part. Without
  `ejendomsvaerdi`, realkredit covers 80%, the most for a private home. At 80%, our averages are
  the same as in the overview on the page.
- **Private homes only.** For another `ejendomstype`, give `bidragssats`.
- **Afdragsfrihed:** the engine has one bidragssats for the full term, so a loan with
  afdragsfrihed keeps the higher one after that period too.
- **Quarterly payments:** Realkredit Danmark adds 0.05 points, by its price list.
- **DESTR and CIBOR (assumption):** they get the bidragssats of the CITA loan.
- **KundeKroner** and other discounts are not included.

### Udstedelsesomkostninger

| Institute | Lånesagsgebyr | Afregningsprovision | Price list |
|---|---|---|---|
| Nordea | 3,500 kr. | 0.15%, at most 3,000 kr.; 0.10% above 3 million kr. | 11 September 2026 |
| Totalkredit | 4,000 kr. ("up to") | 0.15% | 1 July 2026 |
| Realkredit Danmark | 4,000 kr. | 0.15% | 23 September 2026 |

To this we add the tinglysningsafgift: 1.25% of the hovedstol + 1,825 kr.
([from 1 January 2026](https://skat.dk/erhverv/afgifter-paa-varer-og-ydelser-punktafgifter/nyhedsbrev-afgifter/tinglysningsafgift-ny-afgiftssats-pr-1-januar-2026)).
The amount is for a **new pantebrev**. A borrower who changes an existing loan can often reuse the
old pantebrev and pays much less. Fees of the bank and other advisers are not included.

The numbers are in `price_lists.py`. The price lists are PDF files, so we do not download them.
Check them when a year changes.

## Sources we do not use

| Source | Gives | State on 27 December 2026 |
|---|---|---|
| Realkredit Danmark, `GetVariableLoans` | F10, FlexLife and Cibor6 | Works, but `LoanType` has no F10 or FlexLife |
| Realkredit Danmark, [FlexLån K renteudvikling](https://rd.dk/laantyper/flexlaan-k/renteudvikling) | Auction rates since 1997 | Works. They are for existing loans at a refinancing |
| Nordea, Kort Rente | Kuponrente and kurs of its CITA loan | Works: 2.59%, 99.91. It does not show the rentetillæg |
| ECB, `MIR/M.DK.B.A2C.A.R.A.2250.DKK.N` | Average rate of new housing loans in Denmark | Works: 4.14% for October 2026, but the answer took 12 seconds |
| Danmarks Statistik, table DNRNURI | Average effective rate and bidragssats per fixation period | Works. An effective rate includes bidrag, so it is not a `rate` |
| Finans Danmark, obligationsrenter | Average bond yields, as XLSX | The page works; we did not open the file. A yield is not the coupon of a bond, so do not combine it with a kurs |
| Jyske Bank | CIBOR, CITA and prices | Blocks automated requests (403, also for robots.txt) |
| DFBF | CIBOR and CITA | Not checked again. Needs a registration |
| Nasdaq Copenhagen | Bond prices | Not checked again. Paid |
