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
侧独立管理。回环服务仅提供路由预览和本地池编辑，不启动 AO、不派发任务、不切换账号，也不替换系统的 ao-pool。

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
`AI_QUOTA_POOLS` 指向另一份同结构文件。请勿放入服务地址、外部账号 ID、邮箱或凭证。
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

- `GET /v1/pools` 返回 `ok`、规范化的 `pools_path`、`revision`、`roles`（worker、planner、reviewer，含禁用项）、`channels`（每项含 channel 和 models）和 `model_capabilities[channel][model]`。CLI 可用 `list --schema` 查看相同数据。自定义模型可附加 `?channel=…&model=…` 查询能力。
- 条目包含从 0 开始的 index、channel、model、enabled、weight、effort、fast、tier 和 note。按条目或能力表中的 effort_mode、allowed_efforts、effort_hint 和 supports_fast 渲染。none 不传档位，binary 和 levels 只选返回的值。HTTP 路由在后台按来源异步获取动态目录（并发去重、保留上次成功结果，通用渠道成功缓存 60 秒、`codebuddy-cli` 本机 CLI 目录成功缓存 300 秒且超时 8 秒、失败或空结果 10 秒后重试），未就绪或异常时回退到已有模型且不阻塞响应；CLI `list --schema` 仍同步并发查询。
- `POST /v1/pools/update` 使用 application/json。仅独立单号默认池可沿用旧请求，例如 `{"action":"update","role":"worker","index":0,"weight":2.5,"enabled":true}`。集成或账号路由编辑还须回传下述来源和版本。update 支持部分字段，add 传 channel 和 model 并省略 index，delete 按角色和索引删除，不传条目字段。权重范围 0.5–10。成功返回 `{"ok":true,"updated":true,"pools":…}` 并刷新快照。校验失败返回 400 和中文 error。离线或 404 时隐藏编辑入口。
- HUD 在路由详情点击「配置池」。终端按 m 进入，方括号切角色，上下选择，c/n 切来源和模型，e 切强度，空格切启用，+/- 改权重，f 切 Fast。终端修改立即保存。

### 账号与随包 CLI

- 桥接与随包 `scripts/ao-pool.py` 共用 `AI_QUOTA_POOLS`。CLI 的 `--pools` 与该变量冲突时返回 `POOLS_SOURCE_MISMATCH`。未显式选池时，桥接沿用 `~/.config/ai-quota-hud/MODEL-POOLS.json`。跨进程集成须显式指向同一文件。本插件不会修改工作台技能或其配置。
- `revision` 和快照的 `pools_revision` 均为池文件原始字节的完整 SHA-256，小写十六进制每 8 位一组，共 8 组，用 ASCII 短横线连接。连续 64 位旧摘要不能用于保存。
- 显式设置 `AI_QUOTA_POOLS`（含指向默认路径或纯自动池）、存在 AO 执行账号或受管桶、任一角色含固定账号，或本次修改 `account` 时，增改删均须原样回传读取该池时的 `pools_path` 和 `revision`。路径只用于核对，不能选池。缺路径或错源返回 400，`error` 为 `POOLS_SOURCE_MISMATCH`，`message` 提示重读或升级。缺版本或版本不符也拒写。旧端无法回传来源时仅可查看，请升级后重读再保存。即使文件内容相同，也不能跨路径提交。
- `GET /v1/pools` 的 `channel_accounts[channel]` 是账号数组。取 `model_capabilities[channel][model].quota_provider` 对应的 `buckets[quota_provider]` 查看 `remaining_pct`、`status` 和 `error_code`。旧端缺字段或模型未知时不推断。AGY 的 Gemini 和 Claude 各有独立读数。
- 按角色和原始索引编辑。省略 `account` 保留原值，显式传 `"default"` 恢复自动。固定值只允许非敏感账号键。当前 Codex 和 AGY 仅可观测，`runtime_lock_verified` 与 `exec_verified` 均为 false，新增或改写固定号返回 400。可停用、删除既有固定行。
- `rotation --dashboard --json` 和 `pick --role worker --peek --json` 可预览。不带 `--peek` 的 pick 仍会记轮转。运行按 `candidate_key` 去重，`merged_indices` 保留合并的原行索引。自动行优先保留健康默认号，否则选已配对且有实测正余量的最高余量账号。同角色、渠道、模型按拟启动目标合并，存在任一启用固定行时保留严格绑定。有效窗口取最低值，0% 永不回选，只有没有健康或未知候选时才放宽到 0% 以上、5% 及以下。
- 只有随包 CLI 的 `spawn` 可派单。使用 `--account` 点名或选中固定行时，普通与 Fast 均须能证明全程锁定。当前两平台均拒发，不建会话、不发送、不记轮转、不修改全局设置。纯自动以已证账号为依据时，普通和 Fast 均用私有 `accountId` 空建会话，设置 Fast 前及首发前检查 `account.session` 归属和会话是否仍为空。无法核实则停派并返回 `AUTO_STARTUP_ACCOUNT_UNVERIFIED`，仅清理明确本次新建且再次确认为空的会话。首发后允许平台原生换号。私有轮转文件的 `dispatches` 在拒发前保存绑定和任务摘要，同一请求 ID 重试沿用原绑定。
- `quota set`、`quota clear`、`cooldown` 和 `clear-cooldown` 支持 `--account`。校准按桶和身份生效，不能覆盖 0% 或认证阻断。冷却按实际账号和模型生效，旧无归属记录不跟随默认账号。
- 降级前备份生效池至权限为 0600 的 `MODEL-POOLS.pre-rollback-<ts>.json`。停用所有固定行，保留其账号键，并停用重复的自动行。若某角色只剩固定行，维持停派并检查 `NO_AVAILABLE_MODEL`，不要删除账号键后启用。

