"""Daily unattended recording, run inside the dev container (see scripts/launchd/README.md).

1. Skip when no session's 17:00 JST data cut has passed since the last run.
2. ``forward prepare`` and ``forward context`` (scheduled market events) for the latest ready session, in every
   forward ledger root (v1 and v2).
3. ``screen-ledger record`` + ``verify`` for every ready session not recorded yet (latest 5).
4. ``swing-ledger record`` for every ready session from 2026-12-01 not recorded yet (latest 5, oldest first).
   Before the open of a session day (07:00-09:00 JST) ``us-drop record`` freezes the day's file of the US-drop
   ledger (``records/us-drop-ledger``, idea 1 of docs/analysis/second-screen), with or without a signal.
   In the same hours ``regime-page --publish`` writes the morning's market type (regime-map-v1) and the marks of the
   watched stocks into a tab of the watchlist doc (``stockpilot/regime_today.py``); outside the ledgers.
5. For the latest session without a decision, run Claude Code headless (``claude -p``) to gather news and write
   ``news.json`` and ``ai.json``, then ``forward commit`` (see ``stockpilot/agent_run.py``). Other roots with the
   same input reuse those two files. From 21:00 a day the agent could not finish is fixed without AI views.
6. Commit only the files this script wrote to the separate records repository (``records/``; the forward ledgers
   under ``docs/`` are symlinks into it), then push it when it has an ``origin`` (``STOCKPILOT_GITHUB_TOKEN`` in
   ``.env`` when VS Code's credential bridge is not attached). A failed push is retried by the next run. The code
   repository gets no daily commits.
7. When the user keeps a holdings file (``data/holdings/holdings.json``, personal, not in git), ``holdings top20``
   saves the evening's candidate screen (the automatic top 20 and the next open's picks), then ``holdings check``
   for the latest ready session writes ``data/holdings/reports/<date>.md``. It is outside the ledgers: a failure
   is logged and retried by the next run, and never changes the exit code. ``run-daily.sh`` then shows what needs
   action (``holdings alerts``) as a macOS notification. Before the open of a session day (07:00-09:00 JST),
   ``holdings preopen`` writes last night's US session next to the evening's actions, once a day, for the same
   notification. Every weekday run in those hours first reads the TDnet disclosures of the watched and held stocks
   since the last close (``holdings disclosures``), before the key, ledger and calendar steps that can stop a run.
   After the check, ``watch-page`` writes the watchlist in buying order with limit prices (``data/watch``) and, when
   ``data/watch/doc.json`` names the user's doc, copies it there with a headless ``claude -p`` that may only read
   that folder and use the Claude Docs tools (``stockpilot/watch_publish.py``). ``trades`` sums up the broker CSV
   files the user puts in ``data/`` on every run. Both are outside the ledgers: a failure is only logged.
8. About once a week (``SCORE_EVERY`` sessions after the last one) score every ledger again and commit the
   scorecards. They are interim figures computed from the fixed files: a failure is logged and retried by the next
   run, and never changes the exit code.

``--intraday`` (launchd, about every 15 minutes from 9:00 to 15:30 on weekdays) only reads the TDnet disclosures of the
watched and held stocks again, and ``--intraday-page`` copies the page into the user's doc when one that must be read
came out. The two are separate so that the notification does not wait for the page. Neither touches the ledgers.
``--intraday-page`` then writes the tab of the price now against the page's limits (``live-prices``, Yahoo, about 20
minutes late) and copies it into the doc, about every 15 minutes in the session (the user, 2026-12-23).

Only one run works at a time (a lock in the records repository's git folder, shared by every checkout); a second
one started meanwhile exits at once. A fixed ledger file that git already holds and that was changed, deleted or
renamed stops the run before anything is written or committed. Every run then removes temporary files of a killed
write and collects ledger files that an earlier run saved but did not commit: input and context on their own
checks; a decision sealed (or sealed now, if the open has not passed) and meeting every rule of
``forward.check_day``; a screen ranking only when it replays; a swing file only with every field and its bars' hash.
A decision that could not be sealed before the open moves out of the ledger and the day stays unconfirmed. News and
AI files of a day without a decision are left for its commit. No new judgment is made after the next session's
open, but files already fixed are still committed and pushed (scoring tells such late records apart by git time).

Exit code 0 when there was nothing to do or everything succeeded, 1 when a step failed (retried by the next run).
"""

