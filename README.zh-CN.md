<div align="center">

# AIQuotaHUD · mac-ai-quota-widget

**在 macOS 菜单栏查看 AI 余量：多周期同心圆、可自定义周期配色、自定义采集通道，一键刷新全部渠道。**

![macOS 14+](https://img.shields.io/badge/macOS-14%2B-111827?style=flat-square&logo=apple&logoColor=white)
![Architecture](https://img.shields.io/badge/Arch-Apple%20Silicon%20%26%20Intel-2563EB?style=flat-square)
![Stack](https://img.shields.io/badge/Stack-SwiftUI%20%2B%20Python%203.11%2B-0EA5E9?style=flat-square)
![Zero Telemetry](https://img.shields.io/badge/Privacy-Zero%20Telemetry-10B981?style=flat-square)
![MCP & Skill](https://img.shields.io/badge/AI%20Native-MCP%20%26%20Skill-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-64748B?style=flat-square)

[English](README.md) | **简体中文**

[快速开始](#快速开始) · [读懂余量](#读懂余量) · [周期配色](#周期配色) · [采集通道](#自定义采集通道) · [布局与图标](#布局与图标) · [支持渠道](#支持渠道一览) · [多账号与稳定性更新](#多账号与稳定性更新) · [工具箱与 MCP](#可扩展工具箱与-ai-原生工作流) · [架构](#架构与插件生态) · [快捷键](#交互快捷键)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/capsule-cycles-dark.png">
  <img src="docs/assets/capsule-cycles-light.png" width="460" alt="折叠胶囊栏展示七个槽位的同心周期环、按预警阈值着色的最低余量百分比与本地重置时间">
</picture>

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.png">
  <img src="docs/assets/hero-showcase.png" width="560" alt="三列首页展示七张渠道卡的剩余百分比、重置时间和积分">
</picture>

<sub>截图均为中文界面，使用模拟数据。上方为默认配色的折叠胶囊同心周期环；下方为展开后的三列首页，6 个内置服务显示 7 张卡（Antigravity 的 Gemini 与 Claude 分开显示）。</sub>

</div>

<a id="30-秒快速开始"></a>

## 快速开始

> 需要 macOS 14+、Xcode Command Line Tools（`xcode-select --install`，提供 `swiftc`）、Python `>= 3.11`（使用终端界面还需安装 `rich`，如 `pip install rich`）。

```bash
git clone https://github.com/leo-good-staff/mac-ai-quota-widget.git
cd mac-ai-quota-widget
./install.sh
```

默认安装采集服务 `ai-quota-daemon`、原生浮窗 `/Applications/AIQuotaHUD.app` 和终端仪表盘 `ai-quota-tui`。采集服务与浮窗通过用户级 LaunchAgent 在登录时启动。

1. **单击菜单栏图标**即可显示或隐藏浮窗。先登录常用服务，再点浮窗的刷新按钮。未配置的渠道自动隐藏，WorkBuddy 可从右键菜单连接。
2. 点右上角的 **上箭头** 折叠成同心圆胶囊。悬停圆环看明细，点右侧刷新按钮直接原地更新，点下箭头展开。
3. 点 **编辑布局** 整理首页；从右键菜单或工具箱进入 **采集设置**，可自定义周期配色、渠道图标与采集通道。终端用户可运行 `ai-quota-tui --once` 查看同一份本地快照。

**从旧版升级**时，请在同一份新版源码中重新运行 `./install.sh`，一起更新采集服务、浮窗和终端。使用 MCP 的用户请加 `--with-mcp`。重新打开终端面板并重启已连接的 MCP 进程，再刷新一次，让各端读到新的渠道声明。

<details>
<summary>安装选项与卸载</summary>

| 命令 | 说明 |
|---|---|
| `./install.sh` | 默认仅安装核心三件套（`daemon` + `HUD` + `TUI`） |
| `--with-mcp` | 额外安装零依赖本地 stdio MCP 服务（`~/.local/bin/ai-quota-mcp`） |
| `--with-skill` | 安装开放式 Agent Skill 至 `~/.agents/skills/mac-ai-quota-widget`（可用 `--skill-dir` 指定路径） |
| `--all` | 安装核心三件套 + MCP + Agent Skill |
| `--with-ao-bridge` | 安装可选的多模型路由插件（需本机另行配置模型池） |
| `--dry-run` | 仅预览安装步骤与路径，不修改本机系统与配置 |

```bash
# 卸载服务、App 与软链（默认保留 ~/.config/ai-quota-hud/ 下的用户配置与登录态）
./uninstall.sh

# 同时删除 ~/.config/ai-quota-hud/ 下的配置和本地快照
./uninstall.sh --purge-config
```

`--purge-config` 额外清理的范围限于上述配置目录。自定义图标、周期配色和布局偏好单独保存在本机。

</details>

## 读懂余量

在**折叠胶囊**（首屏上方截图）中，每个槽位将多个周期叠加为**最多 3 环的同心圆**（从外到内）；**展开后的首页卡片**则仍为每个周期单独绘制 270° 仪表，并按余量百分比着色。

- **周期色与预警色严格分开**。
  - **同心圆弧和下方周期标签**使用**周期色**区分窗口：内置自适应默认色为月（`月`）紫色、周（`周`）蓝色、日（`日`）青色、小时窗口（如 `5h`）玫红色，其他自定义周期为中性灰。
  - **百分比预警色**单独作用在环下方的**百分比数字**、悬停卡的**状态圆点**以及 `+N` 汇总数字上：至少 `50%` 为绿，`20%` 至不足 `50%` 为橙，大于 `0%` 且不足 `20%` 为红。自定义周期颜色不会改变预警阈值或预警色。
- **环序与三环上限**。已知窗口（`month`、`week`、`day`、`<N>h`）按周期由长到短从外向内排列；自定义周期保持声明位置。单个渠道超过三个周期时，圆环最多画三层，优先保留 `月`、`周` 和最低余量周期，悬停卡始终展示全部周期。
- **最低余量与对应重置时间**。环下方取最低的有效百分比（余量相同时取声明顺序靠前的周期），并显示**同一周期**的本地重置时间（`HH:mm`）。对应上方默认配色胶囊图：
  - **Codex** 叠加三环（外 `月`、中 `周`、内 `5h`），显示 `周 28%`（蓝字标签、橙色预警百分比）与 `00:00`。
  - **Claude** 叠加两环（`周`、`5h`），显示 `5h 12%`（玫红标签、红色预警百分比）与 `07:09`。
  - **Gemini** 为单环（`日`），显示 `日 5.5%` 与 `15:18`。
  - **百炼** 显示 `周 43%`，右上角带红色异常圆点；因无有效重置时间，底部留空，不借用其他周期的时间。
- **用尽、缺测与极小正值**。`0%` 显示灰色空轨与主文字色 `0%`（图中 **Kimi** `月 0%` / `20:27`、**MiniMax** `5h 0%` / `11:45`）；没有有效读数时显示灰色虚线环和 `—`（图中 **WorkBuddy**）；极小正值显示为 `<0.1%`。
- **最多七个位置与 `+N` 溢出**。按已保存的首页顺序排列；超过七个渠道时保留前六环，末位 `+N` 按其余渠道最低余量的预警色着色。悬停 `+N` 可逐个查看最低余量及对应重置时间。
- **原地刷新**。点小窗右侧的刷新按钮即可刷新全部渠道，不会展开。刷新中按钮旋转，重复点击不会再发起请求。暂停自动刷新时也能手动刷新，之后仍保持暂停。

### 周期配色

进入 **采集设置 → 周期配色**，可修改全局周期色或按渠道单独覆盖。配色保存在 `~/Library/Application Support/AIQuotaHUD/period-colors.json`（目录 `0700`、文件 `0600`，原子替换），**仅本机即时生效**，无需点击「保存采集设置」，并与采集参数（`daemon-config.json`）完全独立。

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/capsule-colors-dark.png">
  <img src="docs/assets/capsule-colors-light.png" width="460" alt="自定义周期配色后的折叠胶囊：周和日全局改为绿色，Codex 的周单独覆盖为玫红，而 28%、12%、5.5%、43% 仍保持橙或红预警色">
</picture>
</p>

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/quota-hover-dark.png">
  <img src="docs/assets/quota-hover.png" width="240" alt="codex 悬停明细卡显示 5h 100%、周 28%（01-02 00:00 重置）和月 72%，状态圆点仍按预警色显示">
</picture>
</p>

<sub>两图对应同一组 Codex 模拟读数：<code>5h</code> <code>100%</code>（无重置时间则省略）、<code>周</code> <code>28%</code>（<code>01-02 00:00</code>）、<code>月</code> <code>72%</code>（无重置时间则省略）。自定义周期色（<code>周</code> 与 <code>日</code> 全局改为绿色，Codex 的 <code>周</code> 覆盖为玫红）仅影响圆弧与周期标签，百分比预警文字（<code>28%</code>、<code>43%</code> 橙色；<code>12%</code>、<code>5.5%</code> 红色）与悬停圆点仍保持绿/橙/红。</sub>

- **全局配色**。为已安装插件声明的所有周期统一设色（`月`、`周`、`日`、`5h` 及自定义周期；超过 4 个可滚动）。
- **按渠道单独覆盖**。展开 **按渠道单独覆盖**（`已改 X/Y`），可分别调整每个渠道——Gemini 与 Claude 也可各自设色。生效优先级为：**渠道覆盖 → 全局自定义色 → 内置自适应默认色**。
- **还原操作**。每个已改周期旁有单个还原按钮；已改渠道提供 **还原渠道**；顶部 **全部还原** 清空全部自定义色（配色文件损坏时点击全部还原也可恢复可编辑状态）。
- **悬停明细**。悬停圆环可查看全部周期余量、预警圆点、有效的本地重置时间（`MM-dd HH:mm`）、可用积分、过期标签与异常说明。已自定义的周期色会同步着色悬停卡上的周期标签（未自定义的保持中性灰），且指针静止不动时也会即时更新。

<details>
<summary>查看周期配色与按渠道单独覆盖界面</summary>

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/settings-palette-dark.png">
  <img src="docs/assets/settings-palette-light.png" width="360" alt="周期配色设置界面显示全局色块、全部还原按钮以及展开后的按渠道单独覆盖（Codex 周已单独覆盖并显示还原渠道）">
</picture>
</p>

</details>

## 布局与图标

在首页点 **编辑布局**，选 **二列** 或 **三列**。点 **新建组** 并确认组名，拖动卡片即可排序或跨组移动。蓝线标出松手后的插入位置。点 **完成** 在本机保存，**撤销** 回退一步，**取消** 放弃这次编辑。窄屏会暂用二列。

<p align="center">
<picture>
  <img src="docs/assets/layout-editor.png" width="540" alt="编辑布局时将 Kimi 拖入常用助手组，蓝线标出 Gemini 前的插入位置">
</picture>
</p>

右键菜单栏图标，进入 **采集设置 → 渠道设置**。点对应图标选择本机 PNG 或 JPEG（不超过 5 MiB，长边不超过 4096 像素），为该渠道覆盖插件默认图标并仅本机即时生效。Gemini 和 Claude 可分别换图，点恢复按钮只还原该渠道的默认图标。

<details>
<summary>查看采集设置中的独立图标、通道下拉与周期配色入口</summary>

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/settings-dark.png">
  <img src="docs/assets/settings.png" width="360" alt="采集设置界面显示快慢通道、Gemini 和 Claude 的独立自定义图标及还原按钮、超时重试步进器、通道下拉和默认周期配色">
</picture>
</p>

</details>

## 支持渠道一览

`ai-quota-daemon` 按本机已有登录状态或命令行工具探测渠道。下表列出六个内置采集插件，实际显示的周期以服务返回为准。

| 渠道 | 自动探测来源 | 展示周期与余额信息 |
|---|---|---|
| **Codex** | `~/.codex/auth.json` | 通常为 5h / 周，也可识别日或月周期 |
| **Antigravity (Gemini / Claude)** | `agy` CLI（`$AGY_BIN` / `PATH` / `~/.local/bin/agy`） | Gemini & Claude 双卡 5h / 周额度 |
| **Kimi** | `~/.kimi/credentials/kimi-code.json`（支持静默续期） | 共享月总量 / 周 / 日 / 5h 余量与各自的重置时间 |
| **阿里云百炼 (Token Plan)** | `bl` CLI（`$BL_BIN` / `PATH` / `~/.local/bin/bl`） | 月 / 周 / 5h 余量与积分余额（视返回字段而定） |
| **MiniMax** | `$MINIMAX_CODING_API_KEY` / `~/.config/ai-quota-hud/minimax.json` / `~/.kimi/config.toml` | 周 / 5h 双周期额度与重置时间 |
| **WorkBuddy** | 右键「连接 WorkBuddy」或工具箱内「WorkBuddy 账号连接」 | 月周期积分余量（剩余/总额）与重置日 |

Kimi 的「月」取自 `/coding/v1/usages` 的 `usages.limit_month_total`，余量为 `(1 - used_ratio) × 100%`。共享月总只取该项的 `reset_time`，缺失或无效时重置时间留空。总量已包含 Kimi 和 Kimi Code 的用量。`limit_month_code` 仅用于解释构成，不再单独扣减或参与最低余量计算。

接口只返回 Code 分项或共享月总无效时，仍展示有效的周和 5h 等窗口，不用历史月值或网页编程额度补月。两个共享月字段都缺失时，仍支持同一次官方响应中的旧月窗口。整次采集失败时，历史读数保留原时间并标记异常。

周和 5h 重置时间吻合也无法证明旧快照属于当前账号。采集端不再读取 `kimi-monthly-source.json` 及其指向的文件，原文件保留。此前仅靠这些文件补月的用户，在接口未提供有效月窗口时将看不到月余量。

---

## 多账号与稳定性更新

- **独立多账号采集（Codex / Antigravity）**：`ai-quota-daemon` 维护独立于旧路由文件的本地账号注册表，支持多账号隔离采集并在 `AIQuotaHUD.app` 与 `ai-quota-tui` 中按账号切换视图。移除账号时先撤回快照条目再清理本地元数据（失败时进入隔离保护，不回退到过期旧值）。HUD 账号管理页还支持可视化 `+ 添加账号`（含目录选择）与 `移除`。在菜单栏小窗「账号管理」中，可一键选择「网页登录」（OAuth）或「终端登录」（设备码）来添加隔离账号，也可运行 `ai-quota-daemon accounts login --provider codex|antigravity --method browser|terminal`（每组竖线两侧任选一项）。
- **动态超时与非阻塞快照**：内置默认预算更新为 **Codex `30s` / 重试 `1` 次**、**Antigravity `75s` / 重试 `1` 次**、**百炼 `30s` / 重试 `0` 次**（已移除此前 `15s` 的百炼回退截断），其余内置服务商保持 `15s` / 重试 `0` 次。`AIQuotaHUD.app` 手动刷新超时按当前生效配置动态计算：`clamp(max(timeout × (retries + 1)) + 30s, 90s, 360s)`。可选 `ao-bridge` 的 `GET /v1/snapshot` 通过自写文件构建后时间戳追踪与幂等缓存写入消除重复重建卡顿，同时外部修改 `account-links.json` 仍立即触发重算。
- **账号关联路由与 `codebuddy-cli` 动态模型目录**：可选 `plugins/ao-bridge` 支持双边校验的账号关联管理（`ao-pool.py accounts link/unlink`），允许未配对默认账号透传匿名单号真实读数（不伪称已配对）；HUD 在单号自动路由场景隐藏原始 `aoa_*` 哈希标签（保留别名、组织、严格绑定与多号区分）；`GET /v1/pools` 在后台异步拉取动态模型目录，其中 `codebuddy-cli` 从本机 CLI 自动发现（超时 `8s`，成功缓存 TTL `300s`）。

---

## 可扩展工具箱与 AI 原生工作流

<p align="center">
<picture>
  <img src="docs/assets/toolbox-showcase.png" width="360" alt="工具箱内的验证码、WorkBuddy 连接、采集设置和自定义工具示例">
</picture>
</p>

- `native` 内置 **2FA 验证码**（与 macOS 钥匙串安全互通，支持二维码/密钥导入）、**WorkBuddy 账号连接** 和 **采集设置**。
- `web_url` 可嵌入网页，支持本地服务健康探测（`healthUrl`）与自动拉起（`startCmd`）。
- `web_bundle` 通过 `aihud-bundle://` 在限定目录内运行本地 HTML/JS 应用，支持 `window.AIHUD` 主题同步与剪贴板桥接。
- `command` 将脚本输出的 JSON（`CommandCardPayload`）渲染为原生指标卡、进度条、状态标签与交互按钮。

### 用 MCP 和 Skill 添加工具

用 `./install.sh --with-mcp --with-skill` 安装模型上下文协议（MCP）服务和 Agent Skill，配置客户端后即可调用 **8 个标准 MCP 工具**（`quota_status`、`quota_refresh`、`toolbox_list`、`toolbox_scaffold`、`toolbox_validate`、`toolbox_add`、`toolbox_update`、`toolbox_remove`）生成脚手架、校验并注册工具。

> 试试让编程助手写一个显示本机 Docker 容器状态的脚本卡片，校验后添加到工具箱。

<details>
<summary>MCP 客户端即贴配置（Claude Desktop / Cursor / Claude Code / Codex）</summary>

运行 `./install.sh --with-mcp` 或 `bash mcp/install.sh` 后，按需加入对应客户端配置。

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
*(若客户端不自动展开 `~`，请替换为 `bash mcp/install.sh` 输出的绝对路径。)*

**Claude Code (CLI)**
```bash
claude mcp add --transport stdio ai-quota -- ~/.local/bin/ai-quota-mcp
```

**Codex (`~/.codex/config.toml`)**
```toml
[mcp_servers.ai-quota]
command = "$HOME/.local/bin/ai-quota-mcp" # 请替换为 bash mcp/install.sh 打印的本机绝对路径
```

</details>

---

## 架构与插件生态

SwiftUI 浮窗、Rich 终端面板和 MCP 服务共用本地快照。采集服务在锁屏时暂停自动刷新，采集失败时可保留上次读数并标记过期。可选路由桥在线时，首页可显示独立的路由卡片，不占用折叠条的渠道位置。

```mermaid
flowchart TB
    subgraph Providers["采集插件（自动探测 · 未配置隐藏）"]
        P1["Codex"]
        P2["Antigravity<br/>(Gemini / Claude)"]
        P3["Kimi"]
        P4["阿里云百炼"]
        P5["MiniMax"]
        P6["WorkBuddy"]
        P7["自定义插件（可选）"]
    end

    Daemon["ai-quota-daemon<br/>并发调度 · 防抖防降级 · 锁屏暂停"]
    Snap["~/.config/ai-quota-hud/quota-snapshot.json<br/>(v2 原子快照 · 0600 权限)"]

    subgraph Views["原生双端视图 & AI 接口"]
        HUD["AIQuotaHUD.app<br/>SwiftUI 菜单栏浮窗 · 工具箱"]
        TUI["ai-quota-tui<br/>Rich 终端仪表盘"]
        MCP["ai-quota-mcp<br/>stdio MCP 服务"]
    end

    Bridge["plugins/ao-bridge<br/>（可选路由预览插件）"]

    Providers --> Daemon --> Snap
    Snap --> HUD
    Snap --> TUI
    Snap --> MCP
    Bridge -. "可选 /v1/snapshot" .-> HUD
    Bridge -. "可选 /v1/snapshot" .-> TUI
```

### 添加采集插件

在 [providers](daemon/ai_quota_daemon/providers/) 包内新增一个经过审查的 Python 文件，就能接入自定义服务。采集服务启动时自动发现同级模块。插件以采集服务的权限运行，只安装可信代码。

一个插件可提供多个渠道，分别声明名称、有序周期和默认图标。采集服务将声明写入快照的 `provider_registry`，浮窗和终端据此展示，MCP 也能识别自定义周期。各端升级后，再添加插件只需安装模块、重启采集服务并刷新，无需重编浮窗。详见[贡献指南](CONTRIBUTING.md)和[双渠道示例](daemon/tests/fixtures/orbit.py)。

### 生态与扩展文档

| 模块 | 说明 | 文档入口 |
|---|---|---|
| **AO 路由插件** | 可选三角色模型池与升降档预览（默认不启用） | [plugins/ao-bridge/README.md](plugins/ao-bridge/README.md) |
| **MCP 服务** | 零依赖 Python stdlib JSON-RPC 2.0 服务与 8 工具规范 | [mcp/README.md](mcp/README.md) |
| **Agent Skill & 工具开发** | `CommandCardPayload` 协议、`window.AIHUD` 与脚本模板 | [SKILL.md](skills/mac-ai-quota-widget/SKILL.md) · [tool-development.md](skills/mac-ai-quota-widget/references/tool-development.md) |
| **贡献与 PR 指南** | 新增 Provider 卡片、独立可选插件或工具箱模板 | [CONTRIBUTING.md](CONTRIBUTING.md) · [docs/README.md](docs/README.md) |

---

## 交互快捷键

<details>
<summary>展开查看菜单栏 HUD 与终端 TUI 常用操作</summary>

### 菜单栏浮窗 (`AIQuotaHUD.app`)
- **左键菜单栏图标**：显示 / 隐藏桌面浮窗（显隐与坐标自动持久化）
- **右键菜单栏图标或卡片**：立即并发流式刷新、暂停/开启自动刷新、打开工具箱 / 2FA 验证码 / 采集设置、连接 WorkBuddy、在终端打开 TUI、贴靠菜单栏下方、切换桌面层/始终置顶

### 终端仪表盘 (`ai-quota-tui`)
- `ai-quota-tui`：启动实时交互面板（`--once` 输出单帧退出、`--compact` 紧凑视图）
- `r`：重载本地快照 &nbsp;|&nbsp; `R`：触发全渠道并发探测 &nbsp;|&nbsp; `p`：暂停/恢复自动刷新
- `s`：打开 / 关闭「采集设置」面板（`↑`/`↓` 或 `j`/`k` 选行，`-`/`+` 或 `[`/`]` 调整，`l`/`空格` 循环切换服务商的采集通道，`r`/`0` 恢复默认，`s`/`Esc` 返回）
- `v`：切换完整/紧凑模式 &nbsp;|&nbsp; `Tab` / `[` / `]`：切换底部扩展面板或角色池（仅可选插件运行时生效） &nbsp;|&nbsp; `q` / `Esc`：退出

</details>

## 采集热配置（`~/.config/ai-quota-hud/daemon-config.json`）

采集通道及间隔（`polling_lanes`）、服务商的通道分配（`provider_lanes`）、超时与重试集中在一个可热加载的配置文件里；守护进程在快照 `provider_registry` 中动态同步所有已注册插件并在轮询间隙重读配置，**修改采集参数无需重启 LaunchAgent**。

### 自定义采集通道

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/settings-reassign-dark.png">
  <img src="docs/assets/settings-reassign-light.png" width="360" alt="采集设置界面展示新增的每小时 60 分钟通道、将 Kimi 分配至该通道，以及删除慢通道时的改派确认栏">
</picture>
</p>

- **默认值与范围**。默认提供 `fast`（快通道，300s / 5 分钟）与 `slow`（慢通道，600s / 10 分钟）；Antigravity 默认归属慢通道（超时 75s、重试 1 次），Codex 默认归属快通道（超时 30s、重试 1 次），百炼默认归属快通道（超时 30s、不重试），其余内置服务商归属快通道（超时 15s、不重试）。所有通道间隔均支持 **1–120 分钟（60–7200 秒）**，服务商超时 **5–180 秒**，重试 **0–3 次**。浮窗手动刷新截止时间按当前生效配置动态计算（`90s–360s`）。
- **在浮窗中增删改与改派**。打开 **采集设置**，点 **+ 新增通道** 创建自定义通道；点铅笔图标改名（1–24 个可打印字符）或选择预设（`1`、`5`、`10`、`20`、`60` 分钟），用 `−` / `+` 调整分钟数。删除未占用的通道会立即移除；删除仍有服务商占用的通道时，会展开行内 **改派至** 下拉栏，选定目标通道后点 **确认删除**（至少保留一条通道）。
- **按服务商下拉分配与保存**。在 **渠道设置** 中通过每个服务商的 **通道** 下拉菜单分配通道，完成后点 **保存采集设置** 热生效。绑定键稳定为 `provider_id` + `lane.id`，同一服务商的多个渠道（如 Antigravity 的 Gemini 与 Claude）共用一个采集计划。**恢复采集默认值** 会暂存重置为快、慢两条通道，保存后生效。
- **保留 TUI 与 CLI**。在终端按 `s` 可调整已有通道间隔（1–120 分钟）、超时与重试，按 `l` / `空格` 在已有通道间循环分配（`r` / `0` 恢复为快、慢通道）。命令行先用 `ai-quota-daemon config get` 查看通道 ID，再用 `--lane PROVIDER=LANE_ID` 分配已有通道。新增、改名和删除自定义通道在浮窗「采集设置」中完成。
- **锁与独立性**。三端共用 `daemon-config.json.lock` 文件锁，保留未知字段，不会覆盖损坏的 JSON；`fast` / `slow` 存在时继续兼容输出 `fast_interval_sec` / `slow_interval_sec`。周期配色（`period-colors.json`）与自定义图标同采集参数相互独立，手动刷新与自动刷新暂停状态也相互独立。

```bash
ai-quota-daemon config get                                   # 合并后的有效配置 + 通道 ID + 文件路径
ai-quota-daemon config set --fast-interval 240 \
    --timeout antigravity=50 --retry kimi=2 \
    --lane bailian=slow                                      # 校验后原子写入（目录 0700 / 文件 0600）
ai-quota-daemon config reset                                 # 恢复为默认快、慢两条通道
```

服务商支持 `agy` / `bailian` / `codebuddy` / `kimi-code` 等别名及合法自定义插件 ID。`--fast-interval` / `--slow-interval` 在 `fast` / `slow` 通道存在时可用。

## 隐私与安全原则

1. **本地运行**。额度快照保存在本机，应用不发送遥测。采集会访问相应服务，外部网页和脚本也可能联网。
2. **本地文件权限**：配置目录 `0700`、快照、采集配置与会话文件 `0600` 原子写入 `~/.config/ai-quota-hud/`；周期配色以相同权限本地保存在 `~/Library/Application Support/AIQuotaHUD/period-colors.json`。
3. **钥匙串安全隔离**：2FA TOTP 密钥存入 macOS Keychain（支持当前会话内存缓存减少重复授权弹窗）。
4. **脱敏与沙箱边界**：错误输出自动脱敏敏感凭据，本地 HTML 工具箱通过 `aihud-bundle://` 严格限定在沙箱根目录内访问。

## License

基于 [MIT License](LICENSE) 开源。
