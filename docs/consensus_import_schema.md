# Consensus import file (`consensus-import/1`)

The app reads analyst consensus from FMP first. When FMP refuses a ticker (402) or has
no estimates for it, the app reads this file instead. A Claude scheduled task writes the
file from the Bigdata.com connector. The app never writes it.

## Where the file goes

- Name: `consensus_import.json`.
- Location: the same Google Drive folder as the store (`portfolio.json`, the folder the
  app's `GDRIVE_*` settings point to).
- Read access (round K7): the app reads this one file with the `drive.readonly` scope, because
  a file created by the Drive connector is invisible to its `drive.file` scope. An OAuth refresh
  token minted before K7 lacks that scope: mint a new one (`docs/drive_reauth.md`). Until then
  every row FMP does not cover carries "ไม่ได้ใช้ consensus import: สิทธิ์ Google Drive ไม่พอ ..."
  and the Drive badge shows "· consensus ✗".
- The app pulls it at most every 10 minutes during a refresh and keeps a local copy at
  `data/cache/consensus_import.json`.
- `CONSENSUS_IMPORT=0` turns the import off. When unset, the import is on once the file exists.

## Rules the app checks

A record that breaks a rule is refused for that ticker, and the flag gives the reason.

1. `schema` is exactly `consensus-import/1`.
2. `as_of` (the day the numbers were read) is no more than 30 days old and not in the future. The task runs weekly: past 9 days the numbers are still used and the card shows their age.
3. `unit` is one of `units`, `thousands`, `millions`, `billions`. It scales revenue and
   EBIT. EPS and price targets are per share and are never scaled.
4. `currency` is a 3-letter ISO code, and must be the filer's (USD for a US filer).
5. Fiscal years are 350 to 380 days apart, and the first unreported year ends 350 to 380
   days after the last 10-K year.
6. Each estimate has `mean`; `low <= mean <= high` when given; `n` is a whole number.
7. Revenue moves between -80% and +300% year on year; next-year revenue is 0.2x to 5x
   the filed revenue; next-year EPS gives a forward P/E between 2 and 250.
8. A ticker appears once. At least 2 unreported fiscal years are needed.

## What the app does with it

- FMP answered: the file is a cross-check. A fiscal year whose revenue, EBIT or EPS
  differs from FMP by more than 5% is flagged ("consensus ต่างกันเกิน 5%"). FMP's numbers stay.
- FMP answered in a currency other than USD (TSM, in TWD), and the record passes the rules:
  the file gives the revenue path and FMP is the cross-check. FMP restates its forecasts at a
  new exchange rate but not the reported year they grow from, so year 1 moved 5.5 points
  overnight on 2026-12-27. Without a usable file the FMP path stays, with a flag.
- FMP refused or empty, and the record passes the rules: the file gives the revenue path
  and the forward-EPS candidate, flagged "consensus จาก Bigdata (นำเข้า YYYY-MM-DD)".

## Age (2026-12-29)

- Up to 9 days: the whole file is used.
- 10 to 90 days: Yahoo's (else Alpha Vantage's) growth for years 1-2, the file's growth for
  years 3 on. The card says which years come from the file and how old it is.
- Without either feed the whole file serves up to 30 days.
- Past 90 days: years 1-2 alone, then the engine's tested fade.
- A company FMP reports in a non-USD currency (TSM): Yahoo's year 1, then FMP's own growth.

## Example

```json
{
  "schema": "consensus-import/1",
  "generated_at": "2026-11-29T03:00:00Z",
  "records": [
    {
      "ticker": "MU",
      "as_of": "2026-11-29",
      "source": "bigdata.com(fmp)",
      "currency": "USD",
      "unit": "billions",
      "years": [
        {"fy_end": "2027-09-02",
         "revenue": {"mean": 277.36, "low": 250.0, "high": 300.0, "n": 30},
         "ebit": {"mean": 235.54},
         "eps": {"mean": 175.22, "n": 28}},
        {"fy_end": "2028-08-31",
         "revenue": {"mean": 321.35, "n": 20},
         "eps": {"mean": 200.0}}
      ],
      "price_target": {"mean": 1590.0, "low": 900.0, "high": 2200.0, "n": 70}
    }
  ]
}
```

## Prompt for the scheduled task

Run weekly, and after earnings season:

> For each ticker in the portfolio-deep holdings and watchlist, read the annual analyst
> consensus (revenue, EBIT, EPS: mean, low, high, analyst count) for every fiscal year
> after the last reported one, and the price-target statistics, from the Bigdata.com
> connector. Write one `consensus-import/1` JSON file named `consensus_import.json` to the
> portfolio-deep Drive folder, replacing the old file. Set `as_of` to today, `unit` to the
> unit the numbers are in, and `fy_end` to each fiscal year's end date. Leave out a ticker
> with no consensus rather than guessing.

The parser is `sources/consensus_import.py`; its tests are `tests/test_consensus_import.py`
and `tests/test_consensus_resolver.py`.