import base64
from datetime import date, datetime, time, timedelta
import fcntl
import json
import os
from pathlib import Path
import shutil
import tempfile
import subprocess
import sys

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from stockpilot import forward  # noqa: E402
from stockpilot.agent_run import agent_judgment, share_judgment  # noqa: E402
from stockpilot.files import leftovers  # noqa: E402
from stockpilot.jquants import JQuantsMarketData  # noqa: E402
from stockpilot.market import JAPAN  # noqa: E402
from stockpilot.screen_ledger import due_days  # noqa: E402
from stockpilot.swing_ledger import START as SWING_START, check_saved as check_swing  # noqa: E402
from stockpilot.watch_publish import publish as publish_watch_page  # noqa: E402

SESSION_OPEN = time(9, 0)
CLOSE_PICKS_FROM = time(14, 0)  # the close-buy tab is read only near the close (the user, 2026-12-26)
INTRADAY_END = time(15, 45)
FORWARD_ROOTS = ["docs/forward", "docs/forward-v2"]  # the first one's agent run is shared with the rest
RECORDS = REPO / "records"
SCREEN = RECORDS / "screen-ledger"
SWING = RECORDS / "swing-ledger"
US_DROP = "us-drop-ledger"  # folder in records/: idea 1 of docs/analysis/second-screen, frozen before each open
SUPPLY_LAG = 2  # sessions: short reports come out at 18:00 on the day, margin balances at 16:30 the next session
SUPPLY_SPAN = 10  # sessions looked back, so a missed run is filled in
HOLDINGS = REPO / "data" / "holdings"
WATCH = REPO / "data" / "watch"
SCORE_EVERY = 5  # sessions between scorings
SCORECARDS = [  # (folder in records/, key of the last session scored, command)
    ("screen-ledger", "scored_through", ("screen-ledger", "score")),
    ("swing-ledger", "data_through", ("swing-ledger", "score")),
    ("forward", "scored_through", ("forward", "score", "--root", "docs/forward")),
    ("forward-v2", "scored_through", ("forward", "score", "--root", "docs/forward-v2")),
    ("plan-test", "prices_through", ("plan-test", "forward")),
    ("mini-swing-f1", "data_through", ("mini-swing", "--version", "f1", "--out", "records/mini-swing-f1")),
    ("us-drop-ledger", "data_through", ("us-drop", "score"))]


def log(message):
    print(f"{datetime.now(JAPAN.timezone):%Y-%m-%d %H:%M:%S} {message}", flush=True)


def cli(*args):
    run = subprocess.run([sys.executable, "-m", "stockpilot", *args], cwd=REPO, capture_output=True, text=True)
    log(f"$ stockpilot {' '.join(args)} -> {run.returncode}\n{(run.stdout + run.stderr).strip()[:2000]}")
    return run.returncode == 0


def check_top20(latest):
    """The evening's automatic top 20 for the holdings check (the candidate screen, run once per session)."""
    if latest is None or not (HOLDINGS / "holdings.json").exists():
        return
    if (HOLDINGS / "reports" / f"{latest}-top20.json").exists() or (HOLDINGS / "reports" / f"{latest}.json").exists():
        return
    cli("holdings", "top20", "--date", str(latest))


def check_holdings(latest):
    """Run the personal holdings check once per session; never part of the ledger's success."""
    if latest is None or not (HOLDINGS / "holdings.json").exists():
        return
    if (HOLDINGS / "reports" / f"{latest}.json").exists():
        return
    failed = HOLDINGS / "reports" / "check-failed"  # read by ``holdings alerts``
    if cli("holdings", "check", "--date", str(latest)):
        failed.unlink(missing_ok=True)
    else:
        failed.parent.mkdir(parents=True, exist_ok=True)
        failed.write_text(str(latest), encoding="utf-8")


def check_preopen(now, sessions):
    """Before the open of a session day (07:00-09:00 JST): last night's US session for the morning, once a day."""
    if now.date() not in sessions or not (time(7) <= now.time() < SESSION_OPEN):
        return
    if not (HOLDINGS / "holdings.json").exists() or (HOLDINGS / "reports" / f"{now.date()}-preopen.json").exists():
        return
    cli("holdings", "preopen", "--date", str(now.date()))


def check_us_drop(now, sessions, status):
    """Before the open of a session day (07:00-09:00 JST): freeze the day's file of the US-drop ledger, with or
    without a signal (``stockpilot.us_drop_ledger``). Returns the file to commit: written now, or written by a run
    that stopped before its commit (only while the open has not passed). It waits for last night's US close until
    08:30 and then uses the latest one known."""
    path = RECORDS / US_DROP / f"{now.date()}.json"
    if now.date() not in sessions or not (time(7) <= now.time() < SESSION_OPEN):
        return []
    if path.exists():
        return [path] if path.resolve() in status else []
    if cli("us-drop", "record", "--date", str(now.date())) and path.exists():
        return [path]
    return []


