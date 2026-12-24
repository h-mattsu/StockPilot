"""The record of the individual stocks bought for the long term, each set against the TOPIX ETF (the user, 2026-12-24).

The long-term money is mainly the TOPIX ETF (1306); a part goes to stocks the user picks. Each purchase is written
with its day, price, shares and reason (``long-record add``, when the user tells of one; never from the broker's
files on its own); the report sets each against 1306 bought the same day, so the user can see whether their own
picks beat it. ``data/longterm/record.json`` is personal and outside git. Dividends are not counted (on either side).
The report also shows the newest candidates (``docs/analysis/long-term/candidates.py``), which are no tested rule.
"""

from datetime import date
import json
from pathlib import Path

from .files import publish

MARKET = "13060"
HIGH_YIELD = 7.0  # a forecast dividend yield this high is often a one-off (a memorial dividend): said so


def code5(code):
    code = str(code).strip()
    return code + "0" if len(code) == 4 else code


def load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError:
        return dict(entries=[])


def save(path, record):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    publish(Path(path), json.dumps(record, ensure_ascii=False, indent=1) + "\n")


def add(record, code, name, day, price, shares, reason):
    if price <= 0 or shares <= 0:
        raise ValueError("price and shares must be positive")
    if not reason.strip():
        raise ValueError("a reason is required: the record is for checking it later")
    entry = dict(code=code5(code), name=name, day=str(day), price=float(price), shares=int(shares),
                 reason=reason.strip())
    record.setdefault("entries", []).append(entry)
    return entry


def sell(record, code, day, price):
    """The oldest open entry of ``code`` is closed at ``price`` on ``day``."""
    entry = next((e for e in record.get("entries", []) if e["code"] == code5(code) and not e.get("sold_day")), None)
    if entry is None:
        raise ValueError(f"no open entry of {code}")
    if str(day) < entry["day"]:
        raise ValueError("sold before it was bought")
    entry.update(sold_day=str(day), sold_price=float(price))
    return entry


def closes(swing_root, codes, first, last):
    """{code: [(day, adjusted close, raw close)]} from the daily bars (adjusted for splits within the window)."""
    from .swing_data import load as load_bars

    _, bars, _, _ = load_bars(swing_root, first, last)
    out = {c: [] for c in codes}
    for d, rows in bars():
        for c in codes:
            b = rows.get(c)
            if b and b[3] is not None:
                out[c].append((d, b[3], b[6] if b[6] is not None else b[3]))
    return out


def on_or_after(series, day):
    return next((x for x in series if x[0] >= day), None)


def on_or_before(series, day):
    found = [x for x in series if x[0] <= day]
    return found[-1] if found else None


def result(entry, series, market, today):
    """(return, market's return, end day) of one entry; None when the bars do not reach its day."""
    bought = date.fromisoformat(entry["day"])
    end = date.fromisoformat(entry["sold_day"]) if entry.get("sold_day") else today
    first, last = on_or_after(series, bought), on_or_before(series, end)
    m0, m1 = on_or_after(market, bought), on_or_before(market, end)
    if not (first and last and m0 and m1) or last[0] < first[0]:
        return None
    # the price paid, carried to the adjusted scale by the raw close of the day it was bought
    if entry.get("sold_day"):
        own = entry["sold_price"] / entry["price"] * (first[2] / first[1]) / (last[2] / last[1]) - 1
    else:
        own = first[2] / entry["price"] * last[1] / first[1] - 1
    return own, m1[1] / m0[1] - 1, last[0]


def pct(v):
    return "—" if v is None else f"{100 * v:+.1f}%"


def yen(v):
    return f"{v:,.0f}" if v == int(v) else f"{v:,.1f}"


def shape(c):
    """The daily and weekly shape of a candidate, '—' when the candidates file is older than the column."""
    return c.get("shape") or "—"


def growth(c):
    return "—" if c.get("growth") is None else ("プラス" if c["growth"] else "—")


