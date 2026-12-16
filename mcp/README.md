# AIQuotaHUD MCP

Python 3.11+ 标准库实现的 Model Context Protocol 服务。运行 `./ai-quota-mcp`，
或用 `bash mcp/install.sh` 从仓库根目录单独安装。安装器输出 Claude Desktop、
Cursor、Claude Code、Codex 配置。由客户端启动进程，stdin/stdout 使用 UTF-8
逐行 JSON-RPC 2.0，每行一个对象，无 Content-Length。支持 initialize、
notifications/initialized、ping、tools/list、tools/call。工具结果在 content[0].text
中，工具失败时 isError 为 true。没有 HTTP 监听端口。

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","clientInfo":{"name":"local","version":"1"},"capabilities":{}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"quota_status","arguments":{"channel":"kimi"}}}
```

- quota_status 只返回配额字段。quota_refresh 调用 daemon refresh-now，超时 30 秒后失败。两者均可传 channel。
- toolbox_list 列出自定义工具，含本地配置，勿向第三方转发。
- toolbox_scaffold 传 `{"slug":"clock","runtime":"command","name":"时钟"}`，返回配置。也支持 web_url 和 web_bundle。
- toolbox_validate 与 toolbox_add 均传 `{"tool":配置对象}`。先审阅再试跑，validate 会执行脚本，add 仅重复结构校验。
- toolbox_update 传 id 和 tool 补丁，保留原 ID。toolbox_remove 传 id，仅移除入口，delete_files 仅支持 false。
- 默认配置目录为 `~/.config/ai-quota-hud`。通过 AI_QUOTA_CONFIG_DIR 和 AI_QUOTA_DAEMON_BIN 指定测试目录与替身可执行文件。测试运行 `cd mcp && python3 -m pytest -q`。

只向可信客户端开放。脚本拥有本机用户权限，argv 不经过 shell 解析，仍须审查解释器参数、代码和动作。禁止传入或索取凭据。MCP 本身只读配额快照和工具注册表，刷新交给独立 daemon。详见[开发手册](../skills/mac-ai-quota-widget/references/tool-development.md)。
