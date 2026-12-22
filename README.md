<div align="center">

# AIQuotaHUD · mac-ai-quota-widget

**在 macOS 菜单栏查看 AI 余量。折叠后也能看最低余量和重置时间，一键刷新全部渠道。**

![macOS 14+](https://img.shields.io/badge/macOS-14%2B-111827?style=flat-square&logo=apple&logoColor=white)
![Architecture](https://img.shields.io/badge/Arch-Apple%20Silicon%20%26%20Intel-2563EB?style=flat-square)
![Stack](https://img.shields.io/badge/Stack-SwiftUI%20%2B%20Python%203.11%2B-0EA5E9?style=flat-square)
![Zero Telemetry](https://img.shields.io/badge/Privacy-Zero%20Telemetry-10B981?style=flat-square)
![MCP & Skill](https://img.shields.io/badge/AI%20Native-MCP%20%26%20Skill-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-64748B?style=flat-square)

简体中文 | [English](README.en.md)

[快速开始](#快速开始) · [读懂余量](#读懂余量) · [布局与图标](#布局与图标) · [支持渠道](#支持渠道一览) · [工具箱与 MCP](#可扩展工具箱与-ai-原生工作流) · [架构](#架构与插件生态) · [快捷键](#交互快捷键)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.png">
  <img src="docs/assets/hero-showcase.png" width="600" alt="三列首页展示七张渠道卡的剩余百分比、重置时间和积分">
</picture>

<sub>截图均为中文界面，使用模拟数据。6 个内置服务可显示 7 张卡，Antigravity 的 Gemini 与 Claude 分开显示。</sub>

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
2. 点右上角的 **上箭头** 折叠成胶囊。悬停圆环看明细，点右侧刷新按钮直接更新，点下箭头展开。
3. 点 **编辑布局** 整理首页。终端用户可运行 `ai-quota-tui --once` 查看同一份本地快照。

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

`--purge-config` 额外清理的范围限于上述配置目录。自定义图标和布局偏好单独保存在本机。

</details>

## 读懂余量

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/quota-hover-dark.png">
  <img src="docs/assets/quota-hover.png" width="480" alt="七环胶囊右侧有刷新按钮。Kimi 的 5h 余量为 24%，悬停可见 12-19 11:55 重置">
</picture>
</p>

**Kimi 为什么显示 `5h 24%` 和 `11:55`？** 图中月余量为 68%，周余量为 54%，5 小时余量为 24%。圆环取最低的有效百分比，下面显示**同一周期**的本地重置时间（`HH:mm`）。余量相同时取声明顺序靠前的周期。

- **悬停看明细**。浮卡列出各周期的余量、重置时间（`MM-dd HH:mm`）和可用积分。图中 5 小时额度在 `12-19 11:55` 重置。时间缺失或无效就省略，不借用其他周期的时间。
- **原地刷新**。点小窗右侧的刷新按钮即可刷新全部渠道，不会展开。刷新中按钮旋转，重复点击不会再发起请求。暂停自动刷新时也能手动刷新，之后仍保持暂停。
- **周期标签**。月为紫色，周为蓝色，日为青色，`5h`（5 小时）为玫红色。插件可声明其他周期。展开后，单张卡超过三个仪表时可以横向滚动。
- **环的颜色**表示余量。至少 50% 为绿，20% 至不足 50% 为橙，大于 0% 且不足 20% 为红。用尽时显示灰色空环和 `0%`，没有有效读数时显示虚线环和 `—`。极小的正值显示为 `<0.1%`。
- **最多七个位置**，按已保存的首页顺序排列。超过七个渠道时保留前六环，末位的 `+N` 汇总其余渠道。悬停 `+N` 可逐个查看最低余量及对应的重置时间。

## 布局与图标

在首页点 **编辑布局**，选 **二列** 或 **三列**。点 **新建组** 并确认组名，拖动卡片即可排序或跨组移动。蓝线标出松手后的插入位置。点 **完成** 在本机保存，**撤销** 回退一步，**取消** 放弃这次编辑。窄屏会暂用二列。

<p align="center">
<picture>
  <img src="docs/assets/layout-editor.png" width="560" alt="编辑布局时将 Kimi 拖入常用助手组，蓝线标出 Gemini 前的插入位置">
</picture>
</p>

右键菜单栏图标，进入 **采集设置 → 渠道设置**。点对应图标选择本机 PNG 或 JPEG（不超过 5 MiB，长边不超过 4096 像素），为该渠道覆盖插件默认图标。Gemini 和 Claude 可分别换图，点恢复按钮只还原该渠道的默认图标。调整采集参数后另点 **保存采集设置**。

<details>
<summary>查看渠道设置中的独立图标入口</summary>

<p align="center">
  <img src="docs/assets/settings.png" width="390" alt="采集设置中 Gemini 和 Claude 各有独立的图标按钮">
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

## 可扩展工具箱与 AI 原生工作流

<p align="center">
<picture>
  <img src="docs/assets/toolbox-showcase.png" width="390" alt="工具箱内的验证码、WorkBuddy 连接、采集设置和自定义工具示例">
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

```bash
ai-quota-daemon config get                                   # 合并后的有效配置 + 文件路径
ai-quota-daemon config set --fast-interval 240 \
    --timeout antigravity=50 --retry kimi=2 \
    --lane bailian=slow                                      # 校验后原子写入（目录 0700 / 文件 0600）
ai-quota-daemon config reset                                 # 恢复默认
```

- 默认值：快通道 300s、慢通道 600s；默认 Antigravity 归属慢通道（超时 45s、重试 1 次），其余渠道归属快通道（超时 15s、百炼 30s、不重试），新增插件自动按其元数据接入并随 `provider_registry` 同步展示。
- 取值范围：所有通道间隔 60–7200 秒，服务商超时 5–180 秒，重试 0–3 次。服务商支持 `agy` / `bailian` / `codebuddy` / `kimi-code` 等别名及合法自定义插件 ID。
- 在浮窗「采集设置」中新增、改名或删除通道，调整间隔，从每个服务商的下拉菜单选择通道，然后点「保存采集设置」。同一服务商的多个渠道共用一个采集计划。
- 在终端按 `s` 调整间隔或分配通道。命令行先用 `ai-quota-daemon config get` 查看通道 ID，再用 `ai-quota-daemon config set --lane PROVIDER=LANE_ID` 分配已有通道。恢复默认会重置为快、慢两条通道。
- 三端共用 `daemon-config.json.lock` 文件锁。未知字段会被保留，损坏的 JSON 不会被覆盖。

## 隐私与安全原则

1. **本地运行**。额度快照保存在本机，应用不发送遥测。采集会访问相应服务，外部网页和脚本也可能联网。
2. **本地文件权限**：配置目录 `0700`、快照与会话文件 `0600` 原子写入 `~/.config/ai-quota-hud/`。
3. **钥匙串安全隔离**：2FA TOTP 密钥存入 macOS Keychain（支持当前会话内存缓存减少重复授权弹窗）。
4. **脱敏与沙箱边界**：错误输出自动脱敏敏感凭据，本地 HTML 工具箱通过 `aihud-bundle://` 严格限定在沙箱根目录内访问。

## License

基于 [MIT License](LICENSE) 开源。
