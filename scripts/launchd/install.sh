#!/bin/sh
# Run on the Mac (not in the container): sh scripts/launchd/install.sh   (uninstall: add --uninstall)
# launchd jobs cannot read files under ~/Documents (macOS TCC), so the runner is copied to
# ~/Library/Application Support/StockPilot/ and logs go to ~/Library/Logs/StockPilot/.
# Rerun this script after changing run-daily.sh or the plist template.
set -eu
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
TARGET="$HOME/Library/LaunchAgents/com.stockpilot.daily.plist"
SUPPORT="$HOME/Library/Application Support/StockPilot"
LOGS="$HOME/Library/Logs/StockPilot"
launchctl bootout "gui/$(id -u)" "$TARGET" 2>/dev/null || true
if [ "${1:-}" = "--uninstall" ]; then
  rm -f "$TARGET" "$SUPPORT/run-daily.sh"
  echo "removed $TARGET"
  exit 0
fi
mkdir -p "$SUPPORT" "$LOGS" "$HOME/Library/LaunchAgents"
cp "$REPO/scripts/launchd/run-daily.sh" "$SUPPORT/run-daily.sh"
sed -e "s|__REPO__|$REPO|g" -e "s|__HOME__|$HOME|g" -e "s|__SUPPORT__|$SUPPORT|g" -e "s|__LOGS__|$LOGS|g" \
  "$REPO/scripts/launchd/com.stockpilot.daily.plist.template" > "$TARGET"
plutil -lint "$TARGET"
launchctl bootstrap "gui/$(id -u)" "$TARGET"
echo "installed $TARGET"
echo "test now:  launchctl kickstart -p gui/$(id -u)/com.stockpilot.daily; sleep 5; cat \"$LOGS/launchd.log\" \"$LOGS/daily-\$(date +%F).log\""
