"""The morning check of company disclosures before the open (the user, 2026-12-19: the morning run must always do it).

Every weekday run between 7:00 and 9:00 JST (7:00 and 8:40) reads the TDnet lists from the last session's close to now
for every watched and held stock and writes ``<reports>/<today>-disclosures.json``. A title naming results, a forecast or
dividend change, new shares, a loss or trouble takes the stock out of the day's candidates until the user has read it:
a title does not say whether the news is good, so it is never judged as harmless by itself. Lists that could not be read
are never shown as "no news": the page and the notification then say that the check is not done.

From 9:00 to 15:30 the same check runs about every 15 minutes (the user, 2026-12-20). Only a disclosure that must be
read is told and changes the page; ``<today>-intraday.json`` keeps the reads failed in a row and what the page shows.

A notification can be missed and a stopped Mac updates nothing, so the page opens with a warning (``banner``, the user,
2026-12-20): what must be read, when the last check ran and when the next ones are due. The widget that draws it turns
yellow by itself once a due check is ``LATE`` minutes overdue, and the page is renewed at noon and 14:30 even when no
disclosure came out, so that "nothing found" can be told from "not running".
"""

from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from time import sleep

from .company_news import tdnet
from .files import publish
from .market import JAPAN

OPEN, CLOSE = time(9, 0), time(15, 30)
FAILED_READS = 2  # in a row during the session before the user is told
HOLD_WORDS = ("決算", "業績", "予想", "修正", "訂正", "下方", "特別損失", "減損", "損失", "減配", "無配", "配当", "不正", "不適切",
              "不祥事", "調査", "訴訟", "行政処分", "課徴金", "勧告", "募集", "売出", "新株", "第三者割当", "転換社債", "監理", "上場",
              "公開買付", "株式交換", "合併", "買収", "延期", "債務", "債権", "継続企業", "火災", "事故", "漏えい", "不正アクセス", "サイバー",
              "希望退職", "リコール", "回収", "停止", "異動", "お詫び")
SUFFIX = "-disclosures.json"
CHECKS = ("07:00", "08:40", "12:00", "14:30")  # the checks of a session day that renew the page
LATE = 30  # minutes after which a check the page does not show counts as missed; writing the page takes about five
ALERT = "開示の警告"  # the heading of the warning, also its key in data/watch/doc.json
HELD_ACTION = "すぐ読む。悪い・判断できないなら、期限を待たずに売る"  # the user, 2026-12-20
WATCHED_ACTION = "買い注文があれば取り消し、読むまで注文しない。もう買えていたら、すぐ読む。悪い・判断できないなら売る"
NEXT = "この後の確認"  # the row of the warning with the checks to come
UNREAD = "更新・削除された開示があり、内容を確認できない"
RESULTS = "決算の直後"  # the user, 2026-12-20: no purchase on the session after results (mini-swing-v11)


def must_read(title):
    return any(word in title for word in HOLD_WORDS)


def is_results(title):
    return "決算短信" in title and "訂正" not in title


def results_reason(news, day):
    """``RESULTS`` when a report of results came out after the close of ``day``, from any list of titles and times."""
    if not news:
        return None
    close = datetime.combine(date.fromisoformat(str(day)), CLOSE, JAPAN.timezone)
    out = any(is_results(n["title"]) and datetime.fromisoformat(n["published_at"]) >= close for n in news)
    return RESULTS if out else None


def path(reports_dir, today):
    return Path(reports_dir) / f"{today}{SUFFIX}"