def check_regime_page(now, sessions):
    """Before the open of a session day (07:00-09:00 JST): the tab of the morning's market type in the watchlist doc
    (``regime-page --publish``), at every morning run so that a value missing at 07:00 is filled in at 08:40; the
    copy is skipped when the page did not change. Outside the ledgers: a failure is only logged."""
    if now.date() not in sessions or not (time(7) <= now.time() < SESSION_OPEN):
        return
    if not (WATCH / "doc.json").exists():
        return
    cli("regime-page", "--date", str(now.date()), "--publish")


def stock_inputs():
    return [HOLDINGS / "watchlist.json", HOLDINGS / "holdings.json", *HOLDINGS.parent.glob("stockorder(JP)_*.csv")]


def changed_orders(page):
    stamp = page.stat().st_mtime_ns
    return any(p.exists() and p.stat().st_mtime_ns > stamp for p in [*stock_inputs(), HOLDINGS / "funds.json"])


def refresh_disclosures(now):
    from stockpilot import morning_news

    reports = HOLDINGS / "reports"
    before = morning_news.path(reports, now.date())
    stamp = before.stat().st_mtime_ns if before.exists() else None
    if not cli("holdings", "disclosures") and (before.stat().st_mtime_ns if before.exists() else None) == stamp:
        morning_news.mark_failed(reports, now.date(), now, "確認の処理が途中で止まった")


def check_disclosures(now, only_outdated=False):
    """Every weekday run between 07:00 and 09:00 JST: the disclosures of the watched and held stocks since the last
    close. The user requires it every morning, so it needs neither the market data key nor the ledgers, is read again by
    each run of the morning, and a check that did not finish is written down as not done. ``only_outdated``: only when
    the last one follows an older session or misses a stock (a late evening check or a list filled this morning)."""
    if now.weekday() > 4 or not (time(7) <= now.time() < SESSION_OPEN) or not any(p.exists() for p in stock_inputs()):
        return
    from stockpilot import morning_news

    reports = HOLDINGS / "reports"
    if only_outdated and not morning_news.outdated(reports, HOLDINGS / "watchlist.json", now.date(), broker_dir=HOLDINGS.parent):
        return
    refresh_disclosures(now)


def in_session(now):
    """A weekday between the open and shortly after the close (the 15:30 run starts a moment late)."""
    return now.weekday() <= 4 and SESSION_OPEN <= now.time() < INTRADAY_END


def intraday_check(now):
    """The disclosures again during the session; a failed read is counted and told, never an error of the run."""
    from stockpilot import morning_news

    if in_session(now) and any(p.exists() for p in stock_inputs()):
        morning_news.intraday(HOLDINGS / "reports", now.date(), lambda: refresh_disclosures(now))


def intraday_page(now):
    """The page again when a disclosure that must be read is not on it yet, and after the checks it announces (noon and
    14:30) so that it shows the time of the last one; a failure is retried by the next run."""
    from stockpilot import morning_news

    reports, today = HOLDINGS / "reports", now.date()
    saved = morning_news.saved_check(reports, today)
    if not in_session(now) or saved is None or not saved["previous_session"]:
        return
    previous = saved["previous_session"]
    page = WATCH / f"{previous}-doc.md"
    if not page.exists() or not (changed_orders(page) or morning_news.page_due(reports, today)
                                 or morning_news.renewal_due(page.read_text(encoding="utf-8"), saved)):
        return
    morning_news.page_behind(reports, today)
    if cli("watch-page", "--date", previous) and (not (WATCH / "doc.json").exists()
                                                  or publish_watch_page(REPO, previous, log)):
        morning_news.page_done(reports, today, morning_news.important(saved))


def check_trades():
    """The user's own trades from the broker CSV files in data/ (``trades``), every run: files arrive any time."""
    if any((REPO / "data").glob("stockorder(JP)_*.csv")):
        cli("trades")


def check_long_record(latest):
    """Once a month (the first evening run of a month), the tab of the long-term record against the TOPIX ETF
    (``long-record report --publish``, the user, 2026-12-24), when the doc has the tab. Only logged on failure."""
    config, mark = WATCH / "doc.json", WATCH / "published-long.json"
    if not (latest and config.exists() and "long_node" in json.loads(config.read_text())):
        return
    try:
        last = json.loads(mark.read_text()).get("day", "")
    except (OSError, ValueError):
        last = ""
    if last[:7] < str(latest)[:7]:
        cli("long-record", "report", "--date", str(latest), "--publish")


