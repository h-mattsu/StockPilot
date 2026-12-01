#!/bin/sh
# Called by launchd on the Mac. Finds this repo's dev container, starts it if stopped, runs the daily
# recording inside it, then stops it again if it was stopped before.
set -u
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
LOG_DIR="$REPO/data/logs"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/daily-$(date +%Y-%m-%d).log"
exec >>"$LOG" 2>&1
echo "=== $(date '+%Y-%m-%d %H:%M:%S') run-daily"

CONTAINER="$(docker ps -a -q \
  --filter "label=com.docker.compose.service=app" \
  --filter "label=devcontainer.local_folder=$REPO" | head -n 1)"
if [ -z "$CONTAINER" ]; then
  echo "dev container が見つかりません。VS Code で一度 Reopen in Container してください"
  exit 1
fi

WAS_RUNNING="$(docker inspect -f '{{.State.Running}}' "$CONTAINER")"
if [ "$WAS_RUNNING" != "true" ]; then
  docker start "$CONTAINER" >/dev/null || exit 1
fi

docker exec -u vscode -w /workspaces/StockPilot "$CONTAINER" /opt/venv/bin/python scripts/daily_record.py
STATUS=$?

if [ "$WAS_RUNNING" != "true" ]; then
  docker stop "$CONTAINER" >/dev/null
fi
echo "=== exit $STATUS"
exit $STATUS
