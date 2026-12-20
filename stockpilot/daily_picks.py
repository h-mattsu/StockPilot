"""The automatic top 20: the candidate screen run every evening. Since 2026-12-19 it is a reference; the watchlist is
filled from its whole ranking (``pool``) by ``watch_fill``, and purchases are limits on watched stocks only.

``holdings top20`` saves the day's screen (``reports/<day>-top20.json``): candidate-screen v2, TSE Prime, a 100-share
lot within the watchlist's ``max_yen``, at most two stocks per sector. The evening holdings check then lists them
and, for each free slot, names a stock to buy at the next open: first the watchlist entries whose own conditions
were met on the close. Until 2026-12-19 the screen's order followed for a purchase at the open.

Buying the screen's top 20 at the next open was replayed on unused past data (plan-test-v1, 2017-2022): +0.27pt per
decision day against the same day's ETF, not distinguishable from chance. It is a way to keep slots filled under the
user's goal (small losses first, beating the ETF not required), not a validated edge.

Since 2026-12-17 the stocks whose reported short positions (S3, ``stockpilot.supply_backtest.ShortReports``) are in
the top 20% of the screen's eligible stocks are left out before the 20 are taken, and the next stocks in the
screen's order fill their places (mini-swing-v2, docs/analysis/mini-swing: +0.02pt per trade in 2017-2021 and
+0.03pt in 2022-2026 for the +3%/-5%/3rd-session plan, every year of 2022-2026 better, still below zero after).
"""

from datetime import timedelta
import json
from pathlib import Path

TOP = 20
RESERVE = 20  # places 21-40, kept to fill the watchlist (``watch_fill``)
# Since 2026-12-20 (the user's choice) an unsold purchase waits until the 3rd session's close, the day of the purchase
# being the first; from 2026-12-19 it was sold at that day's close, before that +3% / -5% / the 3rd session's close. Not
# validated: waiting reaches the sell price more often and the -3% stop more often (reach-days.json, seen data).
DEFAULT_PLAN = dict(target_pct=1.0, target_limit=True, stop_pct=-3.0, stop_order=True, max_sessions=3, exit_close=True)
NOTE = ("自動の上位20は毎日の候補スクリーニング（v2、100株が1銘柄の上限以内、1業種2銘柄まで）の参考の一覧で、ここから直接は買わない。"
        "監視リストは、同じスクリーニングの対象から、業績（予想ROEと会社予想の修正）と下がりにくさで選ぶ（watch_fill、利用者が2026-12-19に決定）。"
        "売りの条件（+1% の指値・−3% の逆指値・3営業日目の引け。ページの利益確定は「3割で届く売値」）は、利用者が選んだもので、平均の利益が出ることは確かめられていない。"
        "買う前に悪い材料がないかを確かめる。空売りの大口報告が対象の上位20%の銘柄は外している（mini-swing-v2）")
SHORT_RULE = "mini-swing-v2"
SHORT_DAYS = 90
SHORT_ENDPOINT = "/markets/short-sale-report"


def short_totals(source, sessions, day, cache_root="data/supply"):
    """S3 per code usable on the evening of ``day``: reports disclosed before ``day`` within 90 days.

    Sessions saved in ``cache_root`` (the daily record's copy, two sessions behind) are read from it, the rest from
    J-Quants; the definition is ``ShortReports(strict=True)``, the one measured in mini-swing-v2.
    """
    from . import supply_data
    from .supply_backtest import ShortReports

    reports = ShortReports(strict=True)
    for d in sorted(sessions):
        if not day - timedelta(days=SHORT_DAYS + 1) <= d < day:
            continue
        rows = supply_data.read(cache_root, "short_positions", d)
        reports.add(rows if rows is not None else list(source.records(SHORT_ENDPOINT, {"disc_date": str(d)})))
    return reports.totals(day)


def leave_out_short_sellers(screen, totals, rules):
    """``screen`` with its candidates taken again without the top 20% by S3, and what was left out."""
    from .candidates import pick
    from .mini_swing import short_flags

    codes = screen.get("eligible_codes", [])
    left = short_flags(codes, totals)[0]
    values = sorted(totals.get(c, 0.0) for c in codes)
    cut = values[min(int(0.8 * len(values)), len(values) - 1)] if values else None
    ordered = sorted(screen.get("scored", {}).values(), key=lambda r: r["place"])
    dropped = [dict(place=r["place"], code=r["code"], name=r["name"], short_pct=round(100 * totals[r["code"]], 2))
               for r in screen.get("candidates", []) if r["code"] in left]
    out = dict(screen, candidates=pick(ordered, rules, left), short_left=sorted(left))
    return out, dict(rule=SHORT_RULE, status="applied", eligible=len(codes), left_out_count=len(left),
                     cut_pct=None if cut is None else round(100 * cut, 2), left_out_of_top=dropped)


def path(reports_dir, day):
    return Path(reports_dir) / f"{day}-top20.json"


def reserve(screen, skip=frozenset(), count=RESERVE):
    """The screen's next ``count`` stocks after its candidates, in order, keeping the per-sector cap."""
    cap = (screen.get("rules") or {}).get("max_per_sector")
    taken = {c["code"] for c in screen.get("candidates", [])}
    per_sector = {}
    for c in screen.get("candidates", []):
        per_sector[c.get("sector")] = per_sector.get(c.get("sector"), 0) + 1
    out = []
    for row in sorted(screen.get("scored", {}).values(), key=lambda r: r["place"]):
        if len(out) >= count:
            break
        if row["code"] in taken or row["code"] in skip or (cap and per_sector.get(row.get("sector"), 0) >= cap):
            continue
        per_sector[row.get("sector")] = per_sector.get(row.get("sector"), 0) + 1
        out.append(row)
    return out