def stocks(reports_dir, watchlist_path, today, holdings_path=None, broker_dir=None):
    """``(last checked session before today, {4-digit code: (name, held)})`` from the newest evening check and the watchlist."""
    from . import holdings, trade_log, watchlist as watch

    days = [p.stem for p in sorted(Path(reports_dir).glob("????-??-??.json")) if p.stem < str(today)]
    if not days:
        raise ValueError("前営業日の確認がありません")
    report = json.loads((Path(reports_dir) / f"{days[-1]}.json").read_text(encoding="utf-8"))
    found = {e.code[:4]: (e.name, False) for e in watch.load(watchlist_path)[1] if e.removed_on is None}
    holdings_path = Path(holdings_path or Path(watchlist_path).with_name("holdings.json"))
    if holdings_path.exists():
        found.update({p.code[:4]: (p.name, True) for p in holdings.load(holdings_path)[1] if p.sold_on is None})
    else:
        found.update({p["code"][:4]: (p.get("name"), True) for p in report.get("positions", []) if not p.get("sold_on")})
    if broker_dir:
        orders, _ = trade_log.load(broker_dir)
        for p in trade_log.match(orders)[1]:
            found[p["code"][:4]] = (p["name"], True)
    return date.fromisoformat(days[-1]), found


def read(wanted, previous, now, fetch, tries=3, wait=20, pause=sleep, earlier=None):
    """Rows by code, unread codes, failed days, last successful check and unread codes per day."""
    start = datetime.combine(previous, CLOSE, JAPAN.timezone)
    earlier = earlier or {}
    rows, unread, failed = {}, set(), {}
    successful = {}
    unread_by_day = {}
    for k in range((now.date() - previous).days + 1):
        on = previous + timedelta(days=k)
        cutoff = now if on == now.date() else datetime.combine(on, time(23, 59), JAPAN.timezone)
        key = str(on)
        collected, unread_today = {}, set()
        for attempt in range(tries):
            found, gaps = tdnet(cutoff, fetch)
            for row in found:
                code = row["code"][:4]
                if code in wanted and row["published_at"] >= start:
                    item = dict(title=row["title"], published_at=row["published_at"].isoformat(),
                                url=row["original_url"], hold=must_read(row["title"]))
                    collected[code, item["published_at"], item["title"]] = item
            of_stock = [g for g in gaps if len(g) > 5 and g[:5].isalnum() and g[5] == " "]  # "72030 08:00 ..."
            broken = [g for g in gaps if g not in of_stock]
            gaps_today = {g[:4] for g in of_stock if not (on == previous and g[6:11] < f"{CLOSE:%H:%M}")} & set(wanted)
            if not broken:
                unread_today = gaps_today
                break
            unread_today.update(gaps_today)
            if attempt + 1 < tries:
                pause(wait)
        if broken:
            failed[key] = broken[0]
            # Retain evidence for this failed day only. A complete reread replaces that day's records.
            for code, items in earlier.get("rows", {}).items():
                for item in items:
                    if code in wanted and item["published_at"][:10] == key:
                        collected.setdefault((code, item["published_at"], item["title"]), item)
            unread_today.update(set(earlier.get("unread_by_day", {}).get(key, earlier.get("unread", []))) & set(wanted))
            last = earlier.get("successful", {}).get(key)
            if last:
                successful[key] = last
        else:
            successful[key] = now.isoformat()
        unread_by_day[key] = sorted(unread_today)
        unread.update(unread_today)
        for (code, _, _), item in sorted(collected.items()):
            rows.setdefault(code, []).append(item)
    return rows, sorted(unread), failed, successful, unread_by_day


def check(reports_dir, watchlist_path, now, fetch, holdings_path=None, broker_dir=None, **options):
    """Write every attempt, including the disclosures retrieved during an incomplete check."""
    now = now.astimezone(JAPAN.timezone)
    today = now.date()
    previous, wanted = stocks(reports_dir, watchlist_path, today, holdings_path, broker_dir)
    earlier = saved_check(reports_dir, today) or {}
    if earlier.get("previous_session") != str(previous):
        earlier = {}
    rows, unread, failed, successful, by_day = read(wanted, previous, now, fetch, earlier=earlier, **options)
    status = "ok" if not failed else "partial" if set(failed) == {str(today)} else "failed"
    result = dict(date=str(today), previous_session=str(previous), checked_at=now.isoformat(), status=status,
                  codes=sorted(wanted), names={c: n for c, (n, _) in wanted.items()},
                  held=sorted(c for c, (_, held) in wanted.items() if held), rows=rows, unread=unread, failed=failed,
                  successful=successful, unread_by_day=by_day)
    publish(path(reports_dir, today), json.dumps(result, ensure_ascii=False, indent=1) + "\n")
    return result


