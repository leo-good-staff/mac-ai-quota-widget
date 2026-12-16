#!/usr/bin/env bash
# Uninstaller for AIQuotaHUD, ai-quota-daemon, and ai-quota-tui (macOS).
set -euo pipefail

DRY_RUN=0
NO_LAUNCHD=0
PURGE_CONFIG=0
APP_INSTALL_DIR="${AIQUOTA_APP_DIR:-/Applications}"

usage() {
    cat <<'EOF'
Usage: ./uninstall.sh [options]

Options:
  --purge-config  Also remove user configuration & snapshots under ~/.config/ai-quota-hud
  --no-launchd    Remove files and plists without calling launchctl bootout
  --dry-run       Print planned removals without modifying the system
  --app-dir <dir> Remove AIQuotaHUD.app from <dir> (default: /Applications)
  -h, --help      Show this help message
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --purge-config)
            PURGE_CONFIG=1
            shift
            ;;
        --no-launchd)
            NO_LAUNCHD=1
            shift
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --app-dir)
            if [ $# -lt 2 ]; then
                echo "error: --app-dir requires a directory argument" >&2
                exit 64
            fi
            APP_INSTALL_DIR="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown option: $1" >&2
            usage >&2
            exit 64
            ;;
    esac
done

UID_NUM="$(id -u)"
DAEMON_LABEL="tech.luban.ai-quota-daemon"
HUD_LABEL="tech.luban.ai-quota-hud"
DAEMON_PLIST="$HOME/Library/LaunchAgents/$DAEMON_LABEL.plist"
HUD_PLIST="$HOME/Library/LaunchAgents/$HUD_LABEL.plist"
APP_PATH="$APP_INSTALL_DIR/AIQuotaHUD.app"
CONFIG_DIR="$HOME/.config/ai-quota-hud"

log() {
    printf '[uninstall] %s\n' "$*"
}

if [ "$DRY_RUN" -eq 1 ]; then
    if (( ! NO_LAUNCHD )); then log "[dry-run] Would unload gui/$UID_NUM/$DAEMON_LABEL and gui/$UID_NUM/$HUD_LABEL"; fi
    log "[dry-run] Would remove ai-quota-mcp link and package"
    log "[dry-run] Would remove $DAEMON_PLIST and $HUD_PLIST"
    log "[dry-run] Would remove $APP_PATH"
    log "[dry-run] Would remove $HOME/.local/share/ai-quota-daemon and $HOME/.local/share/ai-quota-tui"
    log "[dry-run] Would remove $HOME/.local/bin/ai-quota-daemon and $HOME/.local/bin/ai-quota-tui"
    if [ "$PURGE_CONFIG" -eq 1 ]; then
        log "[dry-run] Would purge $CONFIG_DIR"
    else
        log "[dry-run] Would preserve $CONFIG_DIR (pass --purge-config to remove)"
    fi
    exit 0
fi

if [ "$NO_LAUNCHD" -eq 0 ]; then
    launchctl bootout "gui/$UID_NUM/$DAEMON_LABEL" 2>/dev/null || true
    launchctl bootout "gui/$UID_NUM/$HUD_LABEL" 2>/dev/null || true
else
    log "Skipped launchctl bootout due to --no-launchd"
fi

if [[ "$(readlink "$HOME/.local/bin/ai-quota-mcp" || true)" == "$HOME/.local/share/ai-quota-mcp/ai-quota-mcp" ]]; then
    rm -f "$HOME/.local/bin/ai-quota-mcp"
fi
rm -rf "$HOME/.local/share/ai-quota-mcp"
rm -f "$DAEMON_PLIST" "$HUD_PLIST"
rm -rf "$APP_PATH"
rm -rf "$HOME/.local/share/ai-quota-daemon" "$HOME/.local/share/ai-quota-tui"
rm -f "$HOME/.local/bin/ai-quota-daemon" "$HOME/.local/bin/ai-quota-tui"

if [ "$PURGE_CONFIG" -eq 1 ]; then
    rm -rf "$CONFIG_DIR"
    log "Removed user config: $CONFIG_DIR"
else
    log "Preserved user config: $CONFIG_DIR (pass --purge-config to remove)"
fi

log "AIQuotaHUD suite uninstalled."