def check_etf_plan(latest):
    """Every evening run, the tab of the ETF plan (``etf-plan report --publish``, the user, 2026-12-24) at the
    session's close, when the plan and the doc's tab exist; copied only when the page changed. Logged on failure."""
    config = WATCH / "doc.json"
    if not (latest and (REPO / "data" / "etf" / "plan.json").exists() and config.exists()
            and "etf_node" in json.loads(config.read_text())):
        return
    cli("etf-plan", "report", "--date", str(latest), "--publish")


def check_watch_page(latest):
    """The watchlist page from the evening check, made once (again when the watchlist changed) and copied into the
    user's doc (``watch_publish``). The first time for a session it also drops ended entries and fills the list to
    its size with the day's choice (``watch_fill``). It waits for the swing ledger of the session, whose recording
    refreshes the cached daily bars the page and the fill read, and is made again when the next session's morning check
    (last night's US session, company disclosures) arrives. Outside the ledgers: a failure is logged and retried
    by the next run."""
    report = HOLDINGS / "reports" / f"{latest}.json"
    if latest is None or not report.exists() or not (SWING / f"{latest}.json").exists():
        return
    page = WATCH / f"{latest}-doc.md"
    # Last night's US session arrives with the morning check of the next session: the page is made again with it.
    # So do the user's own changes: a purchase or sale, the buying power, a new order CSV (they change the order plan).
    newer = [p for kind in ("preopen", "disclosures") for p in (HOLDINGS / "reports").glob(f"????-??-??-{kind}.json")
             if p.name[:10] > str(latest)]
    stale = not page.exists() or changed_orders(page) or any(p.stat().st_mtime_ns > page.stat().st_mtime_ns for p in newer)
    fill = ("--fill",) if not page.exists() and (HOLDINGS / "reports" / f"{latest}-top20.json").exists() else ()
    if stale and not cli("watch-page", "--date", str(latest), *fill):
        return
    check_disclosures(datetime.now(JAPAN.timezone), only_outdated=True)
    if any(p.stat().st_mtime > page.stat().st_mtime for p in (HOLDINGS / "reports").glob("????-??-??-disclosures.json")
           if page.exists() and p.name[:10] > str(latest)) and not cli("watch-page", "--date", str(latest)):
        return
    if (WATCH / "doc.json").exists():
        publish_watch_page(REPO, latest, log)


def scoring_due(folder, key, ready):
    """Whether ``SCORE_EVERY`` sessions have passed since the scorecard in ``records/<folder>`` was computed."""
    path = RECORDS / folder / "scorecard.json"
    try:
        last = date.fromisoformat(json.loads(path.read_text(encoding="utf-8"))[key])
    except (OSError, ValueError, KeyError, TypeError):
        return True
    return sum(d > last for d in ready) >= SCORE_EVERY


def update_scorecards(ready):
    """Score the ledgers whose scorecard is old, and commit only the scorecards and their market data."""
    done = []
    for folder, key, command in SCORECARDS:
        if scoring_due(folder, key, ready):
            dated = () if command[0] in ("plan-test", "mini-swing") else ("--date", str(ready[-1]))
            if cli(*command, *dated):
                done.append(folder)
    base = RECORDS.resolve()
    files = [p for p in records_status() for f in done
             if p == base / f / "scorecard.json" or p.parent == base / f / "scores"]
    return commit(files, [f"採点 {ready[-1]}"]) if files else True


def supply_window(sessions, lag=SUPPLY_LAG, span=SUPPLY_SPAN):
    """Sessions whose supply rows are surely published: never the last ``lag`` sessions, whose files would be saved
    empty and never fetched again."""
    settled = sorted(sessions)[:-lag] if lag else sorted(sessions)
    return (settled[-span], settled[-1]) if len(settled) >= span else (settled[0], settled[-1]) if settled else None


def update_supply_cache():
    """Margin, short-selling and earnings rows of every issue for later replays (data/supply, outside git).

    Not part of any ledger, so a failure (for example after leaving the Standard plan) is logged and ignored."""
    path = REPO / "data/swing/sessions.json"
    if not path.exists():
        return
    window = supply_window([datetime.fromisoformat(d).date() for d in json.loads(path.read_text())])
    if window:
        cli("supply-data", "--start", str(window[0]), "--end", str(window[1]))


def git(*args):
    return subprocess.run(["git", *args], cwd=RECORDS, capture_output=True, text=True)


