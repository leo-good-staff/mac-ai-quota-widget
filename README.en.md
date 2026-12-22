<div align="center">

# AIQuotaHUD · mac-ai-quota-widget

**Track AI quotas from the macOS menu bar. See the lowest remaining quota and its reset time, or refresh all channels without expanding the HUD.**

![macOS 14+](https://img.shields.io/badge/macOS-14%2B-111827?style=flat-square&logo=apple&logoColor=white)
![Architecture](https://img.shields.io/badge/Arch-Apple%20Silicon%20%26%20Intel-2563EB?style=flat-square)
![Stack](https://img.shields.io/badge/Stack-SwiftUI%20%2B%20Python%203.11%2B-0EA5E9?style=flat-square)
![Zero Telemetry](https://img.shields.io/badge/Privacy-Zero%20Telemetry-10B981?style=flat-square)
![MCP & Skill](https://img.shields.io/badge/AI%20Native-MCP%20%26%20Skill-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-64748B?style=flat-square)

[简体中文](README.md) | English

[Quick start](#quick-start) · [Reading the rings](#reading-the-rings) · [Layout and icons](#layout-and-icons) · [Providers](#supported-providers) · [Toolbox and MCP](#extensible-toolbox-and-ai-native-workflow) · [Architecture](#architecture--plugin-ecosystem) · [Shortcuts](#keyboard-shortcuts)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.png">
  <img src="docs/assets/hero-showcase.png" width="600" alt="Seven quota cards in three columns with percentages, resets and credits">
</picture>

<sub>Actual Chinese UI with simulated data throughout. Six built-in providers can show seven cards because Antigravity separates Gemini and Claude.</sub>

</div>

## Quick Start

> Requires macOS 14+, Xcode Command Line Tools (`xcode-select --install` for `swiftc`), Python `>= 3.11` (`rich` is required for `ai-quota-tui`, e.g. `pip install rich`).

```bash
git clone https://github.com/leo-good-staff/mac-ai-quota-widget.git
cd mac-ai-quota-widget
./install.sh
```

The installer sets up the collector (`ai-quota-daemon`), the native HUD (`/Applications/AIQuotaHUD.app`) and the terminal dashboard (`ai-quota-tui`). User LaunchAgents start the collector and HUD at login.

1. **Click the menu bar icon** to show or hide the HUD. Sign in to your providers, then click refresh. Unconfigured channels stay hidden. Right-click the icon to connect WorkBuddy.
2. **Click the up arrow** at the top right to collapse the HUD. Hover over a ring for details, click the refresh button to update all channels or click the down arrow to expand.
3. **Choose 编辑布局 (Edit layout)** to arrange cards. Run `ai-quota-tui --once` to see the same local snapshot in your terminal.

**Upgrading from an older version?** Run `./install.sh` from the updated checkout to upgrade the collector, HUD and terminal dashboard together. Add `--with-mcp` if you use MCP. Reopen the terminal dashboard, restart any connected MCP server and refresh once to load the new channel definitions.

<details>
<summary>Installer options and uninstall commands</summary>

| Flag | Description |
|---|---|
| `./install.sh` | Core suite only (`daemon` + `HUD` + `TUI`) |
| `--with-mcp` | Also install the zero-dependency stdio MCP server (`~/.local/bin/ai-quota-mcp`) |
| `--with-skill` | Install the Agent Skill to `~/.agents/skills/mac-ai-quota-widget` (override with `--skill-dir`) |
| `--all` | Install core suite + MCP + Agent Skill |
| `--with-ao-bridge` | Install optional multi-role model routing bridge (requires local pool config) |
| `--dry-run` | Preview planned steps without modifying the system |

```bash
# Remove LaunchAgents, AIQuotaHUD.app, MCP, and symlinks (preserves ~/.config/ai-quota-hud/)
./uninstall.sh

# Also remove configuration and local snapshots in ~/.config/ai-quota-hud/
./uninstall.sh --purge-config
```

The additional cleanup by `--purge-config` is limited to the directory above. Custom icons and layout preferences are stored separately on this Mac.

</details>

## Reading the rings

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/quota-hover-dark.png">
  <img src="docs/assets/quota-hover.png" width="480" alt="Seven rings with a refresh button. Kimi has 24% left in its five-hour window, which resets at 11:55 on December 19.">
</picture>
</p>

**Why does Kimi show `5h 24%` and `11:55`?** Kimi has 68% left for the month, 54% for the week and 24% for five hours. Each ring shows the lowest valid percentage and the local reset time (`HH:mm`) for **that same window**. The first declared window wins a tie.

- **Hover for details.** The card shows each window’s remaining quota and reset time (`MM-dd HH:mm`), plus credits when available. Here the five-hour window resets at `12-19 11:55`. Missing or invalid times are omitted. The ring never borrows a time from another window.
- **Refresh in place.** Click the refresh button on the right to update all channels without expanding. The button spins and ignores further clicks until the refresh finishes. If automatic polling is paused, a manual refresh won’t resume it.
- **Window labels.** Monthly (月) is purple, weekly (周) blue, daily (日) teal and five-hour (`5h`) pink. Plugins can define other windows. In the expanded HUD, scroll horizontally on cards with more than three gauges.
- **Arc color shows how much remains.** Green starts at 50%, orange at 20% and red covers positive values below 20%. An empty gray ring with `0%` means exhausted. A dashed ring with `—` means no valid reading. Tiny positive values display as `<0.1%`.
- **Seven slots follow your saved card order.** With more than seven channels, the first six keep their rings. Hover over `+N` in the last slot to see each remaining channel’s lowest quota and its reset time when available.

## Layout and icons

Choose **编辑布局** (Edit layout), then **二列** (two columns) or **三列** (three). Choose **新建组** (New group), confirm a name and drag cards to reorder them or move them between groups. The blue line marks where the card will land. **完成** saves locally, **撤销** undoes one step and **取消** discards the edit. Narrow screens temporarily use two columns.

<p align="center">
<picture>
  <img src="docs/assets/layout-editor.png" width="560" alt="Dragging Kimi into the 常用助手 group. The blue line marks the position before Gemini.">
</picture>
</p>

Right-click the menu bar icon and open **采集设置 → 渠道设置** (Collection settings → Channel settings). Click an icon to select a local PNG or JPEG up to 5 MiB and 4096 pixels on its longest side. Your image overrides the plugin icon for that channel. Gemini and Claude have separate icons. Reset restores the default for just that channel. For polling changes, click **保存采集设置** (Save collection settings).

<details>
<summary>Show the per-channel icon controls</summary>

<p align="center">
  <img src="docs/assets/settings.png" width="390" alt="Collection settings with separate icons for Gemini and Claude">
</p>

</details>

## Supported Providers

`ai-quota-daemon` detects local sign-ins and command-line tools. These six providers are built in. The windows shown depend on what each service returns.

| Provider | Detection Source | Displayed Windows & Credits |
|---|---|---|
| **Codex** | `~/.codex/auth.json` | Usually 5h / weekly, also recognizes daily or monthly windows |
| **Antigravity (Gemini / Claude)** | `agy` CLI (`$AGY_BIN` / `PATH` / `~/.local/bin/agy`) | Dual cards for Gemini & Claude (5h / weekly) |
| **Kimi** | `~/.kimi/credentials/kimi-code.json` (auto-refresh supported) | Shared monthly / weekly / daily / 5h balances and their reset times |
| **Alibaba Bailian (Token Plan)** | `bl` CLI (`$BL_BIN` / `PATH` / `~/.local/bin/bl`) | Monthly / weekly / 5h remaining % and credits when available |
| **MiniMax** | `$MINIMAX_CODING_API_KEY` / `~/.config/ai-quota-hud/minimax.json` / `~/.kimi/config.toml` | Weekly / 5h quotas & reset times |
| **WorkBuddy** | Built-in WKWebView sign-in via menu bar / Toolbox | Monthly credits (remaining / total) & reset date |

Kimi reports a shared monthly limit for Kimi and Kimi Code. The monthly gauge uses `usages.limit_month_total` from `/coding/v1/usages`, with `(1 - used_ratio) × 100%` remaining. Its reset time comes only from that entry’s `reset_time` and stays blank if missing or invalid. The `limit_month_code` breakdown is already included and never counts as a separate limit.

If the total is invalid or only the Code breakdown is present, valid weekly, 5h, and other returned windows remain visible. Neither a previous monthly gauge nor the web coding quota fills that gap. When both shared monthly fields are absent, the collector still accepts legacy monthly windows from the same API response. Failed requests keep the prior timestamp and flag the error.

Matching weekly and 5h reset times cannot establish that a local snapshot belongs to the current account. The collector no longer reads `kimi-monthly-source.json` or its target files and leaves them in place. Users who relied on those files will see no monthly gauge until the API reports a valid monthly window.

---

## Extensible Toolbox and AI-Native Workflow

<p align="center">
<picture>
  <img src="docs/assets/toolbox-showcase.png" width="390" alt="Toolbox with two-factor codes, WorkBuddy sign-in, collection settings and sample tools">
</picture>
</p>

- `native` includes **2FA TOTP** (shared securely via macOS Keychain), **WorkBuddy sign-in** and **collection settings**.
- `web_url` embeds a web page with optional health checks (`healthUrl`) and auto-launch (`startCmd`).
- `web_bundle` runs local HTML/JS apps under `aihud-bundle://` with `window.AIHUD` theme and clipboard bridge.
- `command` renders a script’s `CommandCardPayload` JSON as native metric tiles, progress bars, status badges, and action buttons.

### Adding tools with MCP and the Agent Skill

Run `./install.sh --with-mcp --with-skill` to install the Model Context Protocol (MCP) server and Agent Skill. Configure a client to use **8 MCP tools** (`quota_status`, `quota_refresh`, `toolbox_list`, `toolbox_scaffold`, `toolbox_validate`, `toolbox_add`, `toolbox_update`, `toolbox_remove`) to scaffold, test-run, and register custom tools.

> Try asking your assistant to create a Docker status card, validate it and add it to the toolbox.

<details>
<summary>MCP client configuration (Claude Desktop / Cursor / Claude Code / Codex)</summary>

Use the configuration for your client after running `./install.sh --with-mcp` or `bash mcp/install.sh`. If the client does not expand `~`, use the absolute path printed by the installer.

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

The SwiftUI HUD, Rich terminal dashboard and MCP server read the same local snapshot. Automatic polling pauses when the screen locks. Failed probes can retain the last reading and mark it stale. When the optional routing bridge is online, the overview can show a separate routing card. It takes no ring slot.

```mermaid
flowchart TB
    subgraph Providers["Provider Plugins (Auto-Detected)"]
        P1["Codex"]
        P2["Antigravity<br/>(Gemini / Claude)"]
        P3["Kimi"]
        P4["Bailian"]
        P5["MiniMax"]
        P6["WorkBuddy"]
        P7["Custom plugin (optional)"]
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

### Adding a provider

Add one reviewed Python file to the [providers package](daemon/ai_quota_daemon/providers/). The collector discovers modules directly in this package at startup. Plugins run with the collector’s permissions, so install only code you trust.

A plugin can define multiple channels, each with its own name, ordered windows and default icon. The HUD and terminal read these declarations from `provider_registry` in the snapshot. MCP also recognizes custom windows. Once all components are up to date, install the new module, restart the collector and refresh. No HUD rebuild is needed. See the [contribution guide](CONTRIBUTING.md) and [two-channel example](daemon/tests/fixtures/orbit.py).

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
- **Terminal dashboard (`ai-quota-tui`)** — `--once` for one frame · `--compact` for compact mode · `r` reload snapshot · `R` probe all providers · `p` pause/resume auto-refresh · `s` open/close the Collection Settings panel (`↑`/`↓` or `j`/`k` select row, `-`/`+` or `[`/`]` adjust, `l`/`Space` cycle through the provider’s polling lanes, `r`/`0` restore defaults, `s`/`Esc` back) · `v` compact/full view · `Tab` / `[` / `]` switch routing tabs & pools (when bridge is active) · `q` / `Esc` quit.

</details>

## Hot Collection Config (`~/.config/ai-quota-hud/daemon-config.json`)

Polling lanes and intervals (`polling_lanes`), provider assignments (`provider_lanes`), timeouts and retries live in one hot-reloadable file. The daemon exports `provider_registry` in each snapshot so HUD and TUI sync dynamically with registered plugins, and re-reads the config between polls. **Changing polling settings requires no LaunchAgent restart.**

```bash
ai-quota-daemon config get                                   # merged effective config + file path
ai-quota-daemon config set --fast-interval 240 \
    --timeout antigravity=50 --retry kimi=2 \
    --lane bailian=slow                                      # validated, atomic write (0700 dir / 0600 file)
ai-quota-daemon config reset                                 # back to defaults
```

- Defaults: fast lane 300s, slow lane 600s; Antigravity defaults to the slow lane (45s timeout, 1 retry), other providers default to the fast lane (15s timeout, Bailian 30s, 0 retries), and new plugins auto-register from `provider_registry`.
- Ranges: 60–7200s for every lane, 5–180s for timeouts and 0–3 retries. Providers accept aliases (`agy` / `bailian` / `codebuddy` / `kimi-code`) plus any valid plugin ID.
- In the HUD’s Collection Settings, add, rename or delete lanes, adjust intervals, choose a lane from each provider’s dropdown and save. All channels from the same provider share one polling schedule.
- Press `s` in the TUI to adjust intervals or assign lanes. On the command line, run `ai-quota-daemon config get` to find lane IDs, then `ai-quota-daemon config set --lane PROVIDER=LANE_ID` to assign an existing lane. Restoring defaults resets the list to fast and slow.
- All three interfaces share the `daemon-config.json.lock` file lock. Unknown keys are preserved and a corrupt JSON file is never overwritten.

## Privacy & Security

1. **Local execution.** Snapshots stay on your Mac. The app sends no telemetry. Quota checks contact the relevant providers, and external pages and scripts may use the network.
2. **Least-Privilege Persistence**: Snapshots and sessions are written atomically (`0700` dir / `0600` file) under `~/.config/ai-quota-hud/`.
3. **Keychain Storage**: 2FA TOTP secrets are stored in macOS Keychain with in-session memory caching to minimize prompts.
4. **Redaction & Sandbox**: Error logs redact credentials automatically, and `web_bundle` pages are strictly confined to their bundle root via `aihud-bundle://`.

## License

Licensed under the [MIT License](LICENSE).
