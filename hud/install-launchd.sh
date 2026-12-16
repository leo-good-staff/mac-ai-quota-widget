#!/bin/bash
# Idempotently install & start the AIQuotaHUD LaunchAgent (login autostart).
set -euo pipefail

LABEL="tech.luban.ai-quota-hud"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
APP_DIR="${AIQUOTA_APP_DIR:-/Applications}"
APP="$APP_DIR/AIQuotaHUD.app"

if [ ! -d "$APP" ]; then
    echo "error: $APP not found; run ./build.sh --install first" >&2
    exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$APP/Contents/MacOS/AIQuotaHUD</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>ProcessType</key>
    <string>Interactive</string>
    <key>StandardOutPath</key>
    <string>/tmp/aiqh-stdout.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/aiqh-stderr.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
# Wait for the old process to fully exit: an immediate re-bootstrap can race
# WindowServer teardown and leave the new instance with a stuck 0x0 window.
for _ in $(seq 1 20); do
    pgrep -x AIQuotaHUD >/dev/null || break
    sleep 0.5
done
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "started: $LABEL"
