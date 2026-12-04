"""Daily unattended recording, run inside the dev container (see scripts/launchd/README.md).

1. Skip when no session's 17:00 JST data cut has passed since the last run.
2. ``forward prepare`` and ``forward context`` (scheduled market events) for the latest ready session.
3. ``screen-ledger record`` + ``verify`` for every ready session not recorded yet (latest 5).
4. ``swing-ledger record`` for every ready session from 2026-12-01 not recorded yet (latest 5, oldest first).
5. For the latest session without a decision, run Claude Code headless (``claude -p``) to gather news and write
   ``news.json`` and ``ai.json``, then ``forward commit``. A rejected attempt gets one fix; files that still fail move
   to ``data/agent-rejected/`` so the next run starts clean. See ``agent_judgment``.
6. Commit only the files this script wrote. Never pushes.

Exit code 0 when there was nothing to do or everything succeeded, 1 when a step failed (retried by the next run).
"""

from datetime import datetime, timedelta
import os
from pathlib import Path
import subprocess
import sys

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from stockpilot.agent_run import agent_judgment  # noqa: E402
from stockpilot.jquants import JQuantsMarketData  # noqa: E402
from stockpilot.market import JAPAN  # noqa: E402
from stockpilot.screen_ledger import due_days  # noqa: E402
from stockpilot.swing_ledger import START as SWING_START  # noqa: E402

FORWARD = REPO / "docs/forward"
SCREEN = REPO / "docs/screen-ledger"
SWING = REPO / "docs/swing-ledger"


def log(message):
    print(f"{datetime.now(JAPAN.timezone):%Y-%m-%d %H:%M:%S} {message}", flush=True)


def cli(*args):
    run = subprocess.run([sys.executable, "-m", "stockpilot", *args], cwd=REPO, capture_output=True, text=True)
    log(f"$ stockpilot {' '.join(args)} -> {run.returncode}\n{(run.stdout + run.stderr).strip()[:2000]}")
    return run.returncode == 0


def commit(paths, days):
    paths = [str(p.relative_to(REPO)) for p in paths if p.exists()]
    if not paths:
        return True
    git = lambda *a: subprocess.run(["git", *a], cwd=REPO, capture_output=True, text=True)
    if git("symbolic-ref", "-q", "HEAD").returncode:
        log("detached HEAD: コミットせずにファイルだけ残します")
        return False
    git("add", "--", *paths)
    # --only keeps whatever else is staged out of this commit.
    done = git("commit", "--only", "-m", f"日次記録 {', '.join(days)}（自動）", "--", *paths)
    log(f"git commit -> {done.returncode} {(done.stdout + done.stderr).strip()[:500]}")
    return done.returncode == 0


def main():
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
    forward_due = latest and not (FORWARD / "ledger" / str(latest) / "input.json").exists()
    folder = FORWARD / "ledger" / str(latest) if latest else None
    # The calendar is only useful before the day's decision is committed.
    context_due = latest and not (folder / "context.json").exists() and not (folder / "decision.json").exists()
    swing_due = [d for d in sorted(ready) if d >= SWING_START and not (SWING / f"{d}.json").exists()][-5:]
    decision_due = latest and not (folder / "decision.json").exists()
    if not pending and not forward_due and not context_due and not swing_due and not decision_due:
        log("記録済み。することはありません")
        return 0
    ok, written, days = True, [], set()
    if forward_due:
        if cli("forward", "prepare", "--date", str(latest)):
            written.append(FORWARD / "ledger" / str(latest) / "input.json")
            days.add(str(latest))
        else:
            ok = False
    if latest and (forward_due or context_due) and (FORWARD / "ledger" / str(latest) / "input.json").exists():
        if cli("forward", "context", "--date", str(latest)):
            written.append(FORWARD / "ledger" / str(latest) / "context.json")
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
    ready_for_agent = decision_due and (folder / "input.json").exists() and (folder / "context.json").exists()
    if ready_for_agent:
        done, files = agent_judgment(REPO, latest, key, log)
        written += files
        if files:
            days.add(str(latest))
        ok = ok and done
    return int(not (commit(written, sorted(days)) and ok)) if written else int(not ok)


if __name__ == "__main__":
    sys.exit(main())
