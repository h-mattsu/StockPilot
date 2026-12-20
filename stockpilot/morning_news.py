"""The morning check of company disclosures before the open (the user, 2026-12-19: the morning run must always do it).

Every weekday run between 7:00 and 9:00 JST (7:00 and 8:40) reads the TDnet lists from the last session's close to now
for every watched and held stock and writes ``<reports>/<today>-disclosures.json``. A title naming results, a forecast or
dividend change, new shares, a loss or trouble takes the stock out of the day's candidates until the user has read it:
a title does not say whether the news is good, so it is never judged as harmless by itself. Lists that could not be read
are never shown as "no news": the page and the notification then say that the check is not done.
"""

from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from time import sleep

from .company_news import tdnet
from .files import publish
from .market import JAPAN

CLOSE = time(15, 30)
HOLD_WORDS = ("決算", "業績", "予想", "修正", "訂正", "下方", "特別損失", "減損", "損失", "減配", "無配", "配当", "不正", "不適切",
              "不祥事", "調査", "訴訟", "行政処分", "課徴金", "勧告", "募集", "売出", "新株", "第三者割当", "転換社債", "監理", "上場",
              "公開買付", "株式交換", "合併", "買収", "延期", "債務", "債権", "継続企業", "火災", "事故", "漏えい", "不正アクセス", "サイバー",
              "希望退職", "リコール", "回収", "停止", "異動", "お詫び")
SUFFIX = "-disclosures.json"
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


def stocks(reports_dir, watchlist_path, today):
    """``(last checked session before today, {4-digit code: (name, held)})`` from the newest evening check and the watchlist."""
    from . import watchlist as watch

    days = [p.stem for p in sorted(Path(reports_dir).glob("????-??-??.json")) if p.stem < str(today)]
    if not days:
        raise ValueError("前営業日の確認がありません")
    report = json.loads((Path(reports_dir) / f"{days[-1]}.json").read_text(encoding="utf-8"))
    found = {e.code[:4]: (e.name, False) for e in watch.load(watchlist_path)[1] if e.removed_on is None}
    found.update({p["code"][:4]: (p.get("name"), True) for p in report.get("positions", []) if not p.get("sold_on")})
    return date.fromisoformat(days[-1]), found


def read(wanted, previous, now, fetch, tries=3, wait=20, pause=sleep):
    """``(rows by code, codes with a row that could not be read, days whose list could not be read)``."""
    start = datetime.combine(previous, CLOSE, JAPAN.timezone)
    rows, unread, failed = {}, set(), {}
    for k in range((now.date() - previous).days + 1):
        on = previous + timedelta(days=k)
        cutoff = now if on == now.date() else datetime.combine(on, time(23, 59), JAPAN.timezone)
        for attempt in range(tries):
            found, gaps = tdnet(cutoff, fetch)
            of_stock = [g for g in gaps if len(g) > 5 and g[:5].isalnum() and g[5] == " "]  # "72030 08:00 ..."
            broken = [g for g in gaps if g not in of_stock]
            if not broken:
                break
            if attempt + 1 < tries:
                pause(wait)
        if broken:
            failed[str(on)] = broken[0]
        # What came out before the last close was already read by the evening check.
        unread |= {g[:4] for g in of_stock if not (on == previous and g[6:11] < f"{CLOSE:%H:%M}")} & set(wanted)
        for row in found:
            if row["code"][:4] in wanted and row["published_at"] >= start:
                rows.setdefault(row["code"][:4], []).append(
                    dict(title=row["title"], published_at=row["published_at"].isoformat(), url=row["original_url"],
                         hold=must_read(row["title"])))
    return rows, sorted(unread), failed


def check(reports_dir, watchlist_path, now, fetch, **options):
    """Write and return the morning's check. A later failure never replaces a complete earlier check of the same stocks."""
    now = now.astimezone(JAPAN.timezone)
    today = now.date()
    previous, wanted = stocks(reports_dir, watchlist_path, today)
    rows, unread, failed = read(wanted, previous, now, fetch, **options)
    status = "ok" if not failed else "partial" if set(failed) == {str(today)} and today != previous else "failed"
    result = dict(date=str(today), previous_session=str(previous), checked_at=now.isoformat(), status=status,
                  codes=sorted(wanted), names={c: n for c, (n, _) in wanted.items()},
                  held=sorted(c for c, (_, held) in wanted.items() if held), rows=rows, unread=unread, failed=failed)
    target = path(reports_dir, today)
    try:
        earlier = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        earlier = {}
    order = ("failed", "partial", "ok")
    if earlier.get("previous_session") == str(previous) and set(wanted) <= set(earlier.get("codes", [])) \
            and order.index(earlier["status"]) > order.index(status):
        return earlier
    publish(target, json.dumps(result, ensure_ascii=False, indent=1) + "\n")
    return result


