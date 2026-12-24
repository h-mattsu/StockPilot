"""Reproduce the watchlist buy candidates (minute_swing.orders, the page's rules) for an earlier span.

The daily valuations and issue lists missing from data/plan-test are fetched from J-Quants and saved there
(the same cache the 2024-12..2026-11 reproduction used). Writes rows.json: [{day, code, limit}].
Run from the repo: python build.py FIRST LAST OUT
"""
import json
import os
import sys
from datetime import date
from pathlib import Path

REPO = Path("/workspaces/StockPilot")
sys.path.insert(0, str(REPO))
os.chdir(REPO)
for line in (REPO / ".env").read_text().splitlines():
    k, _, v = line.partition("=")
    if k.strip() == "JQUANTS_API_KEY":
        os.environ["JQUANTS_API_KEY"] = v.strip().strip('"').strip("'")

from stockpilot import minute_swing as mw, plan_test as pt  # noqa: E402
from stockpilot.jquants import JQuantsMarketData  # noqa: E402

API = JQuantsMarketData(os.environ["JQUANTS_API_KEY"], retry_rate_limits=True)


class WithApi(pt.CachedSource):
    def __init__(self, prices, api, fins_root, store):
        super().__init__(prices, api or API, fins_root, store)


pt.CachedSource = WithApi

# 2020-10-01: the exchange's system failure, no trading all day. The day has no bars, which the 121-session screening
# window cannot take: it is left out of the sessions, as if the market had been closed.
from stockpilot import swing_data  # noqa: E402

HALTED = {date(2020, 10, 1)}
_load = swing_data.load


def load_without_halt(root, first=None, last=None):
    sessions, bars, masters, topix = _load(root, first, last)

    def kept():
        for day, rows in bars():
            if day not in HALTED:
                yield day, rows

    return [d for d in sessions if d not in HALTED], kept, masters, topix


swing_data.load = load_without_halt
first, last = date.fromisoformat(sys.argv[1]), date.fromisoformat(sys.argv[2])
out = Path(sys.argv[3]).resolve() if Path(sys.argv[3]).is_absolute() else Path(__file__).parent / sys.argv[3]
book, split = mw.orders("data/swing", "data/supply", "data/plan-test", first=first, last=last,
                        log=lambda m: print(m, flush=True))
rows = [dict(day=str(d), code=c, limit=limit) for d, made in book.items() for c, limit, _ in made]
out.write_text(json.dumps(rows))
print("rows", len(rows), "days", len(book), "split", split, flush=True)
