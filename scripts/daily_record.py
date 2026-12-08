"""Daily unattended recording, run inside the dev container (see scripts/launchd/README.md).

1. Skip when no session's 17:00 JST data cut has passed since the last run.
2. ``forward prepare`` and ``forward context`` (scheduled market events) for the latest ready session, in every
   forward ledger root (v1 and v2).
3. ``screen-ledger record`` + ``verify`` for every ready session not recorded yet (latest 5).
4. ``swing-ledger record`` for every ready session from 2026-12-01 not recorded yet (latest 5, oldest first).
5. For the latest session without a decision, run Claude Code headless (``claude -p``) to gather news and write
   ``news.json`` and ``ai.json``, then ``forward commit`` (see ``stockpilot/agent_run.py``). Other roots with the
   same input reuse those two files. From 21:00 a day the agent could not finish is fixed without AI views.
6. Commit only the files this script wrote to the separate records repository (``records/``; the forward ledgers
   under ``docs/`` are symlinks into it), then push it when it has an ``origin`` (``STOCKPILOT_GITHUB_TOKEN`` in
   ``.env`` when VS Code's credential bridge is not attached). A failed push is retried by the next run. The code
   repository gets no daily commits.

Only one run works at a time (a lock in ``data/``); a second one started meanwhile exits at once. Every run first
collects ledger files that an earlier run saved but did not commit (stopped between the two): a forward day with a
decision is committed only when its files still match the hashes in decision.json, a screen ranking only when it
replays, a swing file only when it parses. News and AI files of a day without a decision are left for its commit.
No new judgment is made after the next session's open, but files already fixed are still committed and pushed.

Exit code 0 when there was nothing to do or everything succeeded, 1 when a step failed (retried by the next run).
"""

import base64
from datetime import date, datetime, time, timedelta
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from stockpilot import forward  # noqa: E402
from stockpilot.agent_run import agent_judgment, share_judgment  # noqa: E402
from stockpilot.jquants import JQuantsMarketData  # noqa: E402
from stockpilot.market import JAPAN  # noqa: E402
from stockpilot.screen_ledger import due_days  # noqa: E402
from stockpilot.swing_ledger import START as SWING_START  # noqa: E402

SESSION_OPEN = time(9, 0)
FORWARD_ROOTS = ["docs/forward", "docs/forward-v2"]  # the first one's agent run is shared with the rest
RECORDS = REPO / "records"
SCREEN = RECORDS / "screen-ledger"
SWING = RECORDS / "swing-ledger"
SUPPLY_LAG = 2  # sessions: short reports come out at 18:00 on the day, margin balances at 16:30 the next session
SUPPLY_SPAN = 10  # sessions looked back, so a missed run is filled in
LOCK = REPO / "data" / "daily_record.lock"
DAY_FILES = ("input.json", "context.json", "news.json", "ai.json", "decision.json")
FIXED_WHEN_WRITTEN = ("input.json", "context.json")  # committed even before the day's decision


def log(message):
    print(f"{datetime.now(JAPAN.timezone):%Y-%m-%d %H:%M:%S} {message}", flush=True)


def cli(*args):
    run = subprocess.run([sys.executable, "-m", "stockpilot", *args], cwd=REPO, capture_output=True, text=True)
    log(f"$ stockpilot {' '.join(args)} -> {run.returncode}\n{(run.stdout + run.stderr).strip()[:2000]}")
    return run.returncode == 0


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


def commit(paths, days):
    # Symlinked ledger paths resolve into the records repository.
    paths = [str(p.resolve().relative_to(RECORDS.resolve())) for p in paths if p.exists()]
    if not paths:
        return True
    if git("symbolic-ref", "-q", "HEAD").returncode:
        log("detached HEAD: コミットせずにファイルだけ残します")
        return False
    git("add", "--", *paths)
    # --only keeps whatever else is staged out of this commit.
    done = git("commit", "--only", "-m", f"日次記録 {', '.join(days)}（自動）", "--", *paths)
    log(f"git commit -> {done.returncode} {(done.stdout + done.stderr).strip()[:500]}")
    return done.returncode == 0


