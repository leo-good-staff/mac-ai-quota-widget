#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$SCRIPT_DIR/ai_quota_tui.py"
SHARE_DIR="$HOME/.local/share/ai-quota-tui"
BIN_DIR="$HOME/.local/bin"
DEST="$SHARE_DIR/ai_quota_tui.py"
LINK="$BIN_DIR/ai-quota-tui"

if [ ! -f "$SRC" ]; then
    echo "error: missing $SRC" >&2
    exit 1
fi

mkdir -p "$SHARE_DIR" "$BIN_DIR"
daemon="$SCRIPT_DIR/../ai-quota-daemon"
[[ -d "$daemon" ]] || daemon="$SCRIPT_DIR/../daemon"
if [[ -f "$daemon/export_registry.py" ]]; then
    "${PYTHON_BIN:-python3}" -B "$daemon/export_registry.py" > "$SHARE_DIR/provider-registry.json"
fi
cp "$SRC" "$DEST"
chmod 0755 "$DEST"
ln -sf "$DEST" "$LINK"

echo "installed: $DEST"
echo "symlinked: $LINK -> $DEST"