def mark_failed(reports_dir, today, now, reason):
    """Keep already known warnings, but never present a stopped check as a successful refresh."""
    saved = saved_check(reports_dir, today)
    if not saved:
        days = [p.stem for p in sorted(Path(reports_dir).glob("????-??-??.json")) if p.stem < str(today)]
        saved = dict(date=str(today), previous_session=days[-1] if days else None, codes=[], names={}, held=[], rows={}, unread=[])
    saved.update(checked_at=now.isoformat(), status="failed", failed={str(today): reason})
    publish(path(reports_dir, today), json.dumps(saved, ensure_ascii=False, indent=1) + "\n")


def outdated(reports_dir, watchlist_path, today, holdings_path=None, broker_dir=None):
    """Whether today's check is missing, follows an older session, or does not cover every stock watched now."""
    try:
        saved = json.loads(path(reports_dir, today).read_text(encoding="utf-8"))
        previous, wanted = stocks(reports_dir, watchlist_path, today, holdings_path, broker_dir)
    except (OSError, ValueError):
        return True
    held = {code for code, (_, own) in wanted.items() if own}
    return (saved.get("previous_session") != str(previous) or not set(wanted) <= set(saved.get("codes", []))
            or held != set(saved.get("held", [])))


def for_session(reports_dir, day):
    """The newest morning check made after the session ``day`` and before the next one's, or None."""
    found = None
    for p in sorted(Path(reports_dir).glob(f"????-??-??{SUFFIX}")):
        if p.name[:10] > str(day):
            saved = json.loads(p.read_text(encoding="utf-8"))
            if saved.get("previous_session") == str(day):
                found = saved
    return found


def reason_to_wait(saved, code):
    """Why a stock is not to be ordered this morning; None when nothing speaks against it or no check was made."""
    code = code[:4]
    if saved is None or not saved["codes"]:
        return None
    if code in saved["unread"] or code not in saved["codes"]:
        return "開示を確認できず"
    rows = saved["rows"].get(code, [])
    return results_reason(rows, saved["previous_session"]) or ("開示あり" if any(r["hold"] for r in rows) else None)


def evening_rows(report, code, held):
    """The disclosures to read in the evening check: all it found of a held stock; of a watched one only those after
    the close, the ones the next morning's check reads again."""
    close = datetime.combine(date.fromisoformat(report["date"]), CLOSE, JAPAN.timezone)
    rows = [n for p in report.get("positions", []) + (report.get("watchlist") or {}).get("entries", [])
            if p["code"][:4] == code[:4] for n in p.get("disclosures") or []]
    rows = {(n["published_at"], n["title"]): n for n in rows if must_read(n["title"])}
    return [n for _, n in sorted(rows.items()) if held or datetime.fromisoformat(n["published_at"]) >= close]


def held_codes(report):
    return {p["code"][:4] for p in report.get("positions", []) if not p.get("sold_on")}


def reason(checked, report, code):
    """``reason_to_wait`` of the morning's check; before it was made, what the evening check found."""
    if checked is not None:
        return reason_to_wait(checked, code)
    return "開示あり" if evening_rows(report, code, code[:4] in held_codes(report)) else None


def name_of(saved, code):
    name = saved["names"].get(code) or ""
    return name if f"（{code}）" in name else f"{name}（{code}）"


def important(saved):
    """What the user must read, as one comparable text: the disclosures that hold a stock back and the unread rows."""
    if saved is None:
        return None
    rows = sorted((c, r["published_at"], r["title"]) for c, found in saved["rows"].items() for r in found if r["hold"])
    return json.dumps([rows, saved["unread"], saved["status"], saved.get("held", [])], ensure_ascii=False)