def uncommitted():
    """Files in the records repository that are new or changed since its last commit."""
    status = git("status", "--porcelain", "--untracked-files=all", "-z")
    base = RECORDS.resolve()
    return {base / entry[3:] for entry in status.stdout.split("\0") if len(entry) > 3}


def is_day(name):
    try:
        date.fromisoformat(name)
        return True
    except ValueError:
        return False


def recover():
    """Ledger files an earlier run saved but did not commit, checked before they are committed.

    Returns (files, days, ok); ``ok`` is False when a saved file failed its check (it is left uncommitted)."""
    stray = uncommitted()
    files, days, ok = [], set(), True
    for root in FORWARD_ROOTS:
        ledger = (REPO / root / "ledger").resolve()
        folders = sorted({p.parent for p in stray if p.parent.parent == ledger and p.name in DAY_FILES
                          and is_day(p.parent.name)})
        for folder in folders:
            day = date.fromisoformat(folder.name)
            names = FIXED_WHEN_WRITTEN
            if (folder / "decision.json").exists():
                try:
                    forward.verify_day(day, forward.load_day(REPO / root, day))
                except (ValueError, KeyError, TypeError, AttributeError) as err:  # cut short or malformed
                    log(f"{root} の {day} は保存済みですが検査に通りません。コミットしません: {err}")
                    ok = False
                    continue
                names = DAY_FILES
            found = [folder / n for n in names if folder / n in stray]
            if found:
                log(f"{root} の {day} の未コミットのファイルを回収します: {', '.join(p.name for p in found)}")
                files += found
                days.add(str(day))
    for folder, check in ((SCREEN, "screen"), (SWING, "swing")):
        for path in sorted(p for p in stray if p.parent == folder.resolve() and p.suffix == ".json"
                           and is_day(p.stem)):
            if check == "screen":
                good = cli("screen-ledger", "verify", "--date", path.stem)
            else:
                try:
                    json.loads(path.read_text(encoding="utf-8"))
                    good = True
                except ValueError:
                    good = False
            if good:
                log(f"未コミットの {path.relative_to(RECORDS.resolve())} を回収します")
                files.append(path)
                days.add(path.stem)
            else:
                log(f"{path.relative_to(RECORDS.resolve())} は検査に通らないため、コミットしません")
                ok = False
    return files, days, ok


def single_run(path=None):
    """An exclusive lock held for the whole run, or None when another run holds it."""
    path = path or LOCK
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


def main():
    load_env_file()
    if not (RECORDS / ".git").exists():
        log(f"{RECORDS} が git リポジトリではありません（records/README.md を参照）")
        return 1
    lock = single_run()
    if lock is None:
        log("別の日次記録が実行中のため、何もせずに終わります")
        return 0
    with lock:
        return record()


def record():
    key = os.environ.get("JQUANTS_API_KEY", "").strip()
    if not key:
        log("JQUANTS_API_KEY がありません")
        return 1
    now = datetime.now(JAPAN.timezone)
    calendar = JQuantsMarketData(key, retry_rate_limits=True).calendar(now.date() - timedelta(days=14), now.date())
    sessions = [d for d, trading in calendar.items() if trading]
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
    recovered, recovered_days, ok = recover()
    if not (pending or forward_due or context_due or swing_due or decision_due or recovered):
        log("記録済み。することはありません")
        return 0 if ok and (not unpushed() or push()) else 1
    written, days = list(recovered), set(recovered_days)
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
    primary = FORWARD_ROOTS[0]
    for root in decision_due:
        folder = folders[root]
        if not ((folder / "input.json").exists() and (folder / "context.json").exists()):
            continue
        if root == primary:
            done, files = agent_judgment(REPO, latest, key, log, root=root)
        else:
            done, files = share_judgment(REPO, latest, primary, root, log)
        written += files
        if files:
            days.add(str(latest))
        ok = ok and done
    committed = commit(written, sorted(days)) if written else True
    pushed = push() if committed and unpushed() else True
    return int(not (committed and ok and pushed))


if __name__ == "__main__":
    sys.exit(main())