### 执行账号与配额账号关联

插件只从本机 AO 的 `GET /api/v1/agents/accounts?cached=true` 同步执行账号。执行目录和关联分别存于
`~/.ao/state/ao-accounts.json` 与 `~/.ao/state/account-links.json`（0600，独立加锁并原子替换）。
可分别用 `AO_POOL_ACCOUNTS_FILE`、`AO_POOL_ACCOUNT_LINKS_FILE` 指定路径。插件不读取 Quota 的新旧登记或视图偏好。

先列出执行键，再用 Quota 快照中对应的配额键建立关联。以下键为示例，AGY 使用 `--channel ao-agy`。

```bash
python3 scripts/ao-pool.py accounts links --json
python3 scripts/ao-pool.py accounts link --channel ao-codex --ao-account aoa_0123456789ab --quota-account acc_example
python3 scripts/ao-pool.py accounts unlink --channel ao-codex --ao-account aoa_0123456789ab --quota-account acc_example
```

- 执行键标识 AO 槽位。显式不可变主体与工作区优先；这些主体键均缺失或为 null 时，在线 Codex 以规范邮箱和 `orgId`、在线 AGY 以规范邮箱生成完整身份版本，邮箱只在内存中参与哈希，绝不落盘。显示名、短指纹和槽位 ID 均不能单独证明身份。
- 默认使用手工确认。只有 AO 明确提供与 Quota 相同且双边唯一的规范 `claim_digest` 时才自动关联，不从未核验同源的 AO ID 推导该摘要。两端键已被占用返回 `LINK_CONFLICT`，身份冲突或缺证返回 `LINK_IDENTITY_CONFLICT`，均退出 2。解除关联会暂停该执行键的自动匹配，显式重新关联后恢复。
- 每次推荐重新验证两端完整身份版本、在线状态和唯一性。离线、换登、缺证、冲突或超龄时不再推荐。换登需核实新身份后解除旧关联并重新绑定。列表中 `paired` 表示当前关联有效，`recommendation_eligible` 表示有可推荐的正余量。
- 旧固定 `acc_*` 只有在插件独立保存的 `legacy_key_bindings` 含相同完整执行身份版本时才能解析。否则返回 `ACCOUNT_REBIND_REQUIRED`，同时阻断同角色、同渠道、同模型的自动行。可带原 `pools_path` 和 `revision` 停用旧行或显式改为自动。

### 路由快照

仅监听 IPv4 回环。GET /health 返回 200 和 `{"ok":true}`，仅表示服务可达。
GET /v1/snapshot 返回 200、application/json、Cache-Control: no-store。服务检测到余量快照、配速、路由、外部 `account-links.json` 或 Watchdog 状态文件变化时重新计算，输入不变时每 30 秒更新；自写缓存文件写入幂等并记录构建后时间戳，避免重复触发重建。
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

仪表盘读取 `~/.config/ai-quota-hud/quota-snapshot.json` v2。可用 `AI_QUOTA_HOME` 指定快照目录，或用 `AI_QUOTA_SNAPSHOT_FILE` 单独覆盖路径。
受管账号在配额缓存锁内重读磁盘快照，按执行键投影桶和默认号镜像。Codex 最长 900 秒，AGY 最长 1800 秒，
文件和账号观测时间均须有效。多周期取最低余量。快照撤回、损坏或无法读取时清除对应缓存，不回退直查或沿用旧值。
匿名单号无法证明与 AO 执行账号同号，不做账号关联（未配对默认账号可透传匿名单号真实余量读数，但保持 `paired=false`）。未进入账号路由的旧单号仍沿用既有探测与手动覆盖策略。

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
