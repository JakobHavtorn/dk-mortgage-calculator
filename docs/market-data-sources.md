---
status: active
created_at: 2026-10-05
last_updated: 2026-12-27
---

# Market Data

`MarketData.preset()` in `market_data.py` builds the default preset with today's market terms.
Four public sources give 7 of its 13 terms. The other 6 keep their value from `DEFAULT_TERMS`
in `presets.py`. The fixed preset (`PRESETS["default"]`) and the engine do not use market data.

## How it works

```mermaid
flowchart LR
    web[Web pages and API] --> sources["<b>market_sources.py</b><br>one Source each:<br>download, parse"]
    sources --> data["<b>market_data.py</b><br>MarketData: keep readings,<br>choose market or default"]
    presets["<b>presets.py</b><br>DEFAULT_TERMS,<br>build_default_preset()"] --> data
    data --> http["GET /api/market-preset"]
    data --> mcp["MCP get_market_preset"]
```

The result has the `calculation` (a `CalculatorInput`) and `terms`: one row for each term, with
its value, source, date and status.

| Status | Meaning |
|---|---|
| `live` | The source gave the value, at most 6 hours ago |
| `stale` | The source fails now. This is the last value it gave |
| `default` | The value of `DEFAULT_TERMS`, not from the market. `problem` says why |

- **Dates:** `as_of` is the date that the source gives. `retrieved_at` is when we read it. An F1
  rate can have a future `as_of`: the refinancing date it applies from.
- **Downloads:** nothing downloads at import or when a page opens. The first request for the
  market preset downloads all sources at the same time. The process keeps the readings in memory
  for 6 hours. After a failure it waits 15 minutes. There is no way to force a download, so a
  caller cannot make the server flood a source.
- **Errors:** a parser raises an error when a page has an unknown layout or an impossible number.
  It does not guess. The error affects only the terms of that source.
- **One bond:** the coupon and the kurs of the fixed-rate loan come from the same row of the same
  page. If one of them is missing, both are the default.

To add a source, write its two functions and add one `Source` to `SOURCES`.

## Sources in use

All four worked on 27 December 2026.

| Term | Source | Value | `as_of` | New number |
|---|---|---|---|---|
| DESTR `reference_rate` | Danmarks Statistik, table DNRENTD | 2.255% | 21 Dec 2026 | Each banking day, some days late |
| F1 `rate` | [Realkredit Danmark, FlexLån K](https://rd.dk/laantyper/flexlaan-k/renteudvikling) | 3.46% | 1 Jan 2027 | January and April |
| FIXED `rate` and `kurs` | [Nordea, "Hvad koster det at låne 500.000 kr."](https://www.nordea.dk/privat/produkter/boliglaan/hvad-koster-det-at-laane-en-halv-million.html) | 4%, kurs 95.90 on the page | 21 Dec 2026 | About each week |
| `bidragssats` of all three | [Mybanker, bidragssatser](https://www.mybanker.dk/sammenlign/bolig/bidragssatser) | 0.5375–1.05% | none | When an institute changes it |

The robots.txt files of Realkredit Danmark, Nordea and Mybanker allow these pages. The
Statbank API has no robots.txt; its data has the CC 4.0 BY licence.

### DESTR

`POST https://api.statbank.dk/v1/data` with `INSTRUMENT=DESNAA`, `LAND=DK`, `OPGOER=E`.
`TID=(-n+10)` gives the latest 10 days. `TID=(10)` gives only the 10th latest day. The latest
days can have `..` instead of a rate.

### F1

The page has kontantlånsrenter for F1 to F10, with and without afdrag. These are nominal rates
after kursfradrag and before bidrag, as `LoanSpec.rate` needs. We use F1 with afdrag in DKK.
The number is from the last auction. A new loan can get another rate until the next refinancing.

### Fixed rate

We use the 30-year loan with afdrag. Nordea chooses the coupon it shows, so the coupon can
change: in early October 2026 the page had a 5% bond at kurs 99.70.

**Kursfradrag (inference):** the page does not say if its kurs is before or after the
kursfradrag. We take it as after. On 21 December the debitorrenter for 15, 20 and 30 years
(4.38%, 4.31% and 4.42%) follow exactly from the kurs on the page, and not from a kurs that is
0.10 lower. `LoanSpec.kurs` is the market kurs, so we add the 0.10 that the engine subtracts:
kurs 95.90 on the page gives 96.00 in the preset, and the loan pays out 95.90.

### Bidragssatser

The bidragssats depends on the institute, the loan type and the loan-to-value (LTV). The page has
one table per institute with a row for 0-40%, 40-60% and over 60% of the property value.

- **LTV:** the bidragssats of the loan is the average of the bands it covers. The default is 80%,
  the limit for a private home. At 80%, our averages are the same as in the overview on the page.
- **Institute:** the default is Nordea, so the bond and its bidragssats are from the same
  institute. The query can choose Jyske, Nykredit (also Totalkredit) or Realkredit Danmark.
- **DESTR (assumption):** no source has a bidragssats for a DESTR loan. We use the loans on a
  short reference rate: F-kort, FlexKort, Kort Rente and Jyske Frihed. Mybanker puts these four
  in one column of its overview.

## Terms without a source

| Term | Default | Reason |
|---|---|---|
| `margin` of DESTR | 0.25% | Each institute sets it; not published as data |
| `udstedelsesomkostninger_pct` | 1.71–1.77% | Each institute sets it; not published as data |
| `kurs` of DESTR and F1 | 100 | These loans are calculated at par |

## Sources we do not use

The default preset has no F3, F5, T, CITA, CIBOR or bank loan. These sources would give their
terms, or numbers to compare with.

| Source | Gives | State on 27 December 2026 |
|---|---|---|
| Realkredit Danmark, same page as F1 | F2–F5 and F10 | Works: F3 3.49%, F5 3.57% |
| Nordea, same page as the fixed rate | F3 and F5 kontantrente, Kort Rente | Works: F3 3.17%, F5 3.29%. The kurs of these loans is not `LoanSpec.kurs` |
| ECB, `MIR/M.DK.B.A2C.A.R.A.2250.DKK.N` | Average rate of new housing loans in Denmark | Works: 4.14% for October 2026, but the answer took 12 seconds |
| Danmarks Statistik, table DNRNURI | Average effective rate and bidragssats per fixation period | Works. An effective rate includes bidrag, so it is not a `rate` |
| Finans Danmark, obligationsrenter | Average bond yields, as XLSX | The page works; we did not open the file. A yield is not the coupon of a bond, so do not combine it with a kurs |
| Jyske Bank, referencerenter | CIBOR and CITA | Blocks automatic requests (403, also for robots.txt) |
| DFBF | CIBOR and CITA | Not checked again. Needs a registration |
| Nasdaq Copenhagen | Bond prices | Not checked again. Paid |
