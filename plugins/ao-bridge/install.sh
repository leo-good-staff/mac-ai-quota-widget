#!/usr/bin/env bash
set -euo pipefail
dry=0
launch=1
remove=0
for arg in "$@"; do
    case "$arg" in
        --dry-run) dry=1 ;;
        --no-launchd) launch=0 ;;
        --uninstall) remove=1 ;;
        *) echo "Usage: ./install.sh [--dry-run] [--no-launchd] [--uninstall]" >&2; exit 64 ;;
    esac
done
source_dir="$(cd "$(dirname "$0")" && pwd)"
dest="$HOME/.local/share/ai-quota-ao-bridge"
link="$HOME/.local/bin/ao-quota-bridge"
config="$HOME/.config/ai-quota-hud/MODEL-POOLS.json"
label=tech.luban.ao-quota-bridge
plist="$HOME/Library/LaunchAgents/$label.plist"
domain="gui/$(id -u)"
if ((dry)); then
    echo "[dry-run] ao-bridge $dest launchd=$launch uninstall=$remove (preserve existing MODEL-POOLS.json)"
    exit 0
fi
if [[ -e "$link" || -L "$link" ]] && [[ "$(readlink "$link" || true)" != "$dest/ao-quota-bridge.py" ]]; then
    echo "Existing bridge is managed elsewhere. No changes made." >&2
    exit 1
fi
if [[ -e "$plist" ]] && ! grep -Fq "$dest/" "$plist"; then
    echo "Existing LaunchAgent is managed elsewhere. No changes made." >&2
    exit 1
fi
if ((remove)); then
    if ((launch)) && [[ -f "$plist" ]]; then launchctl bootout "$domain/$label" || true; fi
    rm -f "$link" "$plist"
    rm -rf "$dest"
    exit
fi
py="${PYTHON_BIN:-$(command -v python3)}"
"$py" -c 'import sys; assert sys.version_info >= (3,11), "Python 3.11+ required"'
mkdir -p "$dest" "$(dirname "$config")" "$(dirname "$link")" "$(dirname "$plist")"
install -m 644 "$source_dir"/scripts/*.py "$dest/"
if [[ ! -e "$config" && ! -L "$config" ]]; then install -m 600 "$source_dir/MODEL-POOLS.example.json" "$config"; fi
"$py" - "$dest" "$plist" "$label" <<'PY'
import pathlib, plistlib, sys
dest, plist, label=sys.argv[1:]
script=pathlib.Path(dest)/"ao-quota-bridge.py"
script.write_text("#!"+sys.executable+"\n"+script.read_text().split("\n",1)[1])
script.chmod(0o755)
with open(plist,"wb") as f:
    plistlib.dump(dict(Label=label,ProgramArguments=[sys.executable,str(script),"serve"],RunAtLoad=True,KeepAlive=True,ProcessType="Standard"),f)
PY
ln -sfn "$dest/ao-quota-bridge.py" "$link"
if ((launch)); then
    launchctl bootout "$domain/$label" 2>/dev/null || true
    launchctl bootstrap "$domain" "$plist"
fi
echo "ao-bridge installed. Configure $config"
