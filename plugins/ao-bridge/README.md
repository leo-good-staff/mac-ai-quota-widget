# ao-bridge 可选路由插件

供使用 Agent Orchestrator（AO）和多角色模型池的用户查看本机路由预览。核心余量采集独立运行。

**主仪表盘状态卡片**用于一眼查看高频信息。各 AI 渠道 Provider 提供余量卡。
安装并运行 ao-bridge 后，**AO 路由**卡直接出现在 AIQuotaHUD 首页网格，显示首选模型、
Watchdog 状态和 Codex 对齐状态。点击进入「AO 路由 · 升降档 & 三角色模型池」详情，
查看 Worker、Planner、Reviewer 的候选与配速。终端仪表盘 ai-quota-tui 同时自动显示路由区块。
未安装或服务未运行时，两端自动隐藏对应卡片和区块，普通用户无需安装插件。

**工具箱子页**用于按需操作，包括 2FA 验证码、WorkBuddy 登录和用户自定义的
`web_url`、`web_bundle`、`command` 工具。路由卡直接在首页查看，无需进入工具箱。

## 安装与配置

需要 macOS 14+、Python 3.11+、本机 AO 和已安装的核心组件。Watchdog 需由用户在 AO
侧独立管理。插件提供路由预览和本地池编辑，不启动 AO、不派发任务、不切换账号，也不替换系统的 ao-pool。

在本目录运行以下命令。首次安装会从 [示例](MODEL-POOLS.example.json) 初始化
`~/.config/ai-quota-hud/MODEL-POOLS.json`。已存在的配置不会被覆盖。

```bash
./install.sh --dry-run
./install.sh --no-launchd
# 将示例模型替换为本机使用的实际模型
open -e "$HOME/.config/ai-quota-hud/MODEL-POOLS.json"
~/.local/bin/ao-quota-bridge serve
```

前台运行按 Ctrl-C 停止。模型池根键 pools 下分别配置 worker、planner、reviewer 数组。
每项 model 为模型标识，channel 为执行通道，harness 为本地适配器，family 为模型家族，
weight 为正数基础权重，enabled 控制参与，effort 和 fast 可选。前台运行可用
`AI_QUOTA_POOLS` 指向另一份同结构文件。请勿放入服务地址、账号或凭证。
路由结合本地余量、冷却、近期使用次数及活跃任务计算，预览可能与实际派单不同。

停止前台进程后，可用以下命令注册开机启动、停止、恢复或卸载。

```bash
./install.sh
launchctl bootout "gui/$(id -u)/tech.luban.ao-quota-bridge"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/tech.luban.ao-quota-bridge.plist"
./install.sh --uninstall
```

卸载保留模型池配置。已停止服务并只需移除文件时加 `--no-launchd`。
核心安装器的 `--all` 不含本插件，另有 `--with-ao-bridge` 可选。

本插件的可选 MiniMax 与 WorkBuddy 本地 YAML 备用目录为 `~/.config/ai-quota-hud/ao-bridge/`。插件不会迁移既有文件。

## 本地 HTTP 契约与排障

```bash
curl --noproxy '*' --fail http://127.0.0.1:17786/health
curl --noproxy '*' --fail http://127.0.0.1:17786/v1/snapshot
```

### 模型池编辑（可选）

- `GET /v1/pools` 返回 `ok`、`revision`、`roles`（worker、planner、reviewer，含禁用项）、`channels`（每项含 channel 和 models）和 `model_capabilities[channel][model]`。CLI 可用 `list --schema` 查看相同数据。自定义模型可附加 `?channel=…&model=…` 查询能力。
- 条目包含从 0 开始的 index、channel、model、enabled、weight、effort、fast、tier 和 note。按条目或能力表中的 effort_mode、allowed_efforts、effort_hint 和 supports_fast 渲染。none 不传档位，binary 和 levels 只选返回的值。目录超时回退到已有模型。
- `POST /v1/pools/update` 使用 application/json，例如 `{"action":"update","role":"worker","index":0,"weight":2.5,"enabled":true}`。建议带上最新 revision 避免覆盖其他编辑。update 支持部分字段，add 传 channel 和 model 并省略 index，delete 只传角色、索引、操作及版本。权重范围 0.5–10。成功返回 `{"ok":true,"updated":true,"pools":…}` 并刷新快照。校验失败返回 400 和中文 error。离线或 404 时隐藏编辑入口。
- HUD 在路由详情点击「配置池」。终端按 m 进入，方括号切角色，上下选择，c/n 切来源和模型，e 切强度，空格切启用，+/- 改权重，f 切 Fast。终端修改立即保存。

### 路由快照

