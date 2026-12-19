# 贡献指南

欢迎按以下三类提交 Pull Request（PR）。请说明用户场景、影响的入口、兼容性、验证命令及结果。界面变更附脱敏截图。

## 1. AI 渠道仪表盘卡片

在 [daemon/ai_quota_daemon/providers/](daemon/ai_quota_daemon/providers/) 新增一个受信任的 Python 文件即可。
参考[双渠道示例](daemon/tests/fixtures/orbit.py)。该示例只用于临时环境，不随产品安装。

1. 文件名以小写字母开头，使用合法模块名。定义一个可无参实例化的 `ProviderPlugin` 子类。
   仅扫描包内同级普通 `.py` 文件，跳过符号链接。插件代码具有 daemon 的执行权限，需审查后随产品安装。
   模块导入与构造不得访问网络、凭据或用户状态。只在 `detect(home)` 本地探测，
   在 `fetch(home, timeout)` 采集，按渠道返回 `list[ChannelResult]`。
2. 定义 `provider_id`、`display_name`、`order`、`aliases` 和 `channels`。
   以 `order` 升序、来源 ID、渠道声明顺序排列，用户手动布局优先。ID 以小写字母或数字开头，
   允许小写字母、数字、下划线和连字符，最长 48。渠道 ID 全局唯一且稳定，用于图标覆盖和历史合并。
   同一来源可有多个同名渠道。不同来源争用 ID 时隔离冲突，别名不能占用其他 ID，歧义别名不生效。
3. 例如 `Channel("north", "北星", (Period("quarter", "季"), DAY), "M 8 1;L 15 14;L 1 14;Z", "△")`。
   每个来源 1–16 个渠道，每个渠道 1–8 个有序周期。周期 ID 和短标签各自唯一，标签限 1–6 个字母或数字，
   建议用一到两个字。返回 `GaugeWindow("季", 129600, 37)` 时匹配声明的标签，daemon 写出
   `period_id` 和兼容字段 `period`。月、周、日、5 小时可复用 `MONTH`、`WEEK`、`DAY`、
   `FIVE_HOURS`，其他周期在胶囊中使用中性色。缺测不虚构数据，超过三个仪表可横向滚动。
4. 默认图案是 16×16 坐标上的单色路径，奇偶填充，最多 4096 字节和 128 条指令。
   用分号分隔 `M x y`、`L x y`、`Q cx cy x y`、`C cx1 cy1 cx2 cy2 x y`、`Z`。
   图案随渠道声明写入 v2 的 `provider_registry`，不接受文件名或 URL。HUD 优先使用用户按渠道保存的图片，
   还原后使用声明图案，缺损时用通用图形。终端可另声明一个可打印的 `symbol` 字符。

在 macOS 14+ 安装好 Swift 编译器、Python 3.11+ 和 Rich 后，从仓库根目录运行以下命令。

```bash
preview_dir="$(mktemp -d)"
bash hud/Tests/plugin-smoke.sh "$preview_dir/quota-plugin.png"
```

脚本在临时 HOME 中验证插件发现、暂停时手动刷新、流式刷新、快照读回、浮窗与终端显示、图标替换和还原。
它将合成界面保存为 PNG，不启动常驻服务。请在 `daemon/tests/` 另行覆盖未配置、鉴权失败、超时、旧读数保留和脱敏。

**升级与加载**。首次升级需一起更新 daemon、HUD 和 TUI，使用 MCP 时一并更新并重启该进程。
HUD 构建与 TUI 安装会调用 [daemon/export_registry.py](daemon/export_registry.py) 生成
`provider-registry.json`，用于缺少注册表的旧快照。保留原设置、快照和用户图标。
之后只增加插件时，把模块安装到采集服务的 `ai_quota_daemon/providers/` 包内，重启采集服务并刷新即可。
暂停期间也可手动刷新。客户端无需为新插件增加代码或重新构建。

## 2. 独立可选插件

放在 `plugins/<plugin-name>/`。README.md 说明呈现为主仪表盘卡片、TUI 区块或
工具箱子页，列出依赖、配置、接口、安装、启停和卸载方法。提供独立 install.sh、
脱敏示例配置和独立测试。核心默认安装不得启用插件。验证未安装、离线和恢复三种状态。

## 3. 工具箱模板、Skill 或 MCP

在 `skills/` 或 `mcp/` 下提交。遵循 [CommandCardPayload 与 window.AIHUD 协议](skills/mac-ai-quota-widget/references/tool-development.md)。
列明权限与副作用，使用参数数组，限制超时，保留用户已有工具。不得触碰钥匙串或用户凭证。

## 提交前自检

- [ ] 用临时 HOME、模拟服务和脱敏夹具跑对应测试，全部通过。Python 在对应目录运行
  `python3 -m pytest -q`，Swift 运行 `hud/build.sh --test`，安装器运行 `./install.sh --dry-run`。
- [ ] `git diff --check` 通过。核对新增文件、测试、截图及提交历史，个人邮箱、内网路径、
  真实 Cookie、Token、密钥、签名标识和用户数据均为零泄漏。
- [ ] 补齐文档与复现步骤，标明尚未实测的平台和场景。
