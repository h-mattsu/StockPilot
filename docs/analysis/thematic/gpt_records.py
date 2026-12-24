"""GPT's judgments of 2026-12-24 as records in the same shape as record-2026-12-24*.json, so score.py scores them
alongside Claude's. GPT's own files (gpt-2026-12-24/) are kept as they came; this only rewrites them.

- gpt-s1: stage 1, GPT's own picks (8 names), made without seeing Claude's candidates.
- gpt-s2: stage 2, GPT's verdicts on Claude's 11 names, given only the names and the same conditions.
- gpt-s3: stage 3, after reading Claude's records: the stage-2 verdicts with the changes of compare-2026-12-24-gpt.json.

``python gpt_records.py`` writes record-2026-12-24-gpt-s1.json, -s2.json and -s3.json here.
"""
import csv
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
DAY = "2026-12-24"
SRC = HERE / f"gpt-{DAY}"
KEEP = ("code", "name", "theme", "verdict", "order", "close", "stop", "gap", "evidence", "up_if", "down_if")


def rows(stage):
    with open(SRC / f"gpt-stage{stage}-{DAY}.csv", encoding="utf-8-sig", newline="") as f:
        out = []
        for r in csv.DictReader(f):
            assert (r["day"], r["author"], r["stage"]) == (DAY, "GPT", str(stage)), r
            assert r["verdict"] in ("buy", "wait", "skip"), r
            out.append(dict({k: r[k] for k in KEEP}, close=float(r["close"]), stop=float(r["stop"])))
    return out


def stage3(stage2):
    compare = json.loads((SRC / f"compare-{DAY}-gpt.json").read_text(encoding="utf-8"))
    after = {r["code"]: r for r in compare["split"]}
    agreed = {r["code"]: r for r in compare["agreed"]}
    assert set(after) | set(agreed) == {r["code"] for r in stage2}, "stage 3 must cover the 11 names of stage 2"
    out = []
    for r in stage2:
        if r["code"] in after:
            s = after[r["code"]]
            assert s["gpt_stage2"] == r["verdict"], (r["code"], s["gpt_stage2"], r["verdict"])
            new = s["gpt_after_reading_claude"]
            out.append(dict(r, verdict=new, was=r["verdict"], change_reason=s["change_reason"],
                            up_if=s["deciding_number"], deciding_date=s["deciding_date"]))
        else:
            assert agreed[r["code"]]["verdict"] == r["verdict"], r["code"]
            out.append(dict(r))
    return out


def write(name, rows_, **head):
    body = dict(day=DAY, author="GPT", **head, rows=rows_)
    (HERE / f"record-{DAY}-{name}.json").write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n",
                                                    encoding="utf-8")


def main():
    common = dict(
        source=f"gpt-{DAY}/（GPT が作った元のファイル。直さない）",
        price_basis=f"{DAY} の終値（調整前）。照合は 3・6・12か月後に、同じ期間の 1306 と比べる（配当・分配金込み）",
        order_check="GPT の order 欄は 12/24 時点の決まり（保有5銘柄まで）での判定。その上限は 12/24 の夜に利用者がやめた")
    s1, s2 = rows(1), rows(2)
    write("gpt-s1", s1, stage=1, made="Claude の候補を見ずに、同じ条件で GPT が選んだ8銘柄", **common)
    write("gpt-s2", s2, stage=2, made="Claude の11銘柄を、銘柄名と同じ条件だけ渡して GPT が判定", **common)
    write("gpt-s3", stage3(s2), stage=3, made="Claude の記録（当初版・見直し版）を読んだ後の GPT の判定", **common)


if __name__ == "__main__":
    main()
