#!/bin/bash
# Build AIQuotaHUD.app with the system swiftc (no external dependencies).
# Usage: ./build.sh [--install] [--test]
set -euo pipefail

cd "$(dirname "$0")"

HOST_ARCH="${AI_QUOTA_ARCH:-$(uname -m)}"
TARGET_TRIPLE="${HOST_ARCH}-apple-macosx14.0"
APP_NAME="AIQuotaHUD"
BUNDLE_ID="tech.luban.ai-quota-hud"
BUILD_DIR=".build"
APP_DIR="$BUILD_DIR/$APP_NAME.app"

TOTP_SOURCES=(Sources/TOTP.swift Sources/QRImport.swift Sources/AccountStore.swift Sources/TOTPView.swift)
TOOLBOX_SOURCES=(Sources/ToolboxStore.swift Sources/ToolboxView.swift Sources/WebRuntime.swift Sources/CommandToolView.swift)
DAEMON_CONFIG_SOURCES=(Sources/PeriodColors.swift Sources/ChannelIcons.swift Sources/DaemonConfigStore.swift Sources/DaemonSettingsView.swift)

OVERVIEW_SOURCES=(
    Sources/OverviewLayout.swift Sources/OverviewDrag.swift Sources/OverviewStore.swift
    Sources/OverviewSession.swift Sources/OverviewCards.swift Sources/OverviewEditor.swift
    Sources/OverviewPanel.swift
)
HUD_SOURCES=(Sources/AccountManagerView.swift Sources/AccountViewStore.swift Sources/HUDPanel.swift "${OVERVIEW_SOURCES[@]}" Sources/AOPoolEditorView.swift Sources/WorkBuddyAuthView.swift Sources/HUDView.swift Sources/CapsuleRings.swift Sources/CapsuleHover.swift Sources/Models.swift Sources/WorkBuddySessionStore.swift Sources/DataLoader.swift Sources/ServiceRestart.swift "${TOTP_SOURCES[@]}" "${TOOLBOX_SOURCES[@]}" "${DAEMON_CONFIG_SOURCES[@]}")

export_registry() {
    local daemon="../ai-quota-daemon"
    [[ -d "$daemon" ]] || daemon="../daemon"
    mkdir -p "$1"
    "${PYTHON_BIN:-python3}" -B "$daemon/export_registry.py" > "$1/provider-registry.json"
}