def mark_failed(reports_dir, today, now, reason):
    """The check itself did not run: say so on the page and in the notification, unless an earlier one stands."""
    target = path(reports_dir, today)
    if target.exists():
        return
    days = [p.stem for p in sorted(Path(reports_dir).glob("????-??-??.json")) if p.stem < str(today)]
    publish(target, json.dumps(dict(date=str(today), previous_session=days[-1] if days else None, checked_at=now.isoformat(),
                                    status="failed", codes=[], names={}, held=[], rows={}, unread=[],
                                    failed={str(today): reason}), ensure_ascii=False, indent=1) + "\n")


def outdated(reports_dir, watchlist_path, today):
    """Whether today's check is missing, follows an older session, or does not cover every stock watched now."""
    try:
        saved = json.loads(path(reports_dir, today).read_text(encoding="utf-8"))
        previous, wanted = stocks(reports_dir, watchlist_path, today)
    except (OSError, ValueError):
        return True
    return saved.get("previous_session") != str(previous) or not set(wanted) <= set(saved.get("codes", []))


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
    if saved is None or saved["status"] == "failed":
        return None  # the page says at its head that nothing is checked
    if code in saved["unread"] or code not in saved["codes"]:
        return "開示を確認できず"
    rows = saved["rows"].get(code, [])
    return results_reason(rows, saved["previous_session"]) or ("開示あり" if any(r["hold"] for r in rows) else None)


def name_of(saved, code):
    name = saved["names"].get(code) or ""
    return name if f"（{code}）" in name else f"{name}（{code}）"


def summary(saved):
    """One line for the head of the page and the notification."""
    if saved is None:
        return "確認待ち（取引日の朝7:00と8:40に自動で確認）"
    at = saved["checked_at"][11:16]
    if saved["status"] == "failed":
        return f"**未確認**（{at}に読み取り失敗）。TDnetを自分で確かめるまで注文しない"
    held = [name_of(saved, c) for c in saved["codes"] if reason_to_wait(saved, c)]
    text = f"{at}時点で{len(saved['codes'])}銘柄を確認。" + (f"**見送り** {'・'.join(held)}" if held else "見送りなし")
    if saved["status"] == "partial":
        text += "。ただし**今朝の開示一覧はまだ読めていない**ので、注文前にTDnetを確かめる"
    return text


def lines(saved):
    """The page's section, the same heading before and after the check."""
    out = ["## 朝の開示確認", "", f"- **結果** {summary(saved)}",
           "- **範囲** 前営業日の15:30から確認時刻までのTDnetの開示。8:40の確認より後に出た開示は入りません", ""]
    if saved is None or saved["status"] == "failed":
        return out
    rows = [(c, r) for c in saved["codes"] for r in sorted(saved["rows"].get(c, []), key=lambda r: r["published_at"])]
    if not rows and not saved["unread"]:
        return out + ["監視中・保有中の銘柄に開示はありません。", ""]
    out += ["| 銘柄 | 判断 | 開示 |", "| --- | --- | --- |"]
    for code, r in rows:
        own = "保有中：すぐ読む" if code in saved["held"] else \
            f"見送り（{RESULTS}。今日は注文しない）" if results_reason([r], saved["previous_session"]) else "見送り（読むまで注文しない）"
        at = r["published_at"][5:16].replace("-", "/").replace("T", " ")
        title = r["title"].replace("|", "／").replace("[", "［").replace("]", "］")
        out.append(f"| {name_of(saved, code)} | {own if r['hold'] else '参考'} | {at} [{title}](<{r['url']}>) |")
    out += [f"| {name_of(saved, code)} | 見送り（読むまで注文しない） | 更新・削除された開示があり、内容を確認できない |"
            for code in saved["unread"]]
    return out + ["", "「見送り」は題名に決算・業績予想・配当・増資・損失などの言葉があるものです。良い内容のこともあるので、"
                  "読んで問題がなければ自分の判断で注文できます。ただし決算短信が出た銘柄は、内容が良くても次の取引日の1日は注文しません"
                  "（過去約2年、決算の直後に買えた取引は3回に1回が−3%の逆指値にかかり、ふだんの約3倍でした。mini-swing-v11）。", ""]
