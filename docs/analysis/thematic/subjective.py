"""Subjective picks by Claude and GPT (design.md section 11): fix a pick list as a record scored by score.py.

    cd docs/analysis/thematic
    STOCKPILOT_ROOT=/workspaces/StockPilot PYTHONPATH=../../.. python3 subjective.py record DIR/claude.json record-2026-12-26-claude.json

The close is the raw close of the price basis day (2026-12-25) from data/swing; the stop is 8% below, rounded to 10 yen.
"""
import json
import os
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", HERE.parents[2]))
sys.path.insert(0, str(HERE.parents[2]))
from stockpilot import swing_data  # noqa: E402

BASIS = date(2026, 12, 25)


def closes(codes):
    _, bars, _, _ = swing_data.load(ROOT / "data" / "swing", first=BASIS, last=BASIS)
    out = {}
    for d, rows in bars():
        for c in codes:
            b = rows.get(c + "0")
            if b and b[6]:
                out[c] = float(b[6])
    return out


def record(src, out_name, verdict="pick"):
    body = json.loads(Path(src).read_text(encoding="utf-8"))
    px = closes([p["code"] for p in body["picks"]])
    missing = [p["code"] for p in body["picks"] if p["code"] not in px]
    if missing:
        raise SystemExit(f"no close on {BASIS}: {missing}")
    rows = [dict(code=p["code"], name=p["name"], theme=p["theme"], verdict=verdict, close=px[p["code"]],
                 stop=int(round(px[p["code"]] * 0.92, -1)), reason=p["why"]) for p in body["picks"]]
    rec = dict(day=str(BASIS), design="design.md 第11節（2026-12-26）", price_basis=f"{BASIS} の終値",
               source=str(Path(src).resolve().relative_to(HERE)),
               author=body.get("author"), note=body.get("note"), rows=rows)
    (HERE / out_name).write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("saved", out_name, len(rows))


if __name__ == "__main__":
    {"record": record}[sys.argv[1]](*sys.argv[2:])
