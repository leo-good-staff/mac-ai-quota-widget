# mac-ai-quota-widget · AIQuotaHUD

macOS 14+ 原生菜单栏和桌面 AI 余量仪表盘，支持 Apple Silicon 和 Intel Mac。
独立采集，无需额外额度管理应用。使用 Xcode Command Line Tools、Python 3.11+，终端显示另需 rich。

```bash
./install.sh --dry-run
./install.sh
~/.local/bin/ai-quota-tui --once
```

## 核心架构

- daemon/ 并发采集，原子更新 `~/.config/ai-quota-hud/quota-snapshot.json`。
- hud/ 使用 SwiftUI、AppKit 和 WebKit 运行 AIQuotaHUD.app。build.sh 按宿主架构编译，
  也可设置 AI_QUOTA_ARCH=arm64 或 x86_64。优先稳定证书，缺少证书时使用 ad-hoc。
- tui/ 读取同一份本地快照，通过 Rich 渲染终端仪表盘。

## 仪表盘与工具箱

**主仪表盘状态卡片**用于一眼查看高频信息。各 AI 渠道 Provider 提供余量卡。
安装并运行 ao-bridge 后，**AO 路由**卡直接出现在 AIQuotaHUD 首页网格，显示首选模型、
Watchdog 状态和 Codex 对齐状态。点击进入「AO 路由 · 升降档 & 三角色模型池」详情，
查看 Worker、Planner、Reviewer 的候选与配速。终端仪表盘 ai-quota-tui 同时自动显示路由区块。
未安装或服务未运行时，两端自动隐藏对应卡片和区块，普通用户无需安装插件。

**工具箱子页**用于按需操作，包括 2FA 验证码、WorkBuddy 登录和用户自定义的
`web_url`、`web_bundle`、`command` 工具。路由卡直接在首页查看，无需进入工具箱。

## Agent 集成与可选插件

[零依赖 MCP](mcp/README.md) 和 [开放式 Skill](skills/mac-ai-quota-widget/SKILL.md)
让 AI 查询或刷新余量，也能自动开发、校验、添加和更新自定义工具。按
[工具开发手册](skills/mac-ai-quota-widget/references/tool-development.md)
从模板生成脚本或静态应用，审阅后试跑，再注册到工具箱。命令以当前用户权限运行。
安装器会打印 Claude Desktop、Claude Code、Codex 和 Cursor 配置。

```bash
./install.sh --with-mcp
./install.sh --with-skill --skill-dir "$HOME/.agents/skills/mac-ai-quota-widget"
./install.sh --all
./install.sh --with-ao-bridge
```

每行均为独立安装选择。默认只装核心三件套，--all 另加 MCP 和 Skill。
[ao-bridge 路由插件](plugins/ao-bridge/README.md) 需显式选装，并配置本机模型池。

## 6 家渠道自动探测

`ai-quota-daemon` 在本机自动探测以下渠道（未配置的渠道自动隐藏，不展示无效空卡片）：

| 渠道 | 探测来源 | 周期与余额展示 |
|---|---|---|
| **Codex** | `~/.codex/auth.json` | 5h / 周剩余百分比与重置时间 |
| **Antigravity (Gemini / Claude)** | `agy` CLI (`$AGY_BIN` 或 `PATH` / `~/.local/bin/agy`) | Gemini & Claude 双卡 5h / 周额度 |
| **Kimi** | `~/.kimi/credentials/kimi-code.json`（支持 `refresh_token` 自动静默续期） | 5h / 周 / 月额度与重置时间 |
| **阿里云百炼 (Token Plan)** | `bl` CLI (`$BL_BIN` 或 `PATH` / `~/.local/bin/bl`) | 月周期百分比与总积分余量 |
| **MiniMax** | `$MINIMAX_CODING_API_KEY` / `~/.config/ai-quota-hud/minimax.json` / `~/.kimi/config.toml` | 5h / 周额度与重置时间 |
| **WorkBuddy** | 菜单栏右键「连接 WorkBuddy」内置登录写入 `~/.config/ai-quota-hud/workbuddy-session.json` | 月周期积分余量（剩余/总额）与真实周期重置日 |

---

## 快速安装与卸载

### 环境要求

