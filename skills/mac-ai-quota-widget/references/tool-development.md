# 工具箱开发手册

工具箱在用户打开工具时加载内容。常驻的渠道或路由状态应接入仪表盘。先调用
`toolbox_scaffold` 生成配置，再编辑文件。slug 只允许 `^[a-z0-9][a-z0-9_-]{0,47}$`。
脚本和静态包生成在配置目录的 `tools/<slug>/`，已有目录会报错。

## 注册表 v1

`~/.config/ai-quota-hud/toolbox.json` 是用户私有的 UTF-8 文件，权限 0600。
以下仅为结构示例，禁止用示例覆盖真实文件。

```json
{
  "version": 1,
  "tools": [
    {
      "id": "41E67D5E-75F4-43BE-B705-05B182D59A05",
      "runtime": "web_url",
      "name": "示例",
      "url": "https://example.org/",
      "size": "standard",
      "icon": "globe"
    }
  ]
}
```

每项名称 1–40 字，添加时省略 id，服务生成大写 UUID。size 为 compact（380×520）、
standard（默认 520×640）、wide（720×680），实际受屏幕边缘限制。
icon 可省略，或用 SF Symbols 名称（如 `terminal`、`key.fill`）、Emoji（如 📱）、
可读的本机图片绝对路径、`~/` 或本机 file URL。图片支持 png、jpg、jpeg、webp、
icns、tiff、gif、heic。MCP 检查符号名称格式，HUD 按系统版本解析，不可用时回退默认图标。
编辑后用完整配置校验，更新时传 `{"id":"原 UUID","tool":{"name":"新名称"}}`。

## command 脚本卡片

`cmd` 为程序和参数的字符串数组，如 `["/usr/bin/env","python3","clock.py"]`，
`cwd` 指定脚本目录，建议用绝对路径。无需 shell 展开。timeoutSec 单位秒，HUD 限制
1–60 秒，默认 10 秒，MCP 试跑最多 8 秒。命令须退出 0，仅向 stdout 输出单个
UTF-8 JSON 对象，控制在 256 KiB 内。调试信息发往 stderr，不记录敏感数据。
将以下任一示例保存为脚本并执行 `chmod 755`。

```python
#!/usr/bin/env python3
import json
from datetime import datetime
print(json.dumps({"title":"本机时间","metrics":[{"label":"当前","value":datetime.now().strftime("%H:%M:%S")}]}))
```

```sh
#!/bin/sh
printf '%s\n' '{"title":"就绪","items":[{"label":"检查","value":"通过","tone":"ok","progress":1}]}'
```

### CommandCardPayload JSON Schema

顶层至少提供一个有效字段。title、subtitle、updatedAt 分别为标题、副标题、更新时间文本。
metrics 是摘要数字，items 是明细行，text 是正文，actions 是按钮。label 是标签，value
须为字符串，badge 是角标，progress 以 0–1 表示进度。tone 可用 ok、warn、error、info。
行内 copy 指定复制内容。按钮应只给一个动作，执行优先级为 copy、openUrl（HTTP/HTTPS）、
cmd（重新运行并渲染）。有副作用的命令必须设置 confirm 为 true，要求确认。
试跑只校验动作结构，不点击按钮。

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "anyOf": [{"required":["title"]},{"required":["subtitle"]},{"required":["updatedAt"]},{"required":["metrics"]},{"required":["items"]},{"required":["text"]},{"required":["actions"]}],
  "properties": {
    "title":{"type":"string"}, "subtitle":{"type":"string"},
    "updatedAt":{"type":"string"}, "text":{"type":"string"},
    "metrics":{"type":"array","items":{"type":"object","required":["label","value"],
      "properties":{"label":{"type":"string"},"value":{"type":"string"},"tone":{"type":"string"}}}},
    "items":{"type":"array","items":{"type":"object","required":["label","value"],
      "properties":{"label":{"type":"string"},"value":{"type":"string"},"badge":{"type":"string"},
        "tone":{"type":"string"},"progress":{"type":"number","minimum":0,"maximum":1},"copy":{"type":"string"}}}},
    "actions":{"type":"array","items":{"type":"object","required":["label"],
      "properties":{"label":{"type":"string"},"tone":{"type":"string"},"copy":{"type":"string"},
        "openUrl":{"type":"string","pattern":"^https?://"},"cmd":{"type":"array","minItems":1,"items":{"type":"string"}},
        "confirm":{"type":"boolean"}}}}
  }
}
```

## web_bundle 静态应用

`bundlePath` 指向本地目录，`entryFile` 默认 index.html。将 app.js、style.css 和资源放在
同目录或子目录，使用相对引用。不得跨目录、使用 .. 或越界软链接。下面是单文件 index.html。

```html
<!doctype html><meta charset="utf-8">
<button id="copy">复制主题</button><button id="wide">宽屏</button>
<script>
const host = window.AIHUD;
function update() { document.body.dataset.theme = host?.theme || 'light'; }
update();
window.addEventListener('aihud-theme-change', e => {
  document.body.dataset.theme = e.detail.theme;
});
document.querySelector('#copy').onclick = () => host?.copy(host.theme, {concealed:true});
document.querySelector('#wide').onclick = () => host?.resize('wide');
</script>
```

仅受信任的主框架可用宿主桥，包括本地包及 localhost、127.0.0.1、::1 页面。
局域网地址、其他 HTTPS 网站和内嵌 frame 无桥权限。theme 返回 light 或 dark。
copy 写系统剪贴板，concealed 仅设置隐藏标记，不提供加密或读取能力。
resize 接受三种 size，close() 返回工具箱。不要加载未审查的第三方脚本。

## web_url 现有服务

```json
{"runtime":"web_url","name":"本机预览","url":"http://127.0.0.1:8080/",
 "healthUrl":"http://127.0.0.1:8080/index.html",
 "startCmd":["/usr/bin/env","python3","-m","http.server","8080","--bind","127.0.0.1","--directory","/tmp/example-site"],
 "autoStart":false,"allowInsecureHTTP":false,"size":"wide"}
```

先将公开静态文件放入专用目录。url 是打开地址，healthUrl 为可选健康探针，缺省使用 url。
服务不可达时可用 startCmd 参数数组启动，autoStart 为 true 才允许自动启动。
服务可能在关闭页面后继续运行，需自行管理生命周期。校验阶段不会联网或启动服务。
默认支持 HTTPS、本机和局域网 HTTP。公网 HTTP 需明确设置 allowInsecureHTTP 为 true，
避免传输敏感信息。url 和 healthUrl 均不得含用户信息。
