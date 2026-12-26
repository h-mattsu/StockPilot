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


# One theme name per company for the "two per theme" rule (Claude's grouping of both lists' themes).
THEMES = {
    "6622": "電力網・データセンター", "5805": "電力網・データセンター", "1951": "電力網・データセンター",
    "7167": "金利の上昇（銀行）", "8331": "金利の上昇（銀行）", "8308": "金利の上昇（銀行）",
    "6268": "省人化（ロボット・自動化）", "6506": "省人化（ロボット・自動化）", "6383": "省人化（ロボット・自動化）",
    "6113": "省人化（ロボット・自動化）",
    "7012": "防衛", "4403": "防衛", "6946": "防衛",
    "6588": "食料品の消費税の引き下げ（レジ）", "4431": "食料品の消費税の引き下げ（レジ）",
    "6062": "介護", "3360": "介護", "7014": "造船", "4816": "コンテンツ", "9468": "コンテンツ",
    "4204": "上下水道の老朽更新", "9551": "上下水道の老朽更新",
    "6315": "半導体の設備・部材", "6264": "半導体の設備・部材", "6254": "半導体の設備・部材",
    "9722": "訪日客", "7532": "訪日客", "8233": "訪日客",
}


def combine(folder):
    """Each company of both lists: who picked it, both reviews, and the group. Writes combined.json and both.json."""
    d = HERE / folder
    lists = {who: json.loads((d / f"{who}.json").read_text(encoding="utf-8"))["picks"] for who in ("claude", "gpt")}
    reviews = {"claude": json.loads((d / "review-claude-of-gpt.json").read_text(encoding="utf-8"))["reviews"],
               "gpt": json.loads((d / "review-gpt-of-claude.json").read_text(encoding="utf-8"))["reviews"]}
    verdict = {who: {r["code"]: r for r in rs} for who, rs in reviews.items()}
    gpt_self = {x["code"] for x in json.loads((d / "review-gpt-of-claude.json").read_text(encoding="utf-8")).get("self_changes", [])}
    rows = {}
    for who, picks in lists.items():
        other = "gpt" if who == "claude" else "claude"
        for p in picks:
            r = rows.setdefault(p["code"], dict(code=p["code"], name=p["name"], theme=THEMES[p["code"]], picked_by=[]))
            r["picked_by"].append(who)
            r.setdefault("why", {})[who] = p["why"]
    for c, r in rows.items():
        # a picker keeps its own pick, unless it lowered it after seeing the other list (GPT's self_changes)
        r["claude"] = "残す" if "claude" in r["picked_by"] else verdict["claude"][c]["verdict"]
        if "gpt" in r["picked_by"]:
            r["gpt"] = "外す" if c in gpt_self else "残す"
        else:
            r["gpt"] = verdict["gpt"][c]["verdict"]
        for who in ("claude", "gpt"):
            if c in verdict[who]:
                r.setdefault("review", {})[who] = verdict[who][c]["reason"]
        keep = [r["claude"], r["gpt"]].count("残す")
        r["group"] = {2: "両方が残す", 1: "片方だけ残す", 0: "両方が外す"}[keep]
    out = sorted(rows.values(), key=lambda r: (["両方が残す", "片方だけ残す", "両方が外す"].index(r["group"]), r["theme"], r["code"]))
    (d / "combined.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    both = [dict(code=r["code"], name=r["name"], theme=r["theme"], verdict="both") for r in out if r["group"] == "両方が残す"]
    (d / "both.json").write_text(json.dumps(dict(day=str(BASIS), rows=both), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for g in ("両方が残す", "片方だけ残す", "両方が外す"):
        print(g, [f"{r['name']}（{r['code']}）" for r in out if r["group"] == g])


def final(folder, out_name):
    """The record of the judged companies (judge-both.json): verdict = the judgment, stop 8% below the close for
    scoring; buy and buy_stop (from the buy price) for the orders."""
    d = HERE / folder
    j = json.loads((d / "judge-both.json").read_text(encoding="utf-8"))["rows"]
    comb = {r["code"]: r for r in json.loads((d / "combined.json").read_text(encoding="utf-8"))}
    rows = []
    for r in j:
        row = dict(code=r["code"], name=r["name"], theme=r["theme"], verdict=r["judgment"], why=r["why"],
                   close=r["close"], stop=int(round(r["close"] * 0.92, -1)), picked_by=comb[r["code"]]["picked_by"],
                   now=r["now"], next=r["next"], dev25=r["dev25"], ret20=r["ret20"], next_earnings=r["next_earnings"])
        if r.get("buy"):
            row.update(buy=r["buy"], buy_stop=r["stop"])
        rows.append(row)
    rec = dict(day=str(BASIS), design="design.md 第11節（2026-12-26）", price_basis=f"{BASIS} の終値",
               source=f"{folder}/judge-both.json", rules="protocol-judge-2026-12-25.md",
               note="Claude と GPT の両方が残した16社に、12/25 と同じ判断の決まりを当てはめた", rows=rows)
    (HERE / out_name).write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("saved", out_name, {v: sum(r["verdict"] == v for r in rows) for v in ("買ってもいい", "待つ", "見送り")})


if __name__ == "__main__":
    {"record": record, "combine": combine, "final": final}[sys.argv[1]](*sys.argv[2:])
