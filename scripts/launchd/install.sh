#!/bin/sh
# Run on the Mac (not in the container): sh scripts/launchd/install.sh   (uninstall: add --uninstall)
# launchd jobs cannot read files under ~/Documents (macOS TCC), so the runner is copied to
# ~/Library/Application Support/StockPilot/ and logs go to ~/Library/Logs/StockPilot/.
# Two jobs: the daily runs, and the company disclosures about every 15 minutes during the session.
# Rerun this script after changing run-daily.sh or a plist template.
set -eu
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
AGENTS="$HOME/Library/LaunchAgents"
SUPPORT="$HOME/Library/Application Support/StockPilot"
LOGS="$HOME/Library/Logs/StockPilot"
JOBS="com.stockpilot.daily com.stockpilot.disclosures"
for JOB in $JOBS; do
  launchctl bootout "gui/$(id -u)" "$AGENTS/$JOB.plist" 2>/dev/null || true
done
if [ "${1:-}" = "--uninstall" ]; then
  for JOB in $JOBS; do rm -f "$AGENTS/$JOB.plist"; done
  rm -f "$SUPPORT/run-daily.sh"
  echo "removed: $JOBS"
  exit 0
fi
mkdir -p "$SUPPORT" "$LOGS" "$AGENTS"
cp "$REPO/scripts/launchd/run-daily.sh" "$SUPPORT/run-daily.sh"
for JOB in $JOBS; do
  TARGET="$AGENTS/$JOB.plist"
  sed -e "s|__REPO__|$REPO|g" -e "s|__HOME__|$HOME|g" -e "s|__SUPPORT__|$SUPPORT|g" -e "s|__LOGS__|$LOGS|g" \
    "$REPO/scripts/launchd/$JOB.plist.template" > "$TARGET"
  plutil -lint "$TARGET"
  launchctl bootstrap "gui/$(id -u)" "$TARGET"
  echo "installed $TARGET"
done
echo "test now:  launchctl kickstart -p gui/$(id -u)/com.stockpilot.daily; sleep 5; cat \"$LOGS/launchd.log\" \"$LOGS/daily-\$(date +%F).log\""
