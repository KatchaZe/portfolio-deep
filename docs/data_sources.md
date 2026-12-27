# Data-source settings (2026-11-29)

Set these on Render under the service's Environment tab, then redeploy.

| Variable | Default | What it does |
|---|---|---|
| `FMP_API_KEY` | none | FMP key. FMP is the primary consensus source for companies it reports in USD; for the others the Bigdata.com import file comes first. |
| `FMP_PLAN` | empty | Any label for your plan, such as `starter`. Change it after an upgrade on the same key, and the 402 refusal cache starts clean. A new key does the same. |
| `FMP_REFUSAL_CACHE` | on | `0` turns off the 7-day memory of FMP 402 refusals. |
| `CONSENSUS_IMPORT` | on | `0` turns off the consensus import file (docs/consensus_import_schema.md). |
| `YAHOO_IMPERSONATE` | off | `1` sends Yahoo quoteSummary through curl_cffi with a Chrome TLS fingerprint. |
| `STOOQ_API_KEY` | none | Stooq key. Without it, Stooq is skipped and the quota badge says "Stooq ต้องใช้ API key". |

## Getting a Stooq API key

Since March 2026 Stooq answers its CSV download with an HTML page unless the request
carries an API key ([pandas-datareader #1012](https://github.com/pydata/pandas-datareader/issues/1012)).

1. Open https://stooq.com/q/d/?s=spy.us&get_apikey in a browser.
2. Solve the captcha.
3. The CSV download link at the bottom of the page ends in `&apikey=...`. Copy that value
   ([example, 2026-04-22](https://qiita.com/katafuchix/items/c74793e5041e1b5e3051)).
4. Set it as `STOOQ_API_KEY` on Render.

## Checking one ticker

`python -m tools.diagnose_sources MU` in a Render shell prints each source's status for MU.
