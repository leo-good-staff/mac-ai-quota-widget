<div align="center">

# AIQuotaHUD · mac-ai-quota-widget

**Native macOS Multi-Provider AI Quota Menu Bar HUD · Terminal TUI · 2FA & Heterogeneous Toolbox · AI-Native MCP & Skill**

![macOS 14+](https://img.shields.io/badge/macOS-14%2B-111827?style=flat-square&logo=apple&logoColor=white)
![Architecture](https://img.shields.io/badge/Arch-Apple%20Silicon%20%26%20Intel-2563EB?style=flat-square)
![Stack](https://img.shields.io/badge/Stack-SwiftUI%20%2B%20Python%203.11%2B-0EA5E9?style=flat-square)
![Zero Telemetry](https://img.shields.io/badge/Privacy-Zero%20Telemetry-10B981?style=flat-square)
![MCP & Skill](https://img.shields.io/badge/AI%20Native-MCP%20%26%20Skill-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-64748B?style=flat-square)

[Highlights](#highlights) · [Quick Start](#quick-start) · [Providers](#supported-providers) · [Toolbox & AI Workflow](#extensible-toolbox-and-ai-native-workflow) · [Architecture](#architecture--plugin-ecosystem) · [Shortcuts & Privacy](#keyboard-shortcuts)

[简体中文](README.md) | English

<br>

![AIQuotaHUD Showcase](docs/assets/hero-showcase.png)

</div>

---

## Highlights

- **Standalone Native Dual UI**: A SwiftUI + AppKit menu bar HUD (`AIQuotaHUD.app`) and a Rich terminal dashboard (`ai-quota-tui`) reading the same local atomic snapshot — zero external quota apps required, native on both Apple Silicon and Intel Macs.
- **Auto-Discovery Across 6 AI Providers**: Automatically detects local CLI tools and credentials, hiding unconfigured providers cleanly; includes anti-degradation guards, stale-data protection, and automatic pause on screen lock.
- **Built-in 2FA & 4-Runtime Heterogeneous Toolbox**: Ships with macOS Keychain-backed 2FA TOTP codes and WorkBuddy in-app sign-in, plus support for external web apps (`web_url`), sandboxed local HTML bundles (`web_bundle`), and lightweight script cards (`command`).
- **AI-Native Extensions (MCP + Skill)**: Connect directly to Claude Code, Codex, Cursor, or Claude Desktop via a zero-dependency local stdio MCP server to query quotas or let AI scaffold, validate, and register new desktop tools.

---

## Quick Start

> **Requirements**: macOS 14+, Xcode Command Line Tools (`xcode-select --install` for `swiftc`), Python `>= 3.11` (`rich` is required for `ai-quota-tui`, e.g. `pip install rich`).

```bash
git clone https://github.com/leo-good-staff/mac-ai-quota-widget.git
cd mac-ai-quota-widget
./install.sh
```

By default, `./install.sh` installs the standalone collector (`ai-quota-daemon`), builds and signs `/Applications/AIQuotaHUD.app`, installs `ai-quota-tui`, and registers user `LaunchAgent` jobs.

### Installer Options

| Flag | Description |
|---|---|
| `./install.sh` | Core suite only (`daemon` + `HUD` + `TUI`) |
| `--with-mcp` | Also install the zero-dependency stdio MCP server (`~/.local/bin/ai-quota-mcp`) |
| `--with-skill` | Install the Agent Skill to `~/.agents/skills/mac-ai-quota-widget` (override with `--skill-dir`) |
| `--all` | Install core suite + MCP + Agent Skill |
| `--with-ao-bridge` | Install optional multi-role model routing bridge (requires local pool config) |
| `--dry-run` | Preview planned steps without modifying the system |

<details>
<summary>Uninstall & Clean Purge</summary>

```bash
# Remove LaunchAgents, AIQuotaHUD.app, MCP, and symlinks (preserves ~/.config/ai-quota-hud/)
./uninstall.sh

# Remove everything including local snapshots, toolbox registry, and sessions
./uninstall.sh --purge-config
```

</details>

---

## Supported Providers

`ai-quota-daemon` discovers configured local credentials and CLI binaries automatically (unconfigured providers remain hidden):

| Provider | Detection Source | Displayed Windows & Credits |
|---|---|---|
| **Codex** | `~/.codex/auth.json` | 5h / weekly remaining % and reset time |
| **Antigravity (Gemini / Claude)** | `agy` CLI (`$AGY_BIN` / `PATH` / `~/.local/bin/agy`) | Dual cards for Gemini & Claude (5h / weekly) |
| **Kimi** | `~/.kimi/credentials/kimi-code.json` (auto-refresh supported) | Monthly / weekly / 5h quotas & reset times |
| **Alibaba Bailian (Token Plan)** | `bl` CLI (`$BL_BIN` / `PATH` / `~/.local/bin/bl`) | Monthly remaining % & total credit balance |
| **MiniMax** | `$MINIMAX_CODING_API_KEY` / `~/.config/ai-quota-hud/minimax.json` / `~/.kimi/config.toml` | Weekly / 5h quotas & reset times |
| **WorkBuddy** | Built-in WKWebView sign-in via menu bar / Toolbox | Monthly credits (remaining / total) & reset date |

---

## Extensible Toolbox and AI-Native Workflow

<div align="center">

![Toolbox Showcase](docs/assets/toolbox-showcase.png)

</div>

`AIQuotaHUD` cleanly separates high-frequency status monitoring from on-demand utilities:

- **Main Dashboard Cards**: Displays live provider quota rings; optional routing status cards appear automatically only when the optional routing bridge is installed and running.
- **Toolbox Subpage (4 Runtimes)**:
  - `native`: Built-in **2FA TOTP** (shared securely via macOS Keychain) and **WorkBuddy Sign-in**.
  - `web_url`: Embedded web view with optional health checks (`healthUrl`) and auto-launch (`startCmd`).
  - `web_bundle`: Local static HTML/JS apps sandboxed under `aihud-bundle://` with `window.AIHUD` theme and clipboard bridge.
  - `command`: Any script emitting compact `CommandCardPayload` JSON renders into native metric tiles, progress bars, status badges, and action buttons.

### MCP + Skill Closed Loop

With `--with-mcp --with-skill`, AI coding assistants gain **8 MCP tools** (`quota_status`, `quota_refresh`, `toolbox_list`, `toolbox_scaffold`, `toolbox_validate`, `toolbox_add`, `toolbox_update`, `toolbox_remove`) to scaffold, test-run, and register custom tools end-to-end.

<details>
<summary>Ready-to-Paste MCP Configs (Claude Desktop / Cursor / Claude Code / Codex)</summary>

**Claude Desktop / Cursor (JSON)**
```json
{
  "mcpServers": {
    "ai-quota": {
      "command": "~/.local/bin/ai-quota-mcp"
    }
  }
}
```

**Claude Code (CLI)**
```bash
claude mcp add --transport stdio ai-quota -- ~/.local/bin/ai-quota-mcp
```

**Codex (`~/.codex/config.toml`)**
```toml
[mcp_servers.ai-quota]
command = "$HOME/.local/bin/ai-quota-mcp" # Replace with the absolute path printed by bash mcp/install.sh
```

</details>

---

## Architecture & Plugin Ecosystem

```mermaid
flowchart TB
    subgraph Providers["6 Orthogonal Provider Plugins (Auto-Detected)"]
        P1["Codex"]
        P2["Antigravity<br/>(Gemini / Claude)"]
        P3["Kimi"]
        P4["Bailian"]
        P5["MiniMax"]
        P6["WorkBuddy"]
    end

    Daemon["ai-quota-daemon<br/>Concurrent Scheduler · Anti-Degradation · Lock-Screen Pause"]
    Snap["~/.config/ai-quota-hud/quota-snapshot.json<br/>(v2 Atomic Snapshot · 0600)"]

    subgraph Views["Native Dual UIs & AI Interface"]
        HUD["AIQuotaHUD.app<br/>SwiftUI Menu Bar HUD · Toolbox"]
        TUI["ai-quota-tui<br/>Rich Terminal Dashboard"]
        MCP["ai-quota-mcp<br/>stdio MCP Server"]
    end

    Bridge["plugins/ao-bridge<br/>(Optional Routing Plugin)"]

    Providers --> Daemon --> Snap
    Snap --> HUD
    Snap --> TUI
    Snap --> MCP
    Bridge -. "Optional /v1/snapshot" .-> HUD
    Bridge -. "Optional /v1/snapshot" .-> TUI
```

| Module | Purpose | Documentation |
|---|---|---|
| **AO Routing Bridge** | Optional multi-role model pool & pacing preview | [plugins/ao-bridge/README.md](plugins/ao-bridge/README.md) |
| **MCP Server** | Zero-dependency Python stdlib JSON-RPC 2.0 server | [mcp/README.md](mcp/README.md) |
| **Agent Skill & Tool Dev** | `CommandCardPayload`, `window.AIHUD`, and starter templates | [SKILL.md](skills/mac-ai-quota-widget/SKILL.md) · [tool-development.md](skills/mac-ai-quota-widget/references/tool-development.md) |
| **Contributing** | Add provider cards, optional plugins, or toolbox templates | [CONTRIBUTING.md](CONTRIBUTING.md) · [docs/README.md](docs/README.md) |

---

## Keyboard Shortcuts

<details>
<summary>Menu Bar HUD & Terminal TUI Controls</summary>

- **Menu Bar HUD (`AIQuotaHUD.app`)**: Left-click icon to toggle popover; right-click icon or card to stream-refresh, pause/resume auto-refresh, open Toolbox / 2FA / Collection Settings, sign in to WorkBuddy, launch TUI, snap under menu bar, or toggle desktop/always-on-top pinning.
- **Terminal TUI (`ai-quota-tui`)**: `r` reload snapshot · `R` probe all providers · `p` pause/resume auto-refresh · `s` open/close the Collection Settings panel (`↑`/`↓` or `j`/`k` select row, `-`/`+` or `[`/`]` adjust, `l`/`Space` toggle fast/slow lane, `r`/`0` restore defaults, `s`/`Esc` back) · `v` compact/full view · `Tab` / `[` / `]` switch routing tabs & pools (when bridge is active) · `q` / `Esc` quit.

</details>

## Hot Collection Config (`~/.config/ai-quota-hud/daemon-config.json`)

Poll intervals, per-provider fast/slow lane assignments (`provider_lanes`), and per-provider timeouts live in one hot-reloadable file. The daemon exports `provider_registry` in each snapshot so HUD and TUI sync dynamically with registered plugins, and re-reads config while waiting so **changes apply immediately without restarting the LaunchAgent**.

```bash
ai-quota-daemon config get                                   # merged effective config + file path
ai-quota-daemon config set --fast-interval 240 \
    --timeout antigravity=50 --retry kimi=2 \
    --lane bailian=slow                                      # validated, atomic write (0700 dir / 0600 file)
ai-quota-daemon config reset                                 # back to defaults
```

- Defaults: fast lane 300s, slow lane 600s; Antigravity defaults to the slow lane (45s timeout, 1 retry), other providers default to the fast lane (15s timeout, Bailian 30s, 0 retries), and new plugins auto-register from `provider_registry`.
- Ranges: fast 60–3600s, slow 60–7200s, timeout 5–180s, retries 0–3, lane `fast` / `slow`; providers accept aliases (`agy` / `bailian` / `codebuddy` / `kimi-code`) plus any valid plugin ID.
- The HUD Collection Settings page (toolbox built-in row or context menu, with one-click fast/slow lane pill), the TUI `s` panel, and the CLI subcommand all share one `daemon-config.json.lock` flock. Unknown keys are preserved and a corrupt JSON file is never overwritten.

## Privacy & Security

1. **100% Local Execution**: All probing, caching, and UI rendering happen locally with zero telemetry.
2. **Least-Privilege Persistence**: Snapshots and sessions are written atomically (`0700` dir / `0600` file) under `~/.config/ai-quota-hud/`.
3. **Keychain Storage**: 2FA TOTP secrets are stored in macOS Keychain with in-session memory caching to minimize prompts.
4. **Redaction & Sandbox**: Error logs redact credentials automatically, and `web_bundle` pages are strictly confined to their bundle root via `aihud-bundle://`.

## License

Licensed under the [MIT License](LICENSE).
