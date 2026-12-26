"""The W1 companies of 2026-12-25 (design.md section 10) from screen-2026-12-25.json.

    python3 w1list.py OUT.json
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def w1(r):
    return (r["range20"] is not None and r["range20"] <= 2.0 and not r["exclude"]
            and (r["roe"] or 0) >= 10 and (r["q_yoy"] or 0) > 0 and r["downs"] == 0
            and (r["margin_change"] or 0) > 0 and r["ret_12m"] is not None and r["ret_12m"] < 50)


if __name__ == "__main__":
    rows = [r for r in json.loads((HERE / "screen-2026-12-25.json").read_text()) if w1(r)]
    Path(sys.argv[1]).write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n")
    print(len(rows))