run_tests() (
    local test_home
    test_home="$(mktemp -d "${TMPDIR:-/tmp}/aiquota-tests.XXXXXXXX")"
    trap 'rm -rf "$test_home"' EXIT
    export HOME="$test_home" CFFIXED_USER_HOME="$test_home"
    export AI_QUOTA_HOME="$test_home/.config/ai-quota-hud" AI_QUOTA_CONFIG_DIR="$test_home/.config/ai-quota-hud"

    export_registry "$BUILD_DIR"
    echo "== building parser tests =="
    mkdir -p "$BUILD_DIR"
    swiftc -O -target "$TARGET_TRIPLE" \
        -o "$BUILD_DIR/ParserTests" \
        Sources/Models.swift Sources/WorkBuddySessionStore.swift Sources/ServiceRestart.swift Tests/ParserTests.swift Tests/main.swift
    echo "== running parser tests =="
    "$BUILD_DIR/ParserTests"
    echo "== building and running TOTP tests =="
    swiftc -O -target "$TARGET_TRIPLE" \
        -o "$BUILD_DIR/TOTPTests" "${TOTP_SOURCES[@]}" Tests/TOTPTests.swift
    "$BUILD_DIR/TOTPTests"
    echo "== building and running Toolbox tests =="
    swiftc -O -target "$TARGET_TRIPLE" \
        -framework WebKit \
        -o "$BUILD_DIR/ToolboxTests" "${HUD_SOURCES[@]}" Tests/ToolboxTests.swift
    "$BUILD_DIR/ToolboxTests"
    echo "== building and running unified runtime tests =="
    swiftc -target "$TARGET_TRIPLE" -framework WebKit \
        -o "$BUILD_DIR/UnifiedRuntimeTests" "${HUD_SOURCES[@]}" Tests/UnifiedRuntimeTests.swift
    "$BUILD_DIR/UnifiedRuntimeTests"
    echo "== building and running daemon config tests =="
    swiftc -O -target "$TARGET_TRIPLE" \
        -o "$BUILD_DIR/DaemonConfigTests" Sources/Models.swift "${DAEMON_CONFIG_SOURCES[@]}" Tests/DaemonConfigTests.swift
    "$BUILD_DIR/DaemonConfigTests"
    echo "== building and running period color tests =="
    swiftc -target "$TARGET_TRIPLE" \
        -o "$BUILD_DIR/PeriodColorsTests" Sources/Models.swift "${DAEMON_CONFIG_SOURCES[@]}" Tests/PeriodColorsTests.swift
    "$BUILD_DIR/PeriodColorsTests"
    echo "== building and running channel icon tests =="
    swiftc -target "$TARGET_TRIPLE" \
        -o "$BUILD_DIR/ChannelIconsTests" Sources/Models.swift "${DAEMON_CONFIG_SOURCES[@]}" Tests/ChannelIconsTests.swift
    "$BUILD_DIR/ChannelIconsTests"
    echo "== building and running overview layout tests =="
    swiftc -target "$TARGET_TRIPLE" -framework WebKit \
        -o "$BUILD_DIR/OverviewLayoutTests" "${HUD_SOURCES[@]}" Tests/OverviewLayoutTests.swift
    "$BUILD_DIR/OverviewLayoutTests"
    echo "== building and running capsule rings tests =="
    swiftc -target "$TARGET_TRIPLE" -framework WebKit \
        -o "$BUILD_DIR/CapsuleRingsTests" "${HUD_SOURCES[@]}" Tests/CapsuleRingsTests.swift
    "$BUILD_DIR/CapsuleRingsTests"
    echo "== building and running account tests =="
    swiftc -target "$TARGET_TRIPLE" -framework WebKit \
        -o "$BUILD_DIR/AccountTests" "${HUD_SOURCES[@]}" Tests/AccountTests.swift
    "$BUILD_DIR/AccountTests"
)

resolve_sign_identity() {
    if [ -n "${AIQUOTA_SIGN_IDENTITY:-}" ]; then
        printf '%s\n' "$AIQUOTA_SIGN_IDENTITY"
        return 0
    fi
    if [ -n "${SIGN_IDENTITY:-}" ]; then
        printf '%s\n' "$SIGN_IDENTITY"
        return 0
    fi

    local identities
    identities="$(security find-identity -v -p codesigning 2>/dev/null || true)"
    if [ -z "$identities" ]; then
        printf '%s\n' "-"
        return 0
    fi

    local selected=""
    if command -v python3 >/dev/null 2>&1; then
        selected="$(
            AIQUOTA_IDENTITIES="$identities" python3 - <<'PY' 2>/dev/null || true
import datetime
import email.utils
import os
import re
import subprocess

raw_identities = os.environ.get("AIQUOTA_IDENTITIES", "")
by_sha = {}
for line in raw_identities.splitlines():
    m = re.match(r"^\s*\d+\)\s+([0-9A-Fa-f]{40})\s+\"([^\"]+)\"", line)
    if not m:
        continue
    sha1 = m.group(1).upper()
    name = m.group(2)
    if name.startswith("Developer ID Application"):
        tier = 2
    elif name.startswith("Apple Development"):
        tier = 1
    else:
        tier = 0
    if sha1 not in by_sha or tier > by_sha[sha1]:
        by_sha[sha1] = tier

if not by_sha:
    raise SystemExit(0)

candidates = list(by_sha.items())
expiry_by_sha = {}

def parse_enddate(raw_value):
    s = raw_value.strip()
    if s.endswith(" GMT") or s.endswith(" UTC"):
        try:
            dt = datetime.datetime.strptime(s[:-4].strip(), "%b %d %H:%M:%S %Y")
            return int(dt.replace(tzinfo=datetime.timezone.utc).timestamp())
        except Exception:
            pass
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return None

try:
    certs_out = subprocess.check_output(
        ["security", "find-certificate", "-a", "-Z", "-p"],
        text=True,
        stderr=subprocess.DEVNULL,
    )
    for block in re.split(r"(?=SHA-1 hash:\s*)", certs_out):
        mh = re.search(r"SHA-1 hash:\s*([0-9A-Fa-f]{40})", block)
        mp = re.search(
            r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
            block,
            re.S,
        )
        if not (mh and mp):
            continue
        sha1 = mh.group(1).upper()
        if sha1 not in by_sha:
            continue
        res = subprocess.run(
            ["openssl", "x509", "-noout", "-enddate"],
            input=mp.group(0),
            text=True,
            capture_output=True,
        )
        if res.returncode != 0:
            continue
        me = re.search(r"notAfter=(.+)", res.stdout)
        if not me:
            continue
        ts = parse_enddate(me.group(1))
        if ts is not None:
            expiry_by_sha[sha1] = ts
except Exception:
    pass

# Prefer Developer ID Application (2) > Apple Development (1) > other (0),
# then latest expiration date, then lexicographically first SHA-1.
candidates.sort(key=lambda item: (-item[1], -expiry_by_sha.get(item[0], -1), item[0]))
print(candidates[0][0])
PY
        )"
    else
        selected="$(
            printf '%s\n' "$identities" | sed -nE 's/^[[:space:]]*[0-9]+\)[[:space:]]+([0-9A-Fa-f]{40})[[:space:]]+"Developer ID Application.*/\1/p' | head -n 1
        )"
        if [ -z "$selected" ]; then
            selected="$(
                printf '%s\n' "$identities" | sed -nE 's/^[[:space:]]*[0-9]+\)[[:space:]]+([0-9A-Fa-f]{40})[[:space:]]+"Apple Development.*/\1/p' | head -n 1
            )"
        fi
        if [ -z "$selected" ]; then
            selected="$(
                printf '%s\n' "$identities" | sed -nE 's/^[[:space:]]*[0-9]+\)[[:space:]]+([0-9A-Fa-f]{40})[[:space:]]+".*/\1/p' | head -n 1
            )"
        fi
    fi

    if [ -n "$selected" ]; then
        printf '%s\n' "$selected"
    else
        printf '%s\n' "-"
    fi
}