def page(record, results, today, candidates=None):
    out = [f"{today:%Y-%m-%d} の確認。中長期のお金の中心は TOPIX連動ETF（1306）。この表は、その一部で利用者が選んだ個別株を、"
           "同じ日に 1306 を買った場合と比べる。配当・分配金は数えない（個別株の配当が多いと、実際はこの差より少し有利）。", ""]
    entries = record.get("entries", [])
    out += ["## 記録", ""]
    if not entries:
        out += ["まだ記録はありません。買ったら、銘柄・日付・値段・株数・買った理由を伝えてください。", ""]
    else:
        out += ["| 銘柄 | 買った日・値段 | 株数 | 今（売った日） | 損益 | 1306 | 1306との差 | 買った理由 |",
                "| --- | --- | ---: | --- | ---: | ---: | ---: | --- |"]
        wins, n = 0, 0
        for e, r in zip(entries, results):
            name = f"{e['name']}（{e['code'][:4]}）"
            if r is None:
                out.append(f"| {name} | {e['day']}・{yen(e['price'])}円 | {e['shares']} | 値段なし | — | — | — | {e['reason']} |")
                continue
            own, mkt, end = r
            n += 1
            wins += own > mkt
            when = f"売った {end:%m/%d}" if e.get("sold_day") else f"{end:%m/%d}"
            out.append(f"| {name} | {e['day']}・{yen(e['price'])}円 | {e['shares']} | {when} | {pct(own)} | {pct(mkt)} | "
                       f"{pct(own - mkt)} | {e['reason']} |")
        out += ["", f"1306 に勝っている記録：{wins}／{n}。1年以上たった記録で、利用者の見立てが 1306 に勝っているかを判断する。", ""]
    if candidates:
        out += [f"## 候補（{candidates['day']} の月末の表から）", "",
                f"条件：{candidates['rule']} 条件を通ったのは {candidates['passed']} 銘柄。", "",
                "| 銘柄 | 業種 | 日足・週足の形 | 業績 | 時価総額 | 値段 | 100株 | 予想PER | PBR | 配当利回り | 配当性向 | ROE | 自己資本比率 | 今期の利益予想 | 12か月の値動き |",
                "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for c in candidates["rows"]:
            y = f"{c['yield_pct']:.1f}%" + ("（特別配当かも）" if c["yield_pct"] >= HIGH_YIELD else "")
            cap = f"{c['cap_oku']:,}億円" if c.get("cap_oku") is not None else "—"
            payout = f"{c['payout_pct']}%" if c.get("payout_pct") is not None else "—"
            out.append(f"| {c['name']}（{c['code'][:4]}） | {c['sector']} | {shape(c)} | {growth(c)} | {cap} | {yen(c['price'])}円 | {yen(c['price'] * 100)}円 | "
                       f"{c['per']:.1f}倍 | {c['pbr']:.2f}倍 | {y} | {payout} | {c['roe_pct']:.1f}% | {c['equity_pct']}% | "
                       f"{c['op_forecast_pct']:+.1f}% | " + (f"{c['ret_12m_pct']:+.1f}%" if c.get("ret_12m_pct") is not None
                                                             else "—") + " |")
        if candidates.get("trend") is not None:
            counts = candidates.get("shapes", {})
            out += ["", "### 上昇の形（日足・週足とも上向き）で、プラス業績の候補", "",
                    "同じ条件を通った銘柄のうち、5日線が5日前より上・13週線が4週前より上で、今期の営業利益の予想と直近の累計がどちらも"
                    "前の年より増えているもの（上の点数の順）。条件を通った銘柄の形："
                    + "・".join(f"{k} {counts.get(k, 0)}" for k in ("日↑週↑", "日↑週↓", "日↓週↑", "日↓週↓")) + "。", ""]
            if candidates["trend"]:
                out += ["| 銘柄 | 業種 | 値段 | 100株 | 予想PER | 配当利回り | 今期の利益予想 | 上の10銘柄 |",
                        "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |"]
                top = {c["code"] for c in candidates["rows"]}
                for c in candidates["trend"]:
                    out.append(f"| {c['name']}（{c['code'][:4]}） | {c['sector']} | {yen(c['price'])}円 | {yen(c['price'] * 100)}円 | "
                               f"{c['per']:.1f}倍 | {c['yield_pct']:.1f}% | {c['op_forecast_pct']:+.1f}% | "
                               f"{'入っている' if c['code'] in top else '—'} |")
            else:
                out.append("今は当てはまる銘柄がない。")
            out += ["", "- 2017〜2021年の候補に当てはめると（既に見たデータでの探索）、12か月で 1306 との差は、上昇の形で −0.1%、"
                    "上昇の形でプラス業績で +3.7%（46件、勝ったのは59%）、反発の初期（日足だけ上向き）で −6.0% と一番悪かった。"
                    "ただし、この絞り方を固定して2022〜2025年で確かめると、絞らない候補との差は +0.4ポイントで、良くする証拠はなかった（週足の下向きが弱まった銘柄に絞ると −1.7ポイント。"
                    "docs/analysis/long-term/result-shape-v1.md）。形は見た目の目安にとどめる。"]
        out += ["", "- 候補は「大きい会社で、安くて配当が多く、財務が固い」を数字にしたもので、検証したルールではない。過去10年の検証では、"
                "割安や配当の物差しは2018〜2021年に 1306 に負け、2022年から勝った（docs/analysis/long-term/result-v1.md）。",
                "- 1つに絞らず、業種を分けて5〜10銘柄にする。買う前に、決算短信と配当の予想（特別配当でないか）を確かめる。", ""]
    return "\n".join(out) + "\n"


def make(today, record_path, out_dir, swing_root="data/swing", candidates_path=None):
    record = load(record_path)
    entries = record.get("entries", [])
    results = []
    if entries:
        first = min(date.fromisoformat(e["day"]) for e in entries)
        series = closes(swing_root, {e["code"] for e in entries} | {MARKET}, first, today)
        results = [result(e, series[e["code"]], series[MARKET], today) for e in entries]
    try:
        candidates = json.loads(Path(candidates_path).read_text(encoding="utf-8")) if candidates_path else None
    except (OSError, ValueError):
        candidates = None
    target = Path(out_dir) / f"{today}-long.md"
    publish(target, page(record, results, today, candidates))
    return target