仅监听 IPv4 回环。GET /health 返回 200 和 `{"ok":true}`，仅表示服务可达。
GET /v1/snapshot 返回 200、application/json、Cache-Control: no-store。服务检测到余量快照、配速、路由或 Watchdog 状态文件变化时重新计算，输入不变时每 30 秒更新。
rotation 是 worker 视图，rotation_roles 按角色索引。每个视图含 state、candidates、
preview（最多三次预览）、window_minutes 和 omitted_count。候选含 model、provider、
quota_pct（0–100 或 null）、quota_state、eligible、score 和 pacing。
watchdog.state 可为 healthy、stale、stopped 或 unknown。codex.alignment 可为
aligned、drift、unverified 或 unknown。未知路径返回 404，非本机 Host 返回 403。
上游不可用时部分字段缺省，rotation.state 为 unavailable 代表暂无路由数据。

- 看不到卡片时检查端口占用、LaunchAgent 和上述两个地址。遇到已有其他安装时，脚本会拒绝覆盖，先确认其归属。
- 空候选时用 `python3 -m json.tool ~/.config/ai-quota-hud/MODEL-POOLS.json` 校验配置，检查 enabled 和本机 AO 状态。额度缺失时检查核心 daemon 快照。
- 服务读取本机模型池、路由状态和 daemon 快照，向本机 AO 查询活动任务与 Codex 对齐状态。本机其他进程可能查看或编辑模型池（包括读取备注），不要对外代理端口。
- scripts/ 内模型池管理命令有独立权限和副作用，服务仅调用 rotation --dashboard 与 watchdog daemon status。不要把脚本作为远程执行入口。独立测试需 pytest、jsonschema，在本目录运行 `python3 -m pytest -q`。

## 余量来源

仪表盘只读 `~/.config/ai-quota-hud/quota-snapshot.json`，可用 `AI_QUOTA_SNAPSHOT_FILE` 覆盖路径。
快照须为 v2，文件生成时间和渠道观测时间均在最近 30 分钟内。只采纳状态为 `ok` 的有效百分比，
多周期取最低余量，同时保留周、月重置时间和可用积分。缺失或过期时仪表盘显示未知，不主动请求供应商。

独立运行 `ao-pool.py` 时，常规查询按观测时间在快照和有效本地缓存之间择新，
认证阻断和手动覆盖优先。没有可用快照的渠道沿用原探测策略，显式 `quota --refresh` 可强制探测。

Kimi 直查按同次响应的 5 小时、周和共享月总（`limit_month_total`）取最低余量，
显示对应周期的重置时间。共享月总已包含 App 与 Code 消耗，`limit_month_code` 不再单独扣减。
月总只读 `used_ratio` 和 `reset_time`。5 小时和周优先读 `used_ratio`，缺少该字段时兼容
`remaining_ratio`。周、月余量分别用于配速。月总只有 `remaining_ratio` 时，月余量和月重置
留空，按有效的 5 小时和周余量取低值。仅当旧接口未返回 `limit_month_total` 字段时，
才读取本地补月供配速。组件条目的 `account_fp8` 和重置文件的 `kimi_fp8` 各自须与当前账号匹配，
一份文件的指纹不能证明另一份文件的归属。成功直查不沿用上次缓存的月余量或重置时间。

Kimi 私有缓存的 `last_ok.kimi_month_total_observed` 记录本次直查是否实测共享月总。
升级前缺少该标记的直查成功值不参与路由。有合格快照时使用快照，无快照时只读查询返回未知，
允许刷新时直接重查，无需清缓存。新缓存按原有效期复用。快照显示共享月总已耗尽时，
只有更新且实测了月总的直查结果才能覆盖它。认证阻断和手动覆盖仍优先。

## 按渠道切换降速保护

在 HUD 的「AO 路由」详情里点击「降速保护」下的渠道即可切换。盾牌打勾表示开启，灰色表示关闭。渠道来自所有角色的候选列表。关闭全局配速时，渠道设置保留，按钮暂时不可用。

也可以在插件目录执行以下命令。参数支持逗号分隔和重复指定，修改后显示生效配置。

```bash
python3 scripts/ao-pool.py pacing --disable-deficit codex,agy-gemini
python3 scripts/ao-pool.py pacing --enable-deficit codex --enable-deficit agy-gemini
python3 scripts/ao-pool.py pacing --show
```

两种方式共用 `~/.ao/state/quota-pacing.json` 的 `deficit_guard_disabled_providers` 数组，缺省为空。可用 ID 为 `codex`、`agy-gemini`、`agy-claude`、`kimi-code`、`bailian`、`minimax`、`codebuddy`（WorkBuddy）。免保护只取消赤字扣分，低余量跳过和正常盈余升档不变。Kimi 月额触发护栏时，免保护后得分保持中性，周额盈余也不会触发升档。

HUD 保存后调用本机 `POST /v1/snapshot/refresh` 立即重算，响应中的 `rotation_roles` 含更新后的候选分和 `pacing.deficit_guard_disabled`。命令行修改也可等下一次定时刷新。
