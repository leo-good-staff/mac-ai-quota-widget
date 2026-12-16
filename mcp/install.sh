#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
py="${PYTHON_BIN:-$(command -v python3)}"
dest="$HOME/.local/share/ai-quota-mcp"
link="$HOME/.local/bin/ai-quota-mcp"
"$py" -c 'import sys; assert sys.version_info >= (3,11), "Python 3.11+ required"'
mkdir -p "$dest/ai_quota_mcp" "$(dirname "$link")"
install -m 644 ai_quota_mcp/*.py "$dest/ai_quota_mcp/"
"$py" - "$dest" "$link" <<'PY'
import sys,json,pathlib,shlex
dest,link=sys.argv[1:]
exe=pathlib.Path(dest)/"ai-quota-mcp"
exe.write_text("#!"+sys.executable+"\n"+pathlib.Path("ai-quota-mcp").read_text().split("\n",1)[1])
exe.chmod(0o755)
print("Claude Desktop / Cursor (JSON)")
print(json.dumps({"mcpServers":{"ai-quota":{"command":link}}},ensure_ascii=False,indent=2))
print("Claude Code\nclaude mcp add --transport stdio ai-quota --",shlex.quote(link))
print("Codex (~/.codex/config.toml)\n[mcp_servers.ai-quota]\ncommand =",json.dumps(link,ensure_ascii=False))
PY
ln -sfn "$dest/ai-quota-mcp" "$link"
