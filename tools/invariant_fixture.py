"""
Build tests/fixtures/invariants/facts.json, the real filing data the system invariants
run on when there is no user store (a fresh clone, CI).

    python -B -m tools.invariant_fixture path/to/portfolio.json

Takes only `facts` (public company numbers) for TICKERS; shares, cost, cash, trades,
flags and provenance are never copied. TICKERS cover the engine's branches: standard,
cyclical, young, insurer, R&D-heavy and not, wide / narrow / no moat, IFRS and TWD
filers, a zero-consensus name, and a rating the ROIC gate holds back.
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "fixtures", "invariants", "facts.json")
TICKERS = ("ABBV", "ASML", "AXON", "CELH", "ELV", "GOOGL", "HIMS", "MSFT", "NVDA", "NVO",
           "ORCL", "RKLB", "TMDX", "TSLA", "TSM", "UNH")
DROP = ("flags", "provenance")


def main(path):
    with open(path, encoding="utf-8") as fh:
        store = json.load(fh)
    facts = {t: {k: v for k, v in store["facts"][t].items() if k not in DROP and v not in (None, [], {})}
             for t in TICKERS}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"as_of": max((store.get("refreshed_at") or {}).get(t, "") for t in TICKERS)[:10], "facts": facts},
                  fh, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        fh.write("\n")
    print("wrote %s (%d tickers, %d KB)" % (os.path.relpath(OUT, ROOT), len(facts), os.path.getsize(OUT) // 1024))


if __name__ == "__main__":
    main(sys.argv[1])
