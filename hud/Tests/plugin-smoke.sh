#!/usr/bin/env bash
# Usage: bash Tests/plugin-smoke.sh /tmp/preview.png
set -euo pipefail
out="${1:?supply an output PNG path}"
[[ "$out" == /* ]] || out="$PWD/$out"
hud="$(cd "$(dirname "$0")/.." && pwd)"
daemon="$hud/../ai-quota-daemon"
tui="$hud/../ai-quota-tui"
if [[ ! -d "$daemon" ]]; then daemon="$hud/../daemon"; tui="$hud/../tui"; fi
tmp="$(mktemp -d "${TMPDIR:-/tmp}/quota-smoke.XXXXXXXX")"
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" CFFIXED_USER_HOME="$tmp/home" PYTHONDONTWRITEBYTECODE=1
unset AI_QUOTA_HOME AI_QUOTA_CONFIG_DIR
mkdir "$HOME"
source "$hud/build.sh"
cd "$hud"
snapshot="$(python3 "$daemon/tests/test_plugin_metadata.py" "$tmp/fixture")"
echo "Daemon: discovery, alias, refresh-now, pause, stream and status passed"
export_registry "$tmp"
swiftc -target "$TARGET_TRIPLE" -framework WebKit \
    -o "$tmp/PluginTests" "${HUD_SOURCES[@]}" Tests/PluginTests.swift
"$tmp/PluginTests" "$snapshot" "$out"
bash "$tui/install.sh"
python3 - "$snapshot" <<'PY'
from io import StringIO
from pathlib import Path
import sys
sys.path.insert(0, str(Path.home() / ".local/share/ai-quota-tui"))
import ai_quota_tui as tui
widget = tui.load_widget_snapshot(Path(sys.argv[1]))
buffer = StringIO()
tui.Console(file=buffer, width=100).print(tui.build_cards_grid(widget, tui.AOSnapshot(online=False), 100))
text = buffer.getvalue()
print(text)
assert "△ 北星 · 季 37%" in text and "◆ 南星 · 日 17%" in text
PY
