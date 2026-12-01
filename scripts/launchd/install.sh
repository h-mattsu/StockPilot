#!/bin/sh
# Run on the Mac (not in the container): sh scripts/launchd/install.sh   (uninstall: add --uninstall)
set -eu
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
TARGET="$HOME/Library/LaunchAgents/com.stockpilot.daily.plist"
launchctl bootout "gui/$(id -u)" "$TARGET" 2>/dev/null || true
if [ "${1:-}" = "--uninstall" ]; then
  rm -f "$TARGET"
  echo "removed $TARGET"
  exit 0
fi
mkdir -p "$REPO/data/logs" "$HOME/Library/LaunchAgents"
sed -e "s|__REPO__|$REPO|g" -e "s|__HOME__|$HOME|g" "$REPO/scripts/launchd/com.stockpilot.daily.plist.template" > "$TARGET"
plutil -lint "$TARGET"
launchctl bootstrap "gui/$(id -u)" "$TARGET"
echo "installed $TARGET"
echo "test now:  launchctl kickstart -p gui/$(id -u)/com.stockpilot.daily && tail -f $REPO/data/logs/daily-\$(date +%Y-%m-%d).log"
