#!/bin/sh
# Called by launchd on the Mac: run-daily.sh <repo path on the Mac>
# install.sh copies this file to ~/Library/Application Support/StockPilot/ and logs go to ~/Library/Logs/StockPilot/,
# because macOS privacy protection (TCC) stops launchd jobs from reading files under ~/Documents. The repo itself is
# only touched inside the dev container; here its path is just the label that finds the container.
set -u
REPO="${1:?usage: run-daily.sh <repo path>}"
LOG_DIR="$HOME/Library/Logs/StockPilot"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/daily-$(date +%Y-%m-%d).log"
exec >>"$LOG" 2>&1
echo "=== $(date '+%Y-%m-%d %H:%M:%S') run-daily"

notify() {  # macOS notification; the log has the details
  osascript -e "display notification \"$1\" with title \"StockPilot\" sound name \"Basso\"" || true
}

CONTAINER="$(docker ps -a -q \
  --filter "label=com.docker.compose.service=app" \
  --filter "label=devcontainer.local_folder=$REPO" | head -n 1)"
if [ -z "$CONTAINER" ]; then
  echo "dev container が見つかりません。VS Code で一度 Reopen in Container してください"
  notify "dev container が見つかりません"
  exit 1
fi

WAS_RUNNING="$(docker inspect -f '{{.State.Running}}' "$CONTAINER")"
if [ "$WAS_RUNNING" != "true" ]; then
  docker start "$CONTAINER" >/dev/null || { notify "dev container を起動できません"; exit 1; }
fi

docker exec -u vscode -w /workspaces/StockPilot "$CONTAINER" /opt/venv/bin/python scripts/daily_record.py
STATUS=$?

if [ "$WAS_RUNNING" != "true" ]; then
  docker stop "$CONTAINER" >/dev/null
fi
echo "=== exit $STATUS"
if [ "$STATUS" -ne 0 ]; then
  notify "日次記録が失敗しました（ログ: ~/Library/Logs/StockPilot/daily-$(date +%Y-%m-%d).log）"
fi
exit $STATUS
