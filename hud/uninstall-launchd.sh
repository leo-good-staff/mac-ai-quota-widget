#!/bin/bash
# Stop and remove the AIQuotaHUD LaunchAgent. Does not touch the app bundle.
set -euo pipefail

LABEL="tech.luban.ai-quota-hud"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "removed: $LABEL"