def commit(paths, days, checked=None):
    """Commit ``paths`` with exactly the bytes that were checked.

    ``checked`` ({resolved path: bytes}) holds what the checks read; other paths (written by this run) are read
    once here. The commit is built from those bytes in a separate index (hash-object, update-index, write-tree,
    commit-tree) and the branch is moved only if it is still at the commit the run started from, so a file changed
    after its check is never what gets committed: it shows up as a change on disk, which stops the next run
    (``tampered``) until a person looks."""
    checked = {Path(p).resolve(): data for p, data in (checked or {}).items()}
    base = RECORDS.resolve()
    contents = {}
    for path in paths:
        path = Path(path).resolve()
        if path in checked:
            contents[str(path.relative_to(base))] = checked[path]
        elif path.exists():
            contents[str(path.relative_to(base))] = path.read_bytes()
    if not contents:
        return True
    if git("symbolic-ref", "-q", "HEAD").returncode:
        log("detached HEAD: コミットせずにファイルだけ残します")
        return False
    head = git("rev-parse", "--verify", "HEAD").stdout.strip()
    with tempfile.TemporaryDirectory() as scratch:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(scratch) / "index"))
        run = lambda *args, data=None: subprocess.run(["git", *args], cwd=RECORDS, capture_output=True, env=env,
                                                      input=data)
        steps = [run("read-tree", head)]
        for rel, data in sorted(contents.items()):
            blob = run("hash-object", "-w", "--stdin", data=data)
            steps += [blob, run("update-index", "--add", "--cacheinfo",
                                f"100644,{blob.stdout.decode().strip()},{rel}")]
        tree = run("write-tree")
        message = f"日次記録 {', '.join(days)}（自動）".encode()
        made = run("commit-tree", tree.stdout.decode().strip(), "-p", head, data=message) if tree.returncode == 0 else tree
        failed = [r for r in [*steps, tree, made] if r.returncode]
        if failed:
            log(f"git commit -> 失敗 {failed[0].stderr.decode().strip()[:300]}")
            return False
    new = made.stdout.decode().strip()
    moved = git("update-ref", "-m", "daily record", "HEAD", new, head)  # only if HEAD has not moved meanwhile
    log(f"git commit -> {moved.returncode} {new[:7]} {', '.join(sorted(contents))[:400]}")
    if moved.returncode:
        return False
    git("reset", "-q", "--", *contents)  # the index of these paths follows the new commit
    return True


def records_status():
    """``{path: XY}`` for every changed path in the records repository (git status --porcelain -z, v1).

    A rename or copy is followed by its source path without a status; both are reported. Raises RuntimeError when
    git fails, so a broken repository is never taken as "nothing to do"."""
    run = git("status", "--porcelain=v1", "--untracked-files=all", "-z")
    if run.returncode:
        raise RuntimeError(f"git status に失敗しました: {(run.stdout + run.stderr).strip()[:300]}")
    base = RECORDS.resolve()
    entries, out, i = run.stdout.split("\0"), {}, 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        code = entry[:2]
        out[base / entry[3:]] = code
        if "R" in code or "C" in code:
            out[base / entries[i]] = code
            i += 1
    return out


def uncommitted():
    return set(records_status())


def is_day(name):
    try:
        date.fromisoformat(name)
        return True
    except ValueError:
        return False


def ledger_folders():
    """(forward root, resolved ledger folder) pairs, plus the resolved screen and swing folders."""
    return [(root, (REPO / root / "ledger").resolve()) for root in FORWARD_ROOTS], SCREEN.resolve(), SWING.resolve()


def protected(path):
    """A fixed day file: forward ledger files, screen rankings, swing signals and US-drop days (not scorecards)."""
    forward_ledgers, screen, swing = ledger_folders()
    if any(path.parent.parent == ledger for _, ledger in forward_ledgers):
        return is_day(path.parent.name) and path.suffix == ".json"
    folders = (screen, swing, (RECORDS / US_DROP).resolve())
    return path.parent in folders and is_day(path.stem) and path.suffix == ".json"


def tampered(status):
    """Fixed files that git already holds and that were changed, deleted or renamed on disk. New files (untracked,
    or staged by a run stopped between ``git add`` and ``git commit``) are not tampering."""
    return sorted(str(p.relative_to(RECORDS.resolve())) + f" ({code.strip()})" for p, code in status.items()
                  if protected(p) and code not in ("??", "A "))


def remove_leftovers():
    forward_ledgers, screen, swing = ledger_folders()
    folders = [f for _, ledger in forward_ledgers if ledger.exists() for f in ledger.iterdir() if f.is_dir()]
    for folder in folders + [screen, swing]:
        for path in leftovers(folder):
            log(f"書きかけの一時ファイルを消します: {path.name}")
            path.unlink()


