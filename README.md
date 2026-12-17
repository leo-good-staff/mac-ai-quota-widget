<div align="center">

# AIQuotaHUD · mac-ai-quota-widget

**macOS 原生多渠道 AI 额度菜单栏浮窗 · 终端 TUI · 2FA 与异构工具箱 · AI 原生 MCP & Skill**

![macOS 14+](https://img.shields.io/badge/macOS-14%2B-111827?style=flat-square&logo=apple&logoColor=white)
![Architecture](https://img.shields.io/badge/Arch-Apple%20Silicon%20%26%20Intel-2563EB?style=flat-square)
![Stack](https://img.shields.io/badge/Stack-SwiftUI%20%2B%20Python%203.11%2B-0EA5E9?style=flat-square)
![Zero Telemetry](https://img.shields.io/badge/Privacy-Zero%20Telemetry-10B981?style=flat-square)
![MCP & Skill](https://img.shields.io/badge/AI%20Native-MCP%20%26%20Skill-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-64748B?style=flat-square)

[核心亮点](#核心亮点) · [快速开始](#30-秒快速开始) · [支持渠道](#支持渠道一览) · [工具箱与 AI 工作流](#可扩展工具箱与-ai-原生工作流) · [架构与生态](#架构与插件生态) · [快捷键与隐私](#交互快捷键)

简体中文 | [English](README.en.md)

<br>

![AIQuotaHUD Showcase](docs/assets/hero-showcase.png)

</div>

---

## 核心亮点

- **独立原生双形态**：SwiftUI + AppKit 菜单栏浮窗 `AIQuotaHUD.app` 与 Rich 终端仪表盘 `ai-quota-tui` 共享同一份本地原子快照，无需任何额外额度软件依赖，原生支持 Apple Silicon 与 Intel Mac。
- **开箱自动发现 6 大 AI 渠道**：自动探测本机 CLI 与会话凭证，未配置或未登录渠道自动隐藏不占位；内置失败防抖、陈旧数据保护与锁屏自动停刷机制。
- **内置 2FA + 四运行时异构工具箱**：自带 macOS 钥匙串互通的 2FA 验证码页与 WorkBuddy 登录器，还支持挂载外部网页服务（`web_url`）、沙箱本地 HTML 应用（`web_bundle`）以及轻量脚本状态卡片（`command`）。
- **AI 原生扩展（MCP + Skill）**：通过零依赖本地 stdio MCP 服务接入 Claude Code、Codex、Cursor 或 Claude Desktop，一句话查询/刷新额度，或直接让 AI 编写脚本、试跑校验并注册新的桌面小工具。

---

## 30 秒快速开始

> **环境要求**：macOS 14+、Xcode Command Line Tools（`xcode-select --install`，提供 `swiftc`）、Python `>= 3.11`（使用终端 TUI 需另装 `rich`，如 `pip install rich`）。

```bash
git clone https://github.com/leo-good-staff/mac-ai-quota-widget.git
cd mac-ai-quota-widget
./install.sh
```

默认安装**独立采集守护进程**（`ai-quota-daemon`）、**菜单栏浮窗**（`/Applications/AIQuotaHUD.app`）与**终端仪表盘**（`ai-quota-tui`），并通过 `LaunchAgent` 托管开机自启。

### 安装选项

| 命令 | 说明 |
|---|---|
| `./install.sh` | 默认仅安装核心三件套（`daemon` + `HUD` + `TUI`） |
| `--with-mcp` | 额外安装零依赖本地 stdio MCP 服务（`~/.local/bin/ai-quota-mcp`） |
| `--with-skill` | 安装开放式 Agent Skill 至 `~/.agents/skills/mac-ai-quota-widget`（可用 `--skill-dir` 指定路径） |
| `--all` | 安装核心三件套 + MCP + Agent Skill |
| `--with-ao-bridge` | 选装可选多模型路由预览插件（需本机另行配置模型池） |
| `--dry-run` | 仅预览安装步骤与路径，不修改本机系统与配置 |

<details>
<summary>卸载与彻底清理命令</summary>

```bash
# 卸载服务、App 与软链（默认保留 ~/.config/ai-quota-hud/ 下的用户配置与登录态）
./uninstall.sh

# 彻底移除全部用户配置、工具箱与本地快照
./uninstall.sh --purge-config
```

</details>

---

## 支持渠道一览

`ai-quota-daemon` 仅使用本机已登录凭证或官方 CLI 并发探测（均在本地只读解析或请求官方接口），未配置渠道自动隐藏：

| 渠道 | 自动探测来源 | 展示周期与余额信息 |
|---|---|---|
| **Codex** | `~/.codex/auth.json` | 5h / 周剩余百分比与重置时间 |
| **Antigravity (Gemini / Claude)** | `agy` CLI（`$AGY_BIN` / `PATH` / `~/.local/bin/agy`） | Gemini & Claude 双卡 5h / 周额度 |
| **Kimi** | `~/.kimi/credentials/kimi-code.json`（支持静默续期） | 月 / 周 / 5h 三周期额度与重置时间 |
| **阿里云百炼 (Token Plan)** | `bl` CLI（`$BL_BIN` / `PATH` / `~/.local/bin/bl`） | 月周期百分比与总积分余量 |
| **MiniMax** | `$MINIMAX_CODING_API_KEY` / `~/.config/ai-quota-hud/minimax.json` / `~/.kimi/config.toml` | 周 / 5h 双周期额度与重置时间 |
| **WorkBuddy** | HUD 右键或工具箱内「连接 WorkBuddy」内置登录 | 月周期积分余量（剩余/总额）与重置日 |

---

## 可扩展工具箱与 AI 原生工作流

<div align="center">

![Toolbox Showcase](docs/assets/toolbox-showcase.png)

</div>

`AIQuotaHUD` 将高频信息与按需操作清晰分离：

- **主仪表盘状态卡片**：展示各 AI 渠道余量卡片；仅当本机选装并运行可选路由插件时，首页网格才会自动出现「AO 路由」卡与 TUI 路由区块，普通用户默认零干扰。
- **工具箱子页（4 种运行时）**：
  - `native`：内置 **2FA 验证码**（与 macOS 钥匙串安全互通，支持二维码/密钥导入）与 **WorkBuddy 账号连接**。
  - `web_url`：嵌入式网页视图，支持本地服务健康探测（`healthUrl`）与自动拉起（`startCmd`）。
  - `web_bundle`：本地静态 HTML/JS 应用，通过 `aihud-bundle://` 严格锁定在沙箱根目录内运行，支持 `window.AIHUD` 主题同步与剪贴板桥接。
  - `command`：任意可执行脚本输出轻量 JSON（`CommandCardPayload`），即可渲染为原生指标卡、进度条、状态标签与交互按钮。

### MCP + Skill 闭环开发

安装 `--with-mcp --with-skill` 后，你的 AI 编程助手获得 **8 个标准 MCP 工具**（`quota_status`、`quota_refresh`、`toolbox_list`、`toolbox_scaffold`、`toolbox_validate`、`toolbox_add`、`toolbox_update`、`toolbox_remove`），可以直接完成 **「脚手架生成 → 代码审查与试跑校验 → 注册到工具箱」** 全链路闭环：

> 对 Claude Code / Codex 说一句：*“帮我用 mac-ai-quota-widget 工具箱写一个检查本地 Docker 容器状态的脚本卡片，自检通过后添加到工具箱。”*

<details>
<summary>MCP 客户端即贴配置（Claude Desktop / Cursor / Claude Code / Codex）</summary>

运行 `./install.sh --with-mcp` 或 `bash mcp/install.sh` 后，按需加入对应客户端配置：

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

核心组件保持严格单向依赖，采集与展示完全解耦：

```mermaid
flowchart TB
    subgraph Providers["6 个正交 Provider 插件（自动探测 · 未配置隐藏）"]
        P1["Codex"]
        P2["Antigravity<br/>(Gemini / Claude)"]
        P3["Kimi"]
        P4["阿里云百炼"]
        P5["MiniMax"]
        P6["WorkBuddy"]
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
- `s`：打开 / 关闭「采集设置」面板（`↑`/`↓` 或 `j`/`k` 选行，`-`/`+` 或 `[`/`]` 调整，`l`/`空格` 切换快/慢通道，`r`/`0` 恢复默认，`s`/`Esc` 返回）
- `v`：切换完整/紧凑模式 &nbsp;|&nbsp; `Tab` / `[` / `]`：切换底部扩展面板或角色池（仅可选插件运行时生效） &nbsp;|&nbsp; `q` / `Esc`：退出

</details>

## 采集热配置（`~/.config/ai-quota-hud/daemon-config.json`）

采集周期、渠道快/慢通道归属（`provider_lanes`）与渠道超时集中在一个可热加载的配置文件里；守护进程在快照 `provider_registry` 中动态同步所有已注册插件并在轮询间隙重读配置，**改完立即生效，无需重启 LaunchAgent**。

```bash
ai-quota-daemon config get                                   # 合并后的有效配置 + 文件路径
ai-quota-daemon config set --fast-interval 240 \
    --timeout antigravity=50 --retry kimi=2 \
    --lane bailian=slow                                      # 校验后原子写入（目录 0700 / 文件 0600）
ai-quota-daemon config reset                                 # 恢复默认
```

- 默认值：快通道 300s、慢通道 600s；默认 Antigravity 归属慢通道（超时 45s、重试 1 次），其余渠道归属快通道（超时 15s、百炼 30s、不重试），新增插件自动按其元数据接入并随 `provider_registry` 同步展示。
- 取值范围：快通道 60–3600s、慢通道 60–7200s、渠道超时 5–180s、超时重试 0–3 次、通道 `fast` / `slow`；渠道支持 `agy` / `bailian` / `codebuddy` / `kimi-code` 等别名及合法自定义插件 ID。
- 三端共用同一把 `daemon-config.json.lock` 文件锁：HUD「采集设置」页（工具箱内置工具行或右键菜单，支持胶囊一键切快/慢）、TUI `s` 面板、CLI 子命令。未知字段会被保留，损坏的 JSON 不会被覆盖。

## 隐私与安全原则

1. **100% 本地处理**：所有采集、缓存与渲染均在本机完成，零遥测、零第三方上传。
2. **最小权限落盘**：配置目录 `0700`、快照与会话文件 `0600` 原子写入 `~/.config/ai-quota-hud/`。
3. **钥匙串安全隔离**：2FA TOTP 密钥存入 macOS Keychain（支持当前会话内存缓存减少重复授权弹窗）。
4. **脱敏与沙箱边界**：错误输出自动脱敏敏感凭据，本地 HTML 工具箱通过 `aihud-bundle://` 严格限定在沙箱根目录内访问。

## License

基于 [MIT License](LICENSE) 开源。