build_app() {
    echo "== compiling $APP_NAME ($HOST_ARCH) =="
    mkdir -p "$BUILD_DIR"
    swiftc -O -target "$TARGET_TRIPLE" \
        -framework WebKit \
        -o "$BUILD_DIR/$APP_NAME" \
        "${HUD_SOURCES[@]}" Sources/AppMain.swift

    echo "== assembling $APP_NAME.app =="
    rm -rf "$APP_DIR"
    mkdir -p "$APP_DIR/Contents/MacOS"
    cp "$BUILD_DIR/$APP_NAME" "$APP_DIR/Contents/MacOS/$APP_NAME"
    export_registry "$APP_DIR/Contents/Resources"
    cp Info.plist "$APP_DIR/Contents/Info.plist"

    local sign_id
    sign_id="$(resolve_sign_identity)"
    if [ "$sign_id" = "-" ]; then
        echo "== codesign (ad-hoc) =="
        codesign --force --sign - "$APP_DIR" >/dev/null
        codesign --verify --deep --strict "$APP_DIR"
        echo "signed ad-hoc: $APP_DIR"
    else
        echo "== codesign (stable certificate) =="
        codesign --force --sign "$sign_id" "$APP_DIR" >/dev/null
        codesign --verify --deep --strict "$APP_DIR"
        echo "signed with stable certificate: $APP_DIR"
    fi
    echo "built: $APP_DIR"
}

install_app() {
    local install_root="${AIQUOTA_APP_DIR:-/Applications}"
    echo "== installing to $install_root/$APP_NAME.app =="
    mkdir -p "$install_root"
    rm -rf "$install_root/$APP_NAME.app"
    cp -R "$APP_DIR" "$install_root/$APP_NAME.app"
    echo "installed: $install_root/$APP_NAME.app"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    case "${1:-}" in
        --test)
            run_tests
            ;;
        --install)
            run_tests
            build_app
            install_app
            ;;
        "")
            build_app
            ;;
        *)
            echo "usage: $0 [--install] [--test]" >&2
            exit 64
            ;;
    esac
fi
