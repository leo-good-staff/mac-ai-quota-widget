#!/usr/bin/env bash
# One-click installer for AIQuotaHUD, ai-quota-daemon, and ai-quota-tui (macOS).
set -euo pipefail

DRY_RUN=0
NO_LAUNCHD=0
SKIP_HUD_TESTS=0
WITH_MCP=0
WITH_SKILL=0
WITH_BRIDGE=0
SKILL_DIR="$HOME/.agents/skills/mac-ai-quota-widget"
APP_INSTALL_DIR="${AIQUOTA_APP_DIR:-/Applications}"

usage() {
    cat <<'EOF'
Usage: ./install.sh [options]

Options:
  --with-mcp        Install local stdio MCP server
  --with-skill      Install mac-ai-quota-widget skill
  --skill-dir DIR   Override skill destination (implies --with-skill)
  --with-ao-bridge  Install optional dashboard bridge
  --all             Core, MCP and skill only
  --dry-run         Print planned steps without modifying the system
  --no-launchd      Install artifacts and write LaunchAgent plists without loading launchctl jobs
  --skip-hud-tests  Skip Swift unit tests when building AIQuotaHUD.app
  --app-dir <dir>   Install AIQuotaHUD.app into <dir> (default: /Applications)
  -h, --help        Show this help message
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --with-mcp) WITH_MCP=1; shift ;;
        --with-skill) WITH_SKILL=1; shift ;;
        --with-ao-bridge) WITH_BRIDGE=1; shift ;;
        --all) WITH_MCP=1; WITH_SKILL=1; shift ;;
        --skill-dir)
            [[ -n "${2:-}" && "$2" != -* ]] || { echo "missing skill directory" >&2; exit 64; }
            SKILL_DIR="$2"
            WITH_SKILL=1
            shift 2 ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --no-launchd)
            NO_LAUNCHD=1
            shift
            ;;
        --skip-hud-tests)
            SKIP_HUD_TESTS=1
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

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -d "$SCRIPT_DIR/ai-quota-daemon" ] && [ -d "$SCRIPT_DIR/ai-quota-hud" ] && [ -d "$SCRIPT_DIR/ai-quota-tui" ]; then
    DAEMON_DIR="$SCRIPT_DIR/ai-quota-daemon"
    HUD_DIR="$SCRIPT_DIR/ai-quota-hud"
    TUI_DIR="$SCRIPT_DIR/ai-quota-tui"
elif [ -d "$SCRIPT_DIR/daemon" ] && [ -d "$SCRIPT_DIR/hud" ] && [ -d "$SCRIPT_DIR/tui" ]; then
    DAEMON_DIR="$SCRIPT_DIR/daemon"
    HUD_DIR="$SCRIPT_DIR/hud"
    TUI_DIR="$SCRIPT_DIR/tui"
else
    echo "error: cannot locate daemon/hud/tui directories under $SCRIPT_DIR" >&2
    exit 1
fi

log() {
    printf '[install] %s\n' "$*"
}

if [ "$(uname -s)" != "Darwin" ]; then
    echo "error: mac-ai-quota-widget requires macOS (Darwin)." >&2
    exit 1
fi

if ! command -v swiftc >/dev/null 2>&1; then
    echo "error: swiftc not found. Please install Xcode Command Line Tools: xcode-select --install" >&2
    exit 1
fi