def recover(sessions, now, source=None):
    """Ledger files an earlier run saved but did not commit, checked before they are committed.

    - input.json / context.json: each on its own (date, hashes, pairing).
    - decision.json: sealed before the open if a stopped run did not seal it; when the open has passed, the
      unsealed day stays unconfirmed and its decision, news and AI files move to ``data/agent-rejected/``.
      A sealed day is committed only when every rule holds (``forward.check_day``).
    - screen rankings must replay; swing files must have every field and the hash of their bars.
    - an unsealed decision is rebuilt from its files with ``source`` and must match before it is sealed; a sealed
      day of another root must be ``match`` against the first root's day (forward.shared_state).
    Returns (files, days, ok, checked): ``checked`` holds the bytes each file had during its checks (read before
    and again after them; a file that changed meanwhile fails), and ``commit`` commits exactly those bytes.
    ``ok`` is False when a saved file failed its check (it is left uncommitted)."""
    status = records_status()
    stray = {p for p, code in status.items() if code in ("??", "A ")}
    files, days, ok, checked = [], set(), True, {}

    def stable_bytes(paths, before):
        """The bytes of ``paths`` after the checks; a file that existed before them must not have changed."""
        after = {p: p.read_bytes() for p in paths}
        changed = [p.name for p in paths if p in before and before[p] != after[p]]
        if changed:
            raise ValueError(f"検査の途中で書き換えられました: {', '.join(changed)}")
        return after
    forward_ledgers, screen, swing = ledger_folders()
    clock = lambda: datetime.now(JAPAN.timezone)
    for root, ledger in forward_ledgers:
        folders = sorted({p.parent for p in stray if p.parent.parent == ledger and is_day(p.parent.name)})
        for folder in folders:
            day = date.fromisoformat(folder.name)
            later = [s for s in sessions if s > day]
            before = {p: p.read_bytes() for p in folder.glob("*.json")}
            try:
                forward.check_prepared(REPO / root, day)
                names = ["input.json", "context.json"]
                if (folder / "decision.json").exists():
                    if not later:
                        raise ValueError(f"{day} の翌営業日がカレンダーにありません")
                    deadline = forward.deadline_of(later[0])
                    if not (folder / "seal.json").exists() and not forward.is_legacy(forward.load_day(REPO / root, day), day):
                        if now < deadline:
                            forward.seal_pending(REPO / root, day, clock, later[0], source)
                            stray.add((folder / "seal.json").resolve())  # new since the status was read
                            log(f"{root} の {day} の判断を封印しました（前回の実行が封印前に止まっていた）")
                        else:
                            target = REPO / "data/agent-rejected" / f"{day}-unsealed-{root.replace('/', '-')}"
                            target.mkdir(parents=True, exist_ok=True)
                            for name in ("decision.json", "news.json", "ai.json"):
                                if folder / name in stray:
                                    shutil.move(str(folder / name), target / name)
                            log(f"{root} の {day} は寄付きまでに封印できなかったため未確定とし、"
                                f"{target.relative_to(REPO)} に移しました")
                            names = ["input.json", "context.json"]
                            raise StopIteration
                    state = forward.check_day(REPO / root, day, later[0])
                    if state["status"] != "confirmed":
                        raise ValueError(state["reason"])
                    if root != FORWARD_ROOTS[0]:
                        shared, detail = forward.shared_state(REPO / FORWARD_ROOTS[0], REPO / root, day)
                        if shared != "match":
                            raise ValueError(f"{FORWARD_ROOTS[0]} と同じ判断だと確かめられません: {shared} {detail}")
                    names = [f"{n}.json" for n in forward.DAY_FILES]
            except StopIteration:
                pass
            except (ValueError, KeyError, TypeError, AttributeError) as err:  # cut short, malformed or changed
                log(f"{root} の {day} は保存済みですが検査に通りません。コミットしません: {err}")
                ok = False
                continue
            found = [folder / n for n in names if folder / n in stray and (folder / n).exists()]
            try:
                kept = stable_bytes(found, before)
            except ValueError as err:
                log(f"{root} の {day} はコミットしません: {err}")
                ok = False
                continue
            if found:
                log(f"{root} の {day} の未コミットのファイルを回収します: {', '.join(p.name for p in found)}")
                files += found
                checked.update(kept)
                days.add(str(day))
    for folder, check in ((screen, "screen"), (swing, "swing")):
        for path in sorted(p for p in stray if p.parent == folder and p.suffix == ".json" and is_day(p.stem)):
            before = {path: path.read_bytes()}
            if check == "screen":
                good = cli("screen-ledger", "verify", "--date", path.stem)
            else:
                try:
                    check_swing(path, REPO / "data/swing")
                    good = True
                except (ValueError, KeyError, TypeError) as err:
                    log(str(err))
                    good = False
            try:
                kept = stable_bytes([path], before) if good else {}
            except ValueError as err:
                log(str(err))
                good = False
            if good:
                log(f"未コミットの {path.relative_to(RECORDS.resolve())} を回収します")
                files.append(path)
                checked.update(kept)
                days.add(path.stem)
            else:
                log(f"{path.relative_to(RECORDS.resolve())} は検査に通らないため、コミットしません")
                ok = False
    return files, days, ok, checked