def saved_row(c):
    return dict(place=c["place"], code=c["code"], name=c["name"], close=c["close"],
                lot_cost_yen=round(c["lot_cost_yen"]), forward_per=c.get("forward_per"), pbr=c.get("pbr"),
                change_20_pct=(c.get("returns_pct") or {}).get("20"), score=c["score"], one_off=c.get("one_off"))


def save(reports_dir, day, screen, short_filter=None):
    """Keep the fields the evening check reads; raises when the screen did not complete."""
    if screen.get("status") not in ("completed", "no_candidates"):
        raise ValueError(f"スクリーニングが完了していない（{screen.get('status')}: {screen.get('reason', '')}）")
    rows = [saved_row(c) for c in screen.get("candidates", [])[:TOP]]
    skip = set(screen.get("short_left", []))
    body = dict(as_of=screen["as_of"], rule_version=screen.get("rule_version"), rules=screen.get("rules"),
                eligible=screen.get("eligible"), entries=rows,
                reserve=[saved_row(c) for c in reserve(screen, skip)])
    # Every eligible stock left after the short filter, with the ranks the watchlist is chosen by (``watch_fill``).
    body["pool"] = [dict(saved_row(r), sector=r.get("sector"), quality=r["ranks"]["quality"], revision=r["ranks"]["revision"])
                    for r in sorted(screen.get("scored", {}).values(), key=lambda r: r["place"])
                    if r["code"] not in skip and "ranks" in r]
    if short_filter is not None:
        body["short_filter"] = short_filter
    target = path(reports_dir, day)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return body


def load(reports_dir, day):
    target = path(reports_dir, day)
    return json.loads(target.read_text(encoding="utf-8")) if target.exists() else None


def section(top, held_codes, watch_section, max_names):
    """The top 20 with each stock's place in the user's book, and the watched stocks whose conditions were met."""
    held_codes = set(held_codes)
    watch_rows = (watch_section or {}).get("entries", [])
    watched = {r["code"] for r in watch_rows}
    free = max(max_names - len(held_codes), 0)
    picks = [dict(code=r["code"], name=r["name"], source="watchlist", plan=r["plan"])
             for r in watch_rows if r["status"] == "buy"][:free]
    entries = []
    for row in top["entries"]:
        tag = "held" if row["code"] in held_codes else "watched" if row["code"] in watched else None
        entries.append(dict(row, tag=tag))
    return dict(as_of=top["as_of"], entries=entries, free_slots=free, picks=picks, note=NOTE,
                short_filter=top.get("short_filter"))


TAGS = dict(held="保有中", watched="監視リストにある（自分の条件で判定）")


def plan_text(plan):
    target = (f"+{plan['target_pct']}%" + ("（指値）" if plan.get("target_limit") else "")) \
        if "target_pct" in plan else "利益確定なし"
    stop = f"{plan['stop_pct']}%" + ("（逆指値）" if plan.get("stop_order") else "")
    days = f"{plan['max_sessions']}営業日" + ("目の引け" if plan.get("exit_close") else "")
    if plan["max_sessions"] == 1 and plan.get("exit_close"):
        days = "当日の引け"
    return f"{target}／{stop}／{days}"


def lines(sec):
    out = [f"## 明日の買い注文の候補（空き {sec['free_slots']}枠、指値と順番は監視リストのページ）"]
    if not sec["picks"]:
        out.append("- なし" + ("（枠が空いていない）" if not sec["free_slots"] else "（条件を満たした銘柄がない）"))
    for p in sec["picks"]:
        out.append(f"- {p['name'] or p['code']}（{p['code'][:4]}）：監視リストの条件を満たした。100株、買った後 {plan_text(p['plan'])}")
    out += ["", f"## 自動の上位20（{sec['as_of']} の終値、毎日入れ替え）"]
    for r in sec["entries"]:
        per = "—" if r["forward_per"] is None else f"{r['forward_per']:.1f}"
        change = "—" if r["change_20_pct"] is None else f"{r['change_20_pct']:+.1f}%"
        tag = f" ← {TAGS[r['tag']]}" if r["tag"] else ""
        out.append(f"- {r['place']}. {r['name']}（{r['code'][:4]}）{r['close']:,.0f}円・100株 約{r['lot_cost_yen']:,}円・"
                   f"予想PER {per}・20日 {change}{tag}")
    out += short_lines(sec.get("short_filter"))
    return out + ["", f"注：{sec['note']}"]


def short_lines(short):
    if short is None:
        return []
    if short.get("status") != "applied":
        return ["", f"空売りの大口報告で外す処理ができなかった（{short.get('reason', '')}）。上位20は外さずに並べている"]
    head = (f"空売りの大口報告で外した銘柄：対象{short['eligible']}銘柄のうち、報告の合計が {short['cut_pct']}% 以上の"
            f"{short['left_out_count']}銘柄")
    if not short["left_out_of_top"]:
        return ["", head + "（元の上位20には入っていなかった）"]
    return ["", head + "。元の上位20から外したもの："] + [
        f"- 元の{r['place']}位 {r['name']}（{r['code'][:4]}）：空売りの大口報告 計{r['short_pct']}%"
        for r in short["left_out_of_top"]]

