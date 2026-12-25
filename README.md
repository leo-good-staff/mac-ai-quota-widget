<div align="center">

# AIQuotaHUD · mac-ai-quota-widget

**Track AI quotas from the macOS menu bar with concentric multi-period rings, customizable period colors, and custom polling lanes.**

![macOS 14+](https://img.shields.io/badge/macOS-14%2B-111827?style=flat-square&logo=apple&logoColor=white)
![Architecture](https://img.shields.io/badge/Arch-Apple%20Silicon%20%26%20Intel-2563EB?style=flat-square)
![Stack](https://img.shields.io/badge/Stack-SwiftUI%20%2B%20Python%203.11%2B-0EA5E9?style=flat-square)
![Zero Telemetry](https://img.shields.io/badge/Privacy-Zero%20Telemetry-10B981?style=flat-square)
![MCP & Skill](https://img.shields.io/badge/AI%20Native-MCP%20%26%20Skill-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-64748B?style=flat-square)

**English** | [简体中文](README.zh-CN.md)

[Quick start](#quick-start) · [Reading the rings](#reading-the-rings) · [Period colors](#period-colors) · [Polling lanes](#custom-polling-lanes) · [Layout & icons](#layout-and-icons) · [Providers](#supported-providers) · [Multi-account & bridge updates](#multi-account--reliability-updates) · [Toolbox & MCP](#extensible-toolbox-and-ai-native-workflow) · [Architecture](#architecture--plugin-ecosystem) · [Shortcuts](#keyboard-shortcuts)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/capsule-cycles-dark.png">
  <img src="docs/assets/capsule-cycles-light.png" width="460" alt="Collapsed capsule bar showing seven slots with concentric period rings, lowest remaining percentages colored by warning threshold, and local reset times">
</picture>

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.png">
  <img src="docs/assets/hero-showcase.png" width="560" alt="Seven quota cards in three columns with percentages, resets and credits">
</picture>

<sub>Screenshots show the actual Chinese UI with simulated data (English-first applies to documentation only). Top: collapsed capsule with default concentric period rings. Bottom: expanded overview with six built-in providers shown as seven cards because Antigravity separates Gemini and Claude.</sub>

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
2. **Click the up arrow** at the top right to collapse the HUD into the concentric-ring capsule. Hover over a ring for details, click the refresh button to update all channels in place, or click the down arrow to expand.
3. **Choose 编辑布局 (Edit layout)** to arrange cards. Open **采集设置 (Collection settings)** from the right-click menu or Toolbox to customize period colors, channel icons, and custom polling lanes. Run `ai-quota-tui --once` to see the same local snapshot in your terminal.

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

The additional cleanup by `--purge-config` is limited to the directory above. Custom icons, period colors, and layout preferences are stored separately on this Mac.

</details>

## Reading the rings

In the **collapsed capsule** (top hero screenshot), each channel slot stacks **up to 3 concentric rings** (outer to inner), one per quota period. By contrast, the **expanded overview cards** show a separate 270° gauge per period colored by remaining percentage.

- **Period color vs. warning color (kept strictly separate).**
  - **Concentric arcs and period labels** use the **period color** so you can tell windows apart at a glance: built-in adaptive defaults are purple for monthly (`月`), blue for weekly (`周`), teal for daily (`日`), magenta/pink for hour windows (`5h`, etc.), and neutral gray for other custom periods.
  - **Percentage warning colors** apply separately to the **percentage text** under each ring and the **status dots** in the hover card (plus the `+N` overflow count): green at `50%` or above, orange from `20%` to below `50%`, and red for positive values below `20%`. Customizing period colors never alters warning thresholds or warning colors.
- **Ring order and the 3-ring cap.** Known windows (`month`, `week`, `day`, `<N>h`) sort from longest on the outside to shortest on the inside; custom periods keep their declared positions. If a channel has more than three periods, up to three appear on the rings—prioritizing `month`, `week`, and the lowest remaining period—while hovering always shows the full list.
- **Lowest remaining and its reset time.** The caption below each ring picks the period with the lowest valid remaining percentage (first declared period on ties) and displays that **same** window’s local reset time (`HH:mm`). In the default capsule screenshot above:
  - **Codex** stacks three rings (`月` outer, `周` middle, `5h` inner) and displays `周 28%` (blue label, orange warning value) with `00:00`.
  - **Claude** stacks two rings (`周`, `5h`) and displays `5h 12%` (magenta label, red warning value) with `07:09`.
  - **Gemini** shows one ring (`日`) with `日 5.5%` and `15:18`.
  - **Bailian** shows `周 43%` with a red alert dot at the top right and omits the reset line because no valid reset time is present. The ring never borrows a time from another window.
- **Exhausted, missing, and tiny values.** `0%` shows an empty gray track with `0%` in primary text color (like **Kimi** `月 0%` at `20:27` and **MiniMax** `5h 0%` at `11:45`). A channel with no valid reading shows a dashed gray track and `—` (like **WorkBuddy**). Positive values below `0.1%` display as `<0.1%`.
- **Up to seven slots and `+N` overflow.** Slots follow your saved card order. With more than seven channels, the first six keep their concentric rings and the last slot shows `+N`, colored by the lowest remaining warning threshold across the hidden channels. Hover over `+N` to list each hidden channel’s lowest quota and reset time.
- **Refresh in place.** Click the refresh button on the right to update all channels without expanding. The button spins and ignores further clicks until the refresh finishes. If automatic polling is paused, a manual refresh leaves it paused.

### Period colors

Open **采集设置 → 周期配色** (Collection settings → Period colors) to customize ring and label colors globally or override them for individual channels. Changes are stored locally in `~/Library/Application Support/AIQuotaHUD/period-colors.json` (`0700` dir / `0600` file, atomic replace), take effect **immediately** without clicking **保存采集设置**, and remain completely independent of polling configuration (`daemon-config.json`).

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/capsule-colors-dark.png">
  <img src="docs/assets/capsule-colors-light.png" width="460" alt="Collapsed capsule with custom period colors: week and day changed globally to green and Codex week overridden to magenta, while 28%, 12%, 5.5%, and 43% keep orange or red warning colors">
</picture>
</p>

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/quota-hover-dark.png">
  <img src="docs/assets/quota-hover.png" width="240" alt="Hover card for codex showing 5h 100%, week 28% resetting 01-02 00:00, and month 72%, with warning dots separate from custom period labels">
</picture>
</p>

<sub>Same simulated Codex reading across both images: <code>5h</code> <code>100%</code> (no reset time, omitted), <code>周</code> <code>28%</code> (<code>01-02 00:00</code>), and <code>月</code> <code>72%</code> (no reset time, omitted). Customized period colors (<code>周</code> and <code>日</code> globally green; Codex’s <code>周</code> overridden to magenta) change the rings and period labels only; percentage warning text (<code>28%</code>, <code>43%</code> orange; <code>12%</code>, <code>5.5%</code> red) and hover dots stay on the green/orange/red scale.</sub>

- **Global defaults.** Pick a color for any declared period across installed providers (`月`, `周`, `日`, `5h`, or custom plugin periods; scrolls when more than four exist).
- **Per-channel overrides.** Expand **按渠道单独覆盖** (`已改 X/Y`) to override individual channels independently—including separating Gemini and Claude under Antigravity. Precedence is **channel override → global custom color → built-in adaptive default**.
- **Reset controls.** Each customized period has an undo button; each modified channel offers **还原渠道** (Reset channel); **全部还原** (Reset all) clears every override (and also unlocks editing if the palette file is damaged).
- **Hover details.** Hovering any ring shows every declared period, its remaining %, warning dot, local `MM-dd HH:mm` reset time when valid, credits when available, stale state, and alert details. Customized period colors tint their period labels in the hover card (default uncustomized labels stay neutral gray) and update live even while the pointer stays still.

<details>
<summary>Show period color settings with per-channel override</summary>

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/settings-palette-dark.png">
  <img src="docs/assets/settings-palette-light.png" width="360" alt="Period color settings showing global period swatches, Reset all, and expanded per-channel overrides with Codex week overridden and Reset channel button">
</picture>
</p>

</details>

## Layout and icons

Choose **编辑布局** (Edit layout), then **二列** (two columns) or **三列** (three). Choose **新建组** (New group), confirm a name and drag cards to reorder them or move them between groups. The blue line marks where the card will land. **完成** saves locally, **撤销** undoes one step and **取消** discards the edit. Narrow screens temporarily use two columns.

<p align="center">
<picture>
  <img src="docs/assets/layout-editor.png" width="540" alt="Dragging Kimi into the 常用助手 group. The blue line marks the position before Gemini.">
</picture>
</p>

Right-click the menu bar icon and open **采集设置 → 渠道设置** (Collection settings → Channel settings). Click an icon to select a local PNG or JPEG up to 5 MiB and 4096 pixels on its longest side. Your image overrides the plugin icon for that channel and applies immediately on this Mac. Gemini and Claude have separate icons; the undo button restores the default for just that channel.

<details>
<summary>Show Collection settings with per-channel icons, lane dropdowns, and period colors</summary>

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/settings-dark.png">
  <img src="docs/assets/settings.png" width="360" alt="Collection settings showing fast and slow polling lanes, separate custom icons for Gemini and Claude with restore buttons, timeout and retry steppers, lane dropdowns, and default period colors">
</picture>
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

## Multi-Account & Reliability Updates

- **Independent multi-account collection (Codex & Antigravity).** `ai-quota-daemon` maintains a private local account registry separate from any legacy routing files, allowing multiple isolated Codex and Antigravity accounts with per-account selection in both `AIQuotaHUD.app` and `ai-quota-tui`. Removing an account revokes its snapshot entry before cleaning up local metadata (quarantining state on failure rather than falling back to stale readings). The HUD Account Manager page also supports inline `+ 添加账号` (with directory selection) and two-step `移除`. In the menu bar HUD, open Account Manager and choose Web Login (OAuth) or Terminal Login (device code) to add an isolated account in one click, or run `ai-quota-daemon accounts login --provider codex|antigravity --method browser|terminal` (choose one value from each pair).
- **Dynamic timeouts & non-blocking snapshots.** Default provider budgets are now **Codex `30s` / `1` retry**, **Antigravity `75s` / `1` retry**, and **Bailian `30s` / `0` retries** (with the previous `15s` Bailian fallback clamp removed); other built-in providers stay at `15s` / `0` retries. `AIQuotaHUD.app` computes its manual refresh deadline dynamically from the active config as `clamp(max(timeout × (retries + 1)) + 30s, 90s, 360s)`. In the optional `ao-bridge`, `GET /v1/snapshot` tracks post-build stamps for self-written files and performs byte/generation-idempotent cache writes to avoid rebuild loops, while external `account-links.json` updates still invalidate immediately.
- **Account-link routing & `codebuddy-cli` model discovery.** Optional `plugins/ao-bridge` supports verified bijective account links (`ao-pool.py accounts link/unlink`), passes real anonymous single-account quota readings through to unpaired default accounts without claiming pairing, hides raw automatic account hashes (such as `aoa_*`) on single-account HUD candidate rows while keeping aliases, organizations, strict bindings, and multi-account labels visible, and discovers `codebuddy-cli` models dynamically from the local CLI (`8s` timeout, `300s` success TTL cache) alongside non-blocking background catalog fetches on `GET /v1/pools`.

---

## Extensible Toolbox and AI-Native Workflow

<p align="center">
<picture>
  <img src="docs/assets/toolbox-showcase.png" width="360" alt="Toolbox with two-factor codes, WorkBuddy sign-in, collection settings and sample tools">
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

### Custom polling lanes

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/settings-reassign-dark.png">
  <img src="docs/assets/settings-reassign-light.png" width="360" alt="Collection settings showing a custom 60-minute hourly lane with Kimi assigned to it and an inline reassign prompt while deleting the slow lane">
</picture>
</p>

- **Defaults & ranges.** Out of the box there are two lanes: `fast` (`快通道`, 300s / 5 min) and `slow` (`慢通道`, 600s / 10 min). Antigravity defaults to `slow` (75s timeout, 1 retry); Codex defaults to `fast` (30s timeout, 1 retry); Bailian defaults to `fast` (30s timeout, 0 retries); other built-in providers default to `fast` (15s timeout, 0 retries). Every lane accepts **1–120 minutes (60–7200s)**, timeouts **5–180s**, and retries **0–3**. Manual refresh in the HUD dynamically scales its deadline from those configured budgets (`90s–360s`).
- **Manage lanes in the HUD.** In **采集设置** (Collection settings), click **+ 新增通道** to add a custom lane, use the pencil icon to rename it (1–24 printable characters) or pick presets (`1`, `5`, `10`, `20`, `60` min), and adjust minutes with `−` / `+`. Deleting an unused lane removes it immediately; deleting an in-use lane prompts you inline (**改派至**) to reassign its providers first (at least one lane must remain).
- **Provider-level dropdown assignment.** Under **渠道设置**, assign each provider through its **通道** dropdown, then click **保存采集设置** to hot-reload. Bindings stay keyed by `provider_id` and `lane.id`, so all channels from the same provider (such as Antigravity’s Gemini and Claude) share one polling schedule. **恢复采集默认值** stages a reset back to `fast` and `slow` until you save.
- **TUI & CLI support.** Press `s` in `ai-quota-tui` to adjust intervals (1–120 min) for all existing lanes, timeouts, and retries, and press `l` / `Space` to cycle a provider across existing lanes (`r` / `0` resets to `fast` and `slow`). From the CLI, run `ai-quota-daemon config get` to list lane IDs, then assign any existing lane with `--lane PROVIDER=LANE_ID`. Creating, renaming, and deleting custom lanes is done in the HUD Collection Settings page.
- **Locking & independence.** All three interfaces share the `daemon-config.json.lock` file lock, preserve unknown keys, and never overwrite corrupt JSON. Legacy `fast_interval_sec` / `slow_interval_sec` keys remain emitted when those lanes exist. Period colors (`period-colors.json`) and custom icons are separate from collection settings, and manual refresh stays independent of auto-refresh pause.

```bash
ai-quota-daemon config get                                   # merged effective config + lane IDs + file path
ai-quota-daemon config set --fast-interval 240 \
    --timeout antigravity=50 --retry kimi=2 \
    --lane bailian=slow                                      # validated, atomic write (0700 dir / 0600 file)
ai-quota-daemon config reset                                 # restore default fast and slow lanes
```

Providers accept aliases (`agy` / `bailian` / `codebuddy` / `kimi-code`) plus any valid plugin ID. `--fast-interval` and `--slow-interval` apply when the `fast` or `slow` lanes exist.

## Privacy & Security

1. **Local execution.** Snapshots stay on your Mac. The app sends no telemetry. Quota checks contact the relevant providers, and external pages and scripts may use the network.
2. **Least-Privilege Persistence**: Snapshots, polling configs, and sessions are written atomically (`0700` dir / `0600` file) under `~/.config/ai-quota-hud/`. Period colors are stored locally with the same permissions at `~/Library/Application Support/AIQuotaHUD/period-colors.json`.
3. **Keychain Storage**: 2FA TOTP secrets are stored in macOS Keychain with in-session memory caching to minimize prompts.
4. **Redaction & Sandbox**: Error logs redact credentials automatically, and `web_bundle` pages are strictly confined to their bundle root via `aihud-bundle://`.

## License

Licensed under the [MIT License](LICENSE).