def state_path(reports_dir, today):
    return Path(reports_dir) / f"{today}-intraday.json"


def state(reports_dir, today):
    try:
        return json.loads(state_path(reports_dir, today).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(reports_dir, today, value):
    publish(state_path(reports_dir, today), json.dumps(value, ensure_ascii=False) + "\n")


def saved_check(reports_dir, today):
    try:
        return json.loads(path(reports_dir, today).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def intraday(reports_dir, today, read_again):
    """One check during the session: ``read_again()`` runs the check; a file it did not renew, or one without today's
    list, counts as a failed read. The morning's page is what the first check of the session compares with."""
    before, kept = saved_check(reports_dir, today), state(reports_dir, today)
    kept.setdefault("page", important(before))
    read_again()
    after = saved_check(reports_dir, today)
    good = after is not None and after["status"] == "ok" and (before is None or after["checked_at"] != before["checked_at"])
    kept["failed"] = 0 if good else kept.get("failed", 0) + 1
    if good:
        kept["told"] = False
    save_state(reports_dir, today, kept)
    return good


def page_due(reports_dir, today):
    """Whether the page does not show yet what the newest check asks to read."""
    kept, saved = state(reports_dir, today), saved_check(reports_dir, today)
    return "page" in kept and saved is not None and kept["page"] != important(saved)


def page_done(reports_dir, today, shown):
    """The page now shows ``shown`` (``important`` of the check it was made from)."""
    save_state(reports_dir, today, dict(state(reports_dir, today), page=shown))


def page_behind(reports_dir, today):
    """The page is about to be made again: until ``page_done`` it counts as not showing the newest check."""
    save_state(reports_dir, today, dict(state(reports_dir, today), page=None))


def renewal_due(page_text, saved):
    """Whether a check the page still announces (``banner``) has run by now: the page is renewed with its time."""
    if saved is None or saved["status"] != "ok":
        return False
    at = saved["checked_at"][:16].replace("T", " ")
    announced = "".join(x for x in page_text.splitlines() if x.startswith(f"| {NEXT} |"))
    return any(f"{saved['date']} {t}" <= at and f"{saved['date']} {t}" in announced for t in CHECKS)


def failure_alert(reports_dir, today):
    """Told once while the reads of the session keep failing."""
    kept = state(reports_dir, today)
    if kept.get("failed", 0) < FAILED_READS or kept.get("told"):
        return []
    save_state(reports_dir, today, dict(kept, told=True))
    return ["取引時間中のTDnetの確認が続けて失敗しています。注文中・保有中の銘柄の開示を自分で確かめる"]


def alerts(saved, told=None):
    """The notification of a check; ``told`` is the key of the last one told (``[status, rows, unread, held]``).

    Before the open it is the morning's summary. During the session only what is new and must be read, per stock."""
    if told is None or datetime.fromisoformat(saved["checked_at"]).time() < OPEN:
        return ["朝の開示確認：" + summary(saved).replace("**", "")]
    _, rows, unread = told[:3]
    newly_held = set(saved["held"]) - set(told[3]) if len(told) > 3 else set()
    out = []
    for code in saved["codes"]:
        known = {(r["published_at"], r["title"]) for r in rows.get(code, [])}
        new = [r for r in saved["rows"].get(code, []) if r["hold"]
               and (code in newly_held or (r["published_at"], r["title"]) not in known)]
        what = [f"{r['published_at'][11:16]} {r['title']}" for r in sorted(new, key=lambda r: r["published_at"])]
        if code in saved["unread"] and (code in newly_held or code not in unread):
            what.append(UNREAD)
        if what:
            act = f"保有中。{HELD_ACTION}" if code in saved["held"] else WATCHED_ACTION
            out.append(f"新しい開示 {name_of(saved, code)}：{'／'.join(what)}（{act}）")
    return out


def summary(saved):
    """One line for the head of the page and the notification."""
    if saved is None:
        return "確認待ち（取引日の朝7:00と8:40に自動で確認）"
    at = saved["checked_at"][11:16]
    found = [c for c in saved["codes"] if reason_to_wait(saved, c)]
    own = [name_of(saved, c) for c in found if c in saved["held"]]
    left = [name_of(saved, c) for c in found if c not in saved["held"]]
    alerts = []
    if own:
        alerts.append(f"**保有中で開示あり** {'・'.join(own)}（{HELD_ACTION}）")
    if left:
        alerts.append(f"**見送り** {'・'.join(left)}")
    if saved["status"] == "ok":
        text = f"{at}時点で{len(saved['codes'])}銘柄を確認"
        if not left:
            alerts.append("見送りなし")
    elif saved["status"] == "partial":
        text = f"{at}時点で**今朝の開示一覧はまだ読めていない**ので、注文前にTDnetを確かめる"
    else:
        text = f"**未確認**（{at}に読み取り失敗）。TDnetを自分で確かめるまで注文しない"
    return "。".join([text, *alerts])


def banner(checked, report, sessions, codes=(), missing=()):
    """The warning at the head of the page as a table: what to read, the last check and the next ones announced.

    ``checked`` is the morning's check (renewed through the session) or None, when ``report``, the evening check,
    stands in; ``sessions`` are the sessions after the report's day; ``codes`` the stocks watched now, of which those
    added since the check have not been read."""
    def entry(kind, name, rows, action):
        for r in rows:
            title = r["title"].replace("|", "／").replace("[", "［").replace("]", "］").replace("**", "＊＊")
            at = r["published_at"][5:16].replace("-", "/").replace("T", " ")
            out.append(f"| {kind} | **{name}** {at} [{title}](<{r.get('url') or r['original_url']}>)<br>{action} |")

    out, held, read_codes = [], held_codes(report), set(checked["codes"]) if checked is not None else set()
    if checked is not None:
        last, own = checked["checked_at"], set(checked["held"])
        for code in sorted(checked["codes"], key=lambda c: (c not in own, c)):
            rows = [r for r in checked["rows"].get(code, []) if r["hold"]]
            kind, action = ("保有中", HELD_ACTION) if code in own else ("監視中", WATCHED_ACTION)
            entry(kind, name_of(checked, code), sorted(rows, key=lambda r: r["published_at"]), action)
            if code in checked["unread"]:
                out.append(f"| {kind} | **{name_of(checked, code)}** {UNREAD}<br>{action} |")
        if checked["status"] != "ok":
            out.append("| 未確認 | 開示の一覧を" + ("読めませんでした" if checked["status"] == "failed" else "一部読めていません")
                       + "。TDnetを自分で確かめるまで注文しない |")
    else:
        last = (report.get("disclosures_read") or {}).get("until") or report["checked_at"]
        names = {p["code"][:4]: p.get("name") or "" for p in
                 (report.get("watchlist") or {}).get("entries", []) + report.get("positions", [])}
        read_codes = set(names)
        for code in sorted(names, key=lambda c: (c not in held, c)):
            name = names[code] if f"（{code}）" in names[code] else f"{names[code]}（{code}）"
            entry("保有中" if code in held else "監視中", name, evening_rows(report, code, code in held),
                  HELD_ACTION if code in held else WATCHED_ACTION)
        if not report.get("disclosures_read") or any("TDnet" in str(m) for m in report.get("missing") or []):
            out.append("| 未確認 | 夕方の確認で、読めなかった開示があります。TDnetを自分で確かめる |")
    if missing:
        out.append("| 未確認 | 開示の再確認が必要です " + "・".join(sorted(missing)) + "。確認するまで注文しない |")
    if not out:
        added = len({c[:4] for c in codes} - read_codes)
        out = ["| なし | 重要な開示はありません" + (f"（後から追加した監視・保有{added}銘柄は未確認。次の確認で読む）" if added else "") + " |"]
    last = last[:16].replace("T", " ")
    day = date.fromisoformat(report["date"])
    ahead = sessions or [d for d in (day + timedelta(days=k) for k in range(1, 8)) if d.weekday() < 5]
    due = [f"{d} {t}" for d in ahead[:2] for t in CHECKS if f"{d} {t}" > last]
    return [f"## {ALERT}", "", "| 状態 | 内容 |", "| --- | --- |", *out, f"| 最後の確認 | {last} |",
            f"| {NEXT} | {'・'.join(due) or '—'} |", "",
            f"予定を{LATE}分過ぎても「最後の確認」が新しくならないときは、TDnetを自分で確かめてください。良い内容の開示も入ります。", ""]


ACTIONS = [
    "### 開示が出たときの行動", "",
    "| 開示の内容 | 購入済みの銘柄 |", "| --- | --- |",
    "| **悪い**<br>下方修正・減配・赤字・特別損失・増資・不正など | **期限を待たずに売る**。取引時間中は、出してある売り注文を取り消してから成行で売る。引け後は次の寄付きで売る |",
    "| **判断できない**<br>読んでも良し悪しが分からない | **悪い開示と同じ扱いで売る** |",
    "| **良い・影響が小さい**<br>上方修正・増配・役員人事など | そのまま。利益確定・損切り・期限は変えない |", "",
    "まだ買えていない銘柄は、先に買い注文を取り消してから読みます。悪い開示の後は、損切りの値段を飛び越えて安く始まることや、"
    "ストップ安で売れないことがあります。この売り方で損が減るかは検証していません。", ""]


def lines(saved):
    """The page's section, the same heading before and after the check, with what to do about a disclosure."""
    return found_lines(saved) + ACTIONS


def found_lines(saved):
    out = ["## 朝の開示確認", "", f"- **結果** {summary(saved)}",
           "- **範囲** 前営業日の15:30から確認時刻までのTDnetの開示",
           "- **取引時間中** 9:00〜15:30も約15分おきに確認し、決算・業績修正などの開示が新しく出たら、Macに通知してこのページを書き換えます。"
           "何も出なくても、12:00と14:30の確認の後に一番上の確認時刻を新しくします。"
           "Macが止まっている間は確認できません。買い注文は自動では取り消されません", ""]
    if saved is None:
        return out
    for day in sorted(saved.get("failed", {})):
        last = saved.get("successful", {}).get(day)
        out.append(f"- **{day} の一覧を取得できず** 前回の成功 " + (last[:16].replace("T", " ") if last else "不明"))
    rows = [(c, r) for c in saved["codes"] for r in sorted(saved["rows"].get(c, []), key=lambda r: r["published_at"])]
    if not rows and not saved["unread"]:
        return out + (["監視中・保有中の銘柄に開示はありません。", ""] if saved["status"] == "ok" else [""])
    out += ["| 銘柄 | 判断 | 開示 |", "| --- | --- | --- |"]
    for code, r in rows:
        own = f"保有中：{HELD_ACTION}" if code in saved["held"] else \
            f"見送り（{RESULTS}。今日は注文しない）" if results_reason([r], saved["previous_session"]) else "見送り（読むまで注文しない）"
        at = r["published_at"][5:16].replace("-", "/").replace("T", " ")
        title = r["title"].replace("|", "／").replace("[", "［").replace("]", "］")
        out.append(f"| {name_of(saved, code)} | {own if r['hold'] else '参考'} | {at} [{title}](<{r['url']}>) |")
    out += [f"| {name_of(saved, code)} | {f'保有中：{HELD_ACTION}' if code in saved['held'] else '見送り（読むまで注文しない）'} | {UNREAD} |"
            for code in saved["unread"]]
    return out + ["", "「見送り」は題名に決算・業績予想・配当・増資・損失などの言葉があるものです。良い内容のこともあるので、"
                  "読んで問題がなければ自分の判断で注文できます。ただし決算短信が出た銘柄は、内容が良くても次の取引日の1日は注文しません"
                  "（過去約2年、決算の直後に買えた取引は3回に1回が−3%の逆指値にかかり、ふだんの約3倍でした。mini-swing-v11）。", ""]