def single_run(path=None):
    """An exclusive lock held for the whole run, or None when another run holds it.

    It lives in the records repository's git folder, so every checkout that writes the same ledgers shares it."""
    path = path or RECORDS / ".git" / "stockpilot-daily-record.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


COMPOSE_SET = {"CLAUDE_CONFIG_DIR", "DATABASE_URL"}  # set for the container in .devcontainer/compose.yaml


def load_env_file(path=None):
    """Use .env as it is now. The container's environment is a copy taken when it was created, and docker exec
    does not reread the file, so a key added or replaced later (a renewed API key) wins over the old copy.
    Names that compose.yaml sets for the container keep the container's value, as they do in compose."""
    path = path or REPO / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().partition("=")
        name = name.strip()
        if sep and not name.startswith("#") and value.strip() and name not in COMPOSE_SET:
            os.environ[name] = value.strip().strip('"').strip("'")


def push():
    """Push the records branch so the fixed ledger has a third-party timestamp."""
    if git("remote", "get-url", "origin").returncode:
        log("records にリモートがないため、プッシュしません")
        return True
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    token = os.environ.get("STOCKPILOT_GITHUB_TOKEN", "").strip()
    if token:  # passed in the environment, not on the command line
        header = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                   GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {header}",
                   GIT_CONFIG_KEY_1="credential.helper", GIT_CONFIG_VALUE_1="")
    try:
        done = subprocess.run(["git", "push", "-u", "origin", "HEAD"], cwd=RECORDS, env=env, capture_output=True,
                              text=True, timeout=120)
    except subprocess.TimeoutExpired:
        log("git push が120秒で終わりませんでした")
        return False
    log(f"git push -> {done.returncode} {(done.stdout + done.stderr).strip()[-500:]}")
    return done.returncode == 0


def unpushed():
    if git("remote", "get-url", "origin").returncode:
        return False
    ahead = git("rev-list", "--count", "@{upstream}..HEAD")
    if ahead.returncode:  # no upstream yet: the first push sets it
        return True
    return ahead.stdout.strip() not in ("", "0")


def live_prices_tab(now):
    """The tab of the price now against the page's limit (``live-prices --publish``, the user, 2026-12-23), at every
    run of ``--intraday-page`` in the session, after the page. Outside the ledgers: a failure is only logged."""
    if in_session(now) and (WATCH / "doc.json").exists() and "live_node" in json.loads((WATCH / "doc.json").read_text()):
        cli("live-prices", "--date", str(now.date()), "--publish")


def close_picks_tab(now):
    """The tab of the stocks to buy at the close by the user's way (``close-picks --publish``, the user, 2026-12-24),
    from 14:00 only: the user decides at 14:45-15:00, so earlier tables were not read (the user, 2026-12-26).
    Outside the ledgers: a failure is only logged."""
    if in_session(now) and now.time() >= CLOSE_PICKS_FROM and (WATCH / "doc.json").exists() and "close_node" in json.loads((WATCH / "doc.json").read_text()):
        cli("close-picks", "--date", str(now.date()), "--publish")


def intraday_pages(now):
    intraday_page(now)
    live_prices_tab(now)
    close_picks_tab(now)


INTRADAY = {"--intraday": intraday_check, "--intraday-page": intraday_pages}


def main(args=()):
    load_env_file()
    if not (RECORDS / ".git").exists():
        log(f"{RECORDS} が git リポジトリではありません（records/README.md を参照）")
        return 1
    lock = single_run()
    if lock is None:
        log("別の日次記録が実行中のため、何もせずに終わります")
        return 0
    with lock:
        if args:
            INTRADAY[args[0]](datetime.now(JAPAN.timezone))
            return 0
        return record()


