#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
dest="$HOME/.local/share/ai-quota-daemon"
bin="$HOME/.local/bin"
mkdir -p "$dest/ai_quota_daemon/providers" "$bin"
install -m 644 ai_quota_daemon/*.py "$dest/ai_quota_daemon/"
install -m 644 ai_quota_daemon/providers/*.py "$dest/ai_quota_daemon/providers/"
install -m 755 ai-quota-daemon "$dest/"
ln -sfn "$dest/ai-quota-daemon" "$bin/ai-quota-daemon"
