#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
dest="$HOME/.local/share/ai-quota-daemon"
bin="$HOME/.local/bin"
mkdir -p "$dest/ai_quota_daemon/providers" "$bin"
install -m 644 ai_quota_daemon/*.py "$dest/ai_quota_daemon/"
for module in ai_quota_daemon/providers/*.py; do
    [[ -f "$module" && ! -L "$module" ]] || continue
    install -m 644 "$module" "$dest/ai_quota_daemon/providers/"
done
install -m 755 ai-quota-daemon "$dest/"
ln -sfn "$dest/ai-quota-daemon" "$bin/ai-quota-daemon"