def record():
    check_disclosures(datetime.now(JAPAN.timezone))  # before anything that can stop the run
    key = os.environ.get("JQUANTS_API_KEY", "").strip()
    if not key:
        log("JQUANTS_API_KEY がありません")
        return 1
    now = datetime.now(JAPAN.timezone)
    try:
        changed = tampered(records_status())
    except RuntimeError as err:
        log(str(err))
        return 1
    if changed:
        log("記録済みの台帳ファイルが書き換え・削除されています。自動コミットを止めます（人が確認する）: "
            + ", ".join(changed))
        return 1
    remove_leftovers()
    market = JQuantsMarketData(key, retry_rate_limits=True)
    calendar = market.calendar(now.date() - timedelta(days=40), now.date() + timedelta(days=14))
    sessions = sorted(d for d, trading in calendar.items() if trading)
    recovered, recovered_days, ok, checked = recover(sessions, now, market)
    calendar_sessions = sessions
    sessions = [d for d in sessions if d <= now.date()]
    recorded = {p.stem for p in SCREEN.glob("????-??-??.json")}
    pending = due_days(sessions, {d for d in sessions if str(d) in recorded}, now)
    ready = [d for d in sessions if now >= JAPAN.available_from(d)]
    latest = max(ready) if ready else None
    # After the next session's open the day can no longer be decided, so its forward files are left alone.
    expired = latest and any(s > latest and now >= datetime.combine(s, SESSION_OPEN, JAPAN.timezone)
                             for s in sessions)
    if expired:
        log(f"{latest} は翌営業日の寄付きを過ぎたため、前向き台帳は記録しません")
    folders = {root: REPO / root / "ledger" / str(latest) for root in FORWARD_ROOTS} if latest and not expired else {}
    # The calendar is only useful before the day's decision is committed.
    forward_due = [r for r, f in folders.items() if not (f / "input.json").exists()]
    context_due = [r for r, f in folders.items() if not (f / "context.json").exists()
                   and not (f / "decision.json").exists()]
    decision_due = [r for r, f in folders.items() if not (f / "decision.json").exists()]
    swing_due = [d for d in sorted(ready) if d >= SWING_START and not (SWING / f"{d}.json").exists()][-5:]
    check_top20(latest)
    check_holdings(latest)
    check_trades()
    check_long_record(latest)
    check_etf_plan(latest)
    check_preopen(now, calendar_sessions)
    us_drop = check_us_drop(now, calendar_sessions, records_status())
    check_regime_page(now, calendar_sessions)
    if now.time() < SESSION_OPEN:  # the morning's page must not wait for the ledgers and the AI views
        check_watch_page(latest)
    if not (pending or forward_due or context_due or swing_due or decision_due or recovered or us_drop):
        check_watch_page(latest)
        log("記録済み。することはありません")
        return 0 if ok and (not unpushed() or push()) else 1
    written, days = list(recovered) + us_drop, set(recovered_days) | ({str(now.date())} if us_drop else set())
    for root, folder in folders.items():
        if root in forward_due:
            if cli("forward", "prepare", "--root", root, "--date", str(latest)):
                written.append(folder / "input.json")
                days.add(str(latest))
            else:
                ok = False
        if root in context_due and (folder / "input.json").exists():
            if cli("forward", "context", "--root", root, "--date", str(latest)):
                written.append(folder / "context.json")
                days.add(str(latest))
            else:
                ok = False
    for day in pending:
        if cli("screen-ledger", "record", "--date", str(day)) and cli("screen-ledger", "verify", "--date", str(day)):
            written.append(SCREEN / f"{day}.json")
            days.add(str(day))
        else:
            ok = False
    for day in swing_due:
        if cli("swing-ledger", "record", "--date", str(day)):
            written.append(SWING / f"{day}.json")
            days.add(str(day))
        else:
            ok = False
    if swing_due:
        update_supply_cache()
    check_watch_page(latest)
    primary = FORWARD_ROOTS[0]
    for root in decision_due:
        folder = folders[root]
        if not ((folder / "input.json").exists() and (folder / "context.json").exists()):
            continue
        if root == primary:
            done, files = agent_judgment(REPO, latest, key, log, root=root)
        else:
            following = [s for s in calendar_sessions if s > latest]
            done, files = share_judgment(REPO, latest, primary, root, log,
                                         next_session=following[0] if following else None)
        written += files
        if files:
            days.add(str(latest))
        ok = ok and done
    committed = commit(written, sorted(days), checked) if written else True
    if committed and ready:
        update_scorecards(ready)
    pushed = push() if committed and unpushed() else True
    return int(not (committed and ok and pushed))


if __name__ == "__main__":
    if sys.argv[1:] and (len(sys.argv) > 2 or sys.argv[1] not in INTRADAY):
        sys.exit("usage: daily_record.py [--intraday | --intraday-page]")
    sys.exit(main(sys.argv[1:]))