PYTHON_BIN=""
check_python_311() {
    local cand="$1"
    [ -n "$cand" ] && [ -x "$cand" ] || return 1
    "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

python_candidates=()
for cmd_name in python3.12 python3.11 python3; do
    if hit="$(command -v "$cmd_name" 2>/dev/null || true)" && [ -n "$hit" ]; then
        python_candidates+=("$hit")
    fi
done
python_candidates+=(
    "/opt/homebrew/bin/python3.12"
    "/opt/homebrew/bin/python3.11"
    "/opt/homebrew/bin/python3"
    "/usr/local/bin/python3.12"
    "/usr/local/bin/python3.11"
    "/usr/local/bin/python3"
    "$HOME/.local/bin/python3.12"
    "$HOME/.local/bin/python3.11"
    "$HOME/.local/bin/python3"
)
if [ -d "$HOME/.codex/runtimes" ]; then
    for rt_py in "$HOME/.codex/runtimes"/*/bin/python3; do
        [ -e "$rt_py" ] && python_candidates+=("$rt_py")
    done
fi

for cand in "${python_candidates[@]}"; do
    if check_python_311 "$cand"; then
        PYTHON_BIN="$cand"
        break
    fi
done

if [ -z "$PYTHON_BIN" ]; then
    echo "error: Python >= 3.11 not found (checked PATH, /opt/homebrew/bin, /usr/local/bin, ~/.local/bin, ~/.codex/runtimes)." >&2
    echo "Install via Homebrew: brew install python@3.12" >&2
    exit 1
fi

export PYTHON_BIN
PY_VER="$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")')"
HAS_RICH=0
if "$PYTHON_BIN" -c 'import rich' >/dev/null 2>&1; then
    HAS_RICH=1
fi

UID_NUM="$(id -u)"
DAEMON_LABEL="tech.luban.ai-quota-daemon"
HUD_LABEL="tech.luban.ai-quota-hud"
DAEMON_PLIST="$HOME/Library/LaunchAgents/$DAEMON_LABEL.plist"
HUD_PLIST="$HOME/Library/LaunchAgents/$HUD_LABEL.plist"
APP_PATH="$APP_INSTALL_DIR/AIQuotaHUD.app"

log "macOS $(sw_vers -productVersion 2>/dev/null || echo 'Darwin') | swiftc ok | Python $PY_VER ($PYTHON_BIN)"
log "Sources: daemon=$DAEMON_DIR | hud=$HUD_DIR | tui=$TUI_DIR"

install_extras() {
    if ((WITH_MCP)); then
        if ((DRY_RUN)); then
            log "[dry-run] ai-quota-mcp -> $HOME/.local/bin/ai-quota-mcp"
        else
            PYTHON_BIN="$PYTHON_BIN" bash "$SCRIPT_DIR/mcp/install.sh"
        fi
    fi
    if ((WITH_SKILL)); then
        if ((DRY_RUN)); then
            log "[dry-run] Skill -> $SKILL_DIR"
        else
            mkdir -p "$SKILL_DIR/references"
            install -m 644 "$SCRIPT_DIR/skills/mac-ai-quota-widget/SKILL.md" "$SKILL_DIR/"
            install -m 644 "$SCRIPT_DIR/skills/mac-ai-quota-widget/references/tool-development.md" "$SKILL_DIR/references/"
            log "Skill -> $SKILL_DIR"
        fi
    fi
    if ((WITH_BRIDGE)); then
        set --
        if ((NO_LAUNCHD)); then set -- "$@" --no-launchd; fi
        if ((DRY_RUN)); then set -- "$@" --dry-run; fi
        PYTHON_BIN="$PYTHON_BIN" bash "$SCRIPT_DIR/plugins/ao-bridge/install.sh" "$@"
    fi
}

if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would install ai-quota-daemon -> $HOME/.local/share/ai-quota-daemon/ and symlink $HOME/.local/bin/ai-quota-daemon"
    log "[dry-run] Would write $DAEMON_PLIST (ProcessType=Standard) and load gui/$UID_NUM/$DAEMON_LABEL (unless --no-launchd)"
    log "[dry-run] Would build & codesign AIQuotaHUD.app -> $APP_PATH"
    log "[dry-run] Would write $HUD_PLIST (KeepAlive=true, ProcessType=Interactive) and load gui/$UID_NUM/$HUD_LABEL (unless --no-launchd)"
    log "[dry-run] Would install ai-quota-tui -> $HOME/.local/share/ai-quota-tui/ and symlink $HOME/.local/bin/ai-quota-tui"
    install_extras
    exit 0
fi

# 1. Install independent quota daemon + LaunchAgent
log "Installing ai-quota-daemon..."
bash "$DAEMON_DIR/install.sh"
mkdir -p "$HOME/Library/LaunchAgents"
if [ "$NO_LAUNCHD" -eq 1 ]; then
    "$HOME/.local/bin/ai-quota-daemon" install-launchd --dry-run > "$DAEMON_PLIST"
    chmod 644 "$DAEMON_PLIST"
    log "Wrote $DAEMON_PLIST (skipped launchctl bootstrap due to --no-launchd)"
else
    "$HOME/.local/bin/ai-quota-daemon" install-launchd
fi

# 2. Build, codesign & install AIQuotaHUD.app + LaunchAgent
log "Building and installing AIQuotaHUD.app -> $APP_PATH ..."
if [ "$SKIP_HUD_TESTS" -eq 1 ]; then
    AIQUOTA_APP_DIR="$APP_INSTALL_DIR" bash "$HUD_DIR/build.sh"
    mkdir -p "$APP_INSTALL_DIR"
    rm -rf "$APP_PATH"
    cp -R "$HUD_DIR/.build/AIQuotaHUD.app" "$APP_PATH"
else
    AIQUOTA_APP_DIR="$APP_INSTALL_DIR" bash "$HUD_DIR/build.sh" --install
fi

cat > "$HUD_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$HUD_LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$APP_PATH/Contents/MacOS/AIQuotaHUD</string>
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
chmod 644 "$HUD_PLIST"

if [ "$NO_LAUNCHD" -eq 1 ]; then
    log "Wrote $HUD_PLIST (skipped launchctl bootstrap due to --no-launchd)"
else
    launchctl bootout "gui/$UID_NUM/$HUD_LABEL" 2>/dev/null || true
    for _ in $(seq 1 20); do
        pgrep -x AIQuotaHUD >/dev/null || break
        sleep 0.5
    done
    launchctl bootstrap "gui/$UID_NUM" "$HUD_PLIST"
    log "Started $HUD_LABEL"
fi

# 3. Install terminal TUI
log "Installing ai-quota-tui..."
bash "$TUI_DIR/install.sh"

install_extras

# 4. Detection summary & quick-start guide
DETECTED_SUMMARY=""
if (( ! NO_LAUNCHD )); then
DETECTED_SUMMARY="$("$PYTHON_BIN" - "$HOME/.local/bin/ai-quota-daemon" <<'PY' 2>/dev/null || true
import json, subprocess, sys
cp = subprocess.run([sys.argv[1], "status", "--json"], capture_output=True, text=True, timeout=8)
if cp.returncode == 0:
    d = json.loads(cp.stdout).get("detected_providers") or {}
    found = [k for k, v in d.items() if v]
    print(", ".join(found) if found else "none yet (see quick-start tips below)")
PY
)"
fi

echo ""
echo "=========================================="
echo " AIQuotaHUD 安装完成"
echo "=========================================="
echo "  守护进程 : $HOME/.local/bin/ai-quota-daemon ($DAEMON_LABEL)"
echo "  桌面应用 : $APP_PATH ($HUD_LABEL)"
echo "  终端 TUI : $HOME/.local/bin/ai-quota-tui"
echo "  数据目录 : $HOME/.config/ai-quota-hud/quota-snapshot.json"
echo "  已探测渠道: ${DETECTED_SUMMARY:-unknown}"
echo ""
echo "快速上手:"
echo "  1. 菜单栏图标左键切换窗口显隐，右键打开快捷菜单。"
echo "  2. 如使用 WorkBuddy，右键菜单栏图标选择「连接 WorkBuddy」即可内置网页一键登录。"
echo "  3. 工具箱内置 2FA 验证码 / 嵌入式网页 / 本地 HTML / 脚本卡片。"
if [ -x "$HOME/.local/bin/ao-quota-bridge" ]; then
    echo "  4. 检测到本机已安装 AO 桥接，服务在线时显示路由卡片。"
else
    echo "  4. 本机未检测到 AO（Agent Orchestrator），AO 路由卡片已自动隐藏。"
fi
if [ "$HAS_RICH" -eq 0 ]; then
    echo "  5. 提示: 当前 Python 缺少 rich，如需运行 ai-quota-tui 请执行: $PYTHON_BIN -m pip install rich"
fi
echo "  6. 如 CLI 提示 command not found，请将 \$HOME/.local/bin 加入 PATH。"
