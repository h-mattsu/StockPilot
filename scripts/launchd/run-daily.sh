#!/bin/sh
# Called by launchd on the Mac: run-daily.sh <repo path on the Mac> [intraday]
# "intraday" (about every 15 minutes) only reads the company disclosures again; outside weekdays 9:00-15:35 it ends at once.
# install.sh copies this file to ~/Library/Application Support/StockPilot/ and logs go to ~/Library/Logs/StockPilot/,
# because macOS privacy protection (TCC) stops launchd jobs from reading files under ~/Documents. The repo itself is
# only touched inside the dev container; here its path is just the label that finds the container.
set -u
REPO="${1:?usage: run-daily.sh <repo path> [intraday]}"
MODE="${2:-daily}"
if [ "$MODE" = "intraday" ]; then
  NOW="$(date +%H%M)"
  if [ "$(date +%u)" -gt 5 ] || [ "$NOW" -lt 0900 ] || [ "$NOW" -gt 1535 ]; then exit 0; fi
fi
LOG_DIR="$HOME/Library/Logs/StockPilot"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/daily-$(date +%Y-%m-%d).log"
exec >>"$LOG" 2>&1
echo "=== $(date '+%Y-%m-%d %H:%M:%S') run-daily $MODE"

notify() {  # macOS notification; the log has the details. The text is passed as an argument, never as script.
  osascript -e 'on run argv' -e 'display notification (item 1 of argv) with title "StockPilot" sound name "Basso"' \
    -e 'end run' "$1" || true
}

notify_once() {  # the intraday run repeats all day: the same trouble is told once a day
  if [ "$MODE" = "intraday" ]; then
    MARK="$LOG_DIR/intraday-trouble-$(date +%Y-%m-%d)"
    [ ! -e "$MARK" ] || return 0
    : >"$MARK"
    notify "取引時間中の開示確認が動いていません：$1"
  else
    notify "$1"
  fi
}

run() {
  docker exec -u vscode -w /workspaces/StockPilot "$CONTAINER" /opt/venv/bin/python "$@"
}

alerts() {  # what the newest checks ask the user to act on, once per check
  run -m stockpilot holdings alerts |
    while IFS= read -r LINE; do
      [ -n "$LINE" ] || continue
      echo "通知: $LINE"
      notify "$LINE"
    done
}

CONTAINER="$(docker ps -a -q \
  --filter "label=com.docker.compose.service=app" \
  --filter "label=devcontainer.local_folder=$REPO" | head -n 1)"
if [ -z "$CONTAINER" ]; then
  echo "dev container が見つかりません。VS Code で一度 Reopen in Container してください"
  notify_once "dev container が見つかりません"
  exit 1
fi

WAS_RUNNING="$(docker inspect -f '{{.State.Running}}' "$CONTAINER")"
if [ "$WAS_RUNNING" != "true" ]; then
  docker start "$CONTAINER" >/dev/null || { notify_once "dev container を起動できません"; exit 1; }
fi

if [ "$MODE" = "intraday" ]; then  # a container started here keeps running: the next run comes in 15 minutes
  run scripts/daily_record.py --intraday || notify_once "ログ: $LOG"
  alerts  # before the page, which takes minutes
  run scripts/daily_record.py --intraday-page || notify_once "ログ: $LOG"
  echo "=== intraday end"
  exit 0
fi

run scripts/daily_record.py
STATUS=$?

# What the holdings check asks the user to act on (a sale condition met, a watched stock to buy), once per check.
alerts

if [ "$WAS_RUNNING" != "true" ]; then
  docker stop "$CONTAINER" >/dev/null
fi
echo "=== exit $STATUS"
if [ "$STATUS" -ne 0 ]; then
  notify "日次記録が失敗しました（ログ: ~/Library/Logs/StockPilot/daily-$(date +%Y-%m-%d).log）"
fi
exit $STATUS