- macOS 14+（Apple Silicon 或 Intel）
- Xcode Command Line Tools（`xcode-select --install`，提供 `swiftc`）
- Python >= 3.11（支持系统 Python、`brew install python@3.12` 等）
- 可选：`rich`（仅 `ai-quota-tui` 终端渲染需要，`pip install rich`）

### 一键安装

```bash
./install.sh
```

脚本会自动完成以下工作（仅使用 `$HOME` 与 `$(id -u)`，无任何硬编码个人路径）：
1. 检查 macOS、`swiftc` 与 Python >= 3.11。
2. 安装独立采集核心到 `~/.local/share/ai-quota-daemon/` 并软链 `~/.local/bin/ai-quota-daemon`，注册 LaunchAgent `tech.luban.ai-quota-daemon`（`ProcessType=Standard`）。
3. 编译并签名 `AIQuotaHUD.app` 安装至 `/Applications/AIQuotaHUD.app`（优先自动选择本机稳定签名证书，无证书时自动回退 ad-hoc 签名），注册 LaunchAgent `tech.luban.ai-quota-hud`（`KeepAlive=true`，`ProcessType=Interactive`）。
4. 安装终端工具到 `~/.local/share/ai-quota-tui/` 并软链 `~/.local/bin/ai-quota-tui`。

常用安装参数：
- `./install.sh --dry-run`：仅预览将执行的步骤，不修改系统。
- `./install.sh --no-launchd`：安装文件并生成 plist，但不立即加载 `launchctl`。

### 一键卸载

```bash
./uninstall.sh
```

默认卸载 MCP、两个 LaunchAgent、`/Applications/AIQuotaHUD.app`、`~/.local/share/ai-quota-{daemon,tui}` 及对应 `~/.local/bin/` 软链，**并保留 `~/.config/ai-quota-hud/` 下的用户配置与登录态**；如需彻底清空配置，传入：

```bash
./uninstall.sh --purge-config
```

---

## 常用交互与快捷键

### 菜单栏 HUD (`AIQuotaHUD.app`)

- **左键菜单栏图标**：显示 / 隐藏桌面余量浮窗（显隐与坐标持久化）。
- **右键菜单栏图标或卡片**：
  - 「立即刷新」（并发流式刷新并实时更新每张卡片进度）
  - 「暂停 / 开启自动刷新」
  - 「连接 WorkBuddy」（打开内置 WKWebView 登录，自动保存并触发刷新）
  - 「工具箱」/「2FA 验证码」（支持 TOTP 2FA、嵌入式网页、本地沙箱 HTML 包、受控脚本命令卡片）
  - 「在终端打开 TUI」/「贴靠菜单栏下方」/「始终置顶或贴到桌面层」

### 终端 TUI (`ai-quota-tui`)

- `ai-quota-tui`：启动实时交互面板
- `ai-quota-tui --once`：输出单帧快照后退出
- `ai-quota-tui --compact`：紧凑视图
- 交互快捷键：
  - `r`：重载本地快照
  - `R`：触发全渠道并发探测（实时流式进度）
  - `p`：暂停 / 恢复后台自动刷新
  - `v`：切换完整 / 紧凑模式
  - `Tab` / `1` / `2`、`[` / `]`：切换底部扩展面板或角色池（仅当本机存在 AO 桥接时生效）
  - `q` / `Esc`：退出

---

## 隐私与安全原则

1. **全本地处理**：所有采集、缓存与渲染均在本机完成，不向任何第三方服务器遥测或上传额度数据。
2. **最小权限落盘**：快照（`quota-snapshot.json`）、WorkBuddy 会话（`workbuddy-session.json`）及自动刷新状态全部以目录 `0700` / 文件 `0600` 原子写入 `~/.config/ai-quota-hud/`。
3. **钥匙串存储**：2FA TOTP 密钥存入 macOS Keychain（支持本会话内存缓存以减少重复弹窗）。
4. **脱敏与零泄漏**：错误日志自动对 Bearer / Cookie / API Key / 邮箱脱敏，本地 HTML 工具箱通过 `aihud-bundle://` 严格限制在沙箱根目录内访问。

---

Skill 保留在用户选择的安装目录。可选桥在 plugins/ao-bridge/ 内独立卸载。
卸载时 --no-launchd 会跳过 launchctl，适用于未加载服务的隔离安装。

## 参与开发

请阅读 [贡献指南](CONTRIBUTING.md) 和 [开发入口](docs/README.md)。项目使用 [MIT License](LICENSE)。
