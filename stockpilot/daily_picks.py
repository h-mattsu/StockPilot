"""The automatic top 20: the candidate screen run every evening, and the next open's buy candidates from it.

``holdings top20`` saves the day's screen (``reports/<day>-top20.json``): candidate-screen v2, TSE Prime, a 100-share
lot within the watchlist's ``max_yen``, at most two stocks per sector. The evening holdings check then lists them
and, for each free slot, names a stock to buy at the next open: first the watchlist entries whose own conditions
were met on the close, then the screen's order, leaving out stocks held and stocks on the watchlist (those wait for
their own conditions). The exit plan of such a purchase is the default below, fixed when it is bought.

Buying the screen's top 20 at the next open was replayed on unused past data (plan-test-v1, 2017-2022): +0.27pt per
decision day against the same day's ETF, not distinguishable from chance. It is a way to keep slots filled under the
user's goal (small losses first, beating the ETF not required), not a validated edge.
"""

import json
from pathlib import Path

TOP = 20
# The mini swing chosen by the user on 2026-12-16 after mini-swing-v1 (no combination met the adoption rule; this one
# was among the least negative: -0.06% per trade in 2022-2026 at 0.05% cost each way).
DEFAULT_PLAN = dict(target_pct=3.0, target_limit=True, stop_pct=-5.0, stop_order=True, max_sessions=3, exit_close=True)
NOTE = ("自動の上位20は毎日の候補スクリーニング（v2、100株が1銘柄の上限以内、1業種2銘柄まで）。上位20を翌日の寄付きで買う過去検証"
        "（plan-test-v1、2017〜2022年）は同じ日の ETF を平均 +0.27pt 上回ったが、偶然と区別できず不採用。売りの条件（+3% の指値・−5% の逆指値・3営業日目の引け）も、ミニスイングの過去検証（mini-swing-v1）で採用基準を満たした組み合わせはなく、負けの小さい部類から利用者が選んだもの。枠を埋めるための候補で、"
        "買う前に悪い材料（業績予想の下方修正など）がないかを確かめる")


def path(reports_dir, day):
    return Path(reports_dir) / f"{day}-top20.json"


def save(reports_dir, day, screen):
    """Keep the fields the evening check reads; raises when the screen did not complete."""
    if screen.get("status") not in ("completed", "no_candidates"):
        raise ValueError(f"スクリーニングが完了していない（{screen.get('status')}: {screen.get('reason', '')}）")
    rows = [dict(place=c["place"], code=c["code"], name=c["name"], close=c["close"],
                 lot_cost_yen=round(c["lot_cost_yen"]), forward_per=c.get("forward_per"), pbr=c.get("pbr"),
                 change_20_pct=(c.get("returns_pct") or {}).get("20"), score=c["score"], one_off=c.get("one_off"))
            for c in screen.get("candidates", [])[:TOP]]
    body = dict(as_of=screen["as_of"], rule_version=screen.get("rule_version"), rules=screen.get("rules"),
                eligible=screen.get("eligible"), entries=rows)
    target = path(reports_dir, day)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return body


def load(reports_dir, day):
    target = path(reports_dir, day)
    return json.loads(target.read_text(encoding="utf-8")) if target.exists() else None


def section(top, held_codes, watch_section, max_names):
    """The top 20 with each stock's place in the user's book, and the next open's picks for the free slots."""
    held_codes = set(held_codes)
    watch_rows = (watch_section or {}).get("entries", [])
    watched = {r["code"] for r in watch_rows}
    free = max(max_names - len(held_codes), 0)
    picks = [dict(code=r["code"], name=r["name"], source="watchlist", plan=r["plan"])
             for r in watch_rows if r["status"] == "buy"][:free]
    entries = []
    for row in top["entries"]:
        tag = "held" if row["code"] in held_codes else "watched" if row["code"] in watched else None
        if tag is None and len(picks) < free:
            picks.append(dict(code=row["code"], name=row["name"], source="top20", place=row["place"],
                              lot_cost_yen=row["lot_cost_yen"], plan=DEFAULT_PLAN))
            tag = "pick"
        entries.append(dict(row, tag=tag))
    return dict(as_of=top["as_of"], entries=entries, free_slots=free, picks=picks, note=NOTE)


TAGS = dict(held="保有中", watched="監視リストにある（自分の条件で判定）", pick="明日の寄付きの候補")


def plan_text(plan):
    target = (f"+{plan['target_pct']}%" + ("（指値）" if plan.get("target_limit") else "")) \
        if "target_pct" in plan else "利益確定なし"
    stop = f"{plan['stop_pct']}%" + ("（逆指値）" if plan.get("stop_order") else "")
    days = f"{plan['max_sessions']}営業日" + ("目の引け" if plan.get("exit_close") else "")
    return f"{target}／{stop}／{days}"


def lines(sec):
    out = [f"## 明日の寄付きの候補（空き {sec['free_slots']}枠）"]
    if not sec["picks"]:
        out.append("- なし" + ("（枠が空いていない）" if not sec["free_slots"] else "（条件を満たした銘柄がない）"))
    for p in sec["picks"]:
        where = "監視リストの条件を満たした" if p["source"] == "watchlist" else f"自動の上位20の{p['place']}位"
        out.append(f"- {p['name'] or p['code']}（{p['code'][:4]}）：{where}。100株、買った後 {plan_text(p['plan'])}")
    out += ["", f"## 自動の上位20（{sec['as_of']} の終値、毎日入れ替え）"]
    for r in sec["entries"]:
        per = "—" if r["forward_per"] is None else f"{r['forward_per']:.1f}"
        change = "—" if r["change_20_pct"] is None else f"{r['change_20_pct']:+.1f}%"
        tag = f" ← {TAGS[r['tag']]}" if r["tag"] else ""
        out.append(f"- {r['place']}. {r['name']}（{r['code'][:4]}）{r['close']:,.0f}円・100株 約{r['lot_cost_yen']:,}円・"
                   f"予想PER {per}・20日 {change}{tag}")
    return out + ["", f"注：{sec['note']}"]


def action_lines(sec):
    return [f"自動の上位20から明日の寄付きの候補：{p['name'] or p['code']}（{p['code'][:4]}、{p['place']}位）"
            "。買う前に悪い材料がないか確かめる" for p in sec["picks"] if p["source"] == "top20"]
