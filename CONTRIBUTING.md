# 贡献指南

欢迎按以下三类提交 Pull Request（PR）。请说明用户场景、影响的入口、兼容性、验证命令及结果。界面变更附脱敏截图。

## 1. AI 渠道仪表盘卡片

每家一个文件。逻辑路径 `daemon/providers/<provider>.py` 在本仓对应
`daemon/ai_quota_daemon/providers/<provider>.py`，可参考 codex.py。
实现 ProviderPlugin 的 `detect(home)` 和 `fetch(home, timeout)`，返回标准配额
（StandardQuota 在当前源码中由 `list[ChannelResult]` 表达），由 daemon 统一合并为
SnapshotV2。同步登记 providers、runner 以及 schema.py 的渠道顺序和元数据。
复用现有卡片协议，HUD 与 TUI 零改动。请在 daemon/tests/ 覆盖未配置、正常、多周期、
鉴权失败、超时、旧快照保留和脱敏，验证两端均能显示。

## 2. 独立可选插件

放在 `plugins/<plugin-name>/`。README.md 说明呈现为主仪表盘卡片、TUI 区块或
工具箱子页，列出依赖、配置、接口、安装、启停和卸载方法。提供独立 install.sh、
脱敏示例配置和独立测试。核心默认安装不得启用插件。验证未安装、离线和恢复三种状态。

## 3. 工具箱模板、Skill 或 MCP

在 skills/ 或 mcp/ 下提交。遵循 [CommandCardPayload 与 window.AIHUD 协议](skills/mac-ai-quota-widget/references/tool-development.md)。
列明权限与副作用，使用参数数组，限制超时，保留用户已有工具。不得触碰钥匙串或用户凭证。

## 提交前自检

- [ ] 用临时 HOME、模拟服务和脱敏夹具跑对应测试，全部通过。Python 在对应目录运行
  `python3 -m pytest -q`，Swift 运行 `hud/build.sh --test`，安装器运行 `./install.sh --dry-run`。
- [ ] `git diff --check` 通过。核对新增文件、测试、截图及提交历史，个人邮箱、内网路径、
  真实 Cookie、Token、密钥、签名标识和用户数据均为零泄漏。
- [ ] 补齐文档与复现步骤，标明尚未实测的平台和场景。
