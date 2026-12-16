"""HUD v1 tool definitions, validation and serialized registry writes."""

import fcntl
import ipaddress
import json
import math
import os
import re
import signal
import subprocess
import tempfile
import uuid
from pathlib import Path
from urllib.parse import unquote, urlsplit

RUNTIMES = ("command", "web_bundle", "web_url")
SIZES = ("compact", "standard", "wide")
FIELDS = {
    "command": {"cmd", "timeoutSec", "cwd"},
    "web_bundle": {"bundlePath", "entryFile"},
    "web_url": {"url", "healthUrl", "allowInsecureHTTP", "autoStart", "startCmd"},
}
SLUG = r"^[a-z0-9][a-z0-9_-]{0,47}$"

COMMAND = """#!/usr/bin/env python3
import json
from datetime import datetime
print(json.dumps({"title":"Clock","text":datetime.now().isoformat(timespec="seconds")}))
"""
HTML = """<!doctype html><html lang="zh"><meta charset="utf-8">
<title>示例</title><style>body{color-scheme:light dark;background:Canvas;color:CanvasText}</style>
<p id="theme"></p><button id="copy">复制主题</button>
<script>
const host = window.AIHUD;
function render() { document.querySelector('#theme').textContent = host?.theme || 'browser'; }
render();
window.addEventListener('aihud-theme-change', render);
document.querySelector('#copy').onclick = () => host?.copy(host.theme);
</script></html>
"""


def require(ok, message="invalid tool configuration"):
    if not ok:
        raise ValueError(message)


def string(value):
    return isinstance(value, str) and value.strip() and "\0" not in value


def argv(args):
    require(
        isinstance(args, list)
        and args
        and string(args[0])
        and all(isinstance(v, str) and "\0" not in v for v in args),
        "expected argv array",
    )


def validate_url(raw, allow):
    require(string(raw) and not re.search(r"[\s\\\x00-\x1f]", raw), "invalid URL")
    u = urlsplit(raw)
    require(
        u.scheme in ("http", "https")
        and u.hostname
        and u.username is None
        and u.port != 0
        and "%" not in u.hostname,
        "invalid URL",
    )
    host = u.hostname.removesuffix(".")
    if (
        u.scheme == "https"
        or allow
        or host in ("localhost", "::1")
        or host.endswith((".local", ".localhost"))
    ):
        return
    addr = ipaddress.IPv4Address(host)
    a, b, _, _ = addr.packed
    require(
        addr.is_loopback
        or a == 10
        or (a == 172 and 16 <= b <= 31)
        or (a, b) == (192, 168),
        "public HTTP needs allowInsecureHTTP",
    )


def validate_icon(icon):
    require(string(icon), "invalid icon")
    if icon.startswith(("file://", "/", "~/")):
        if icon.startswith("file://"):
            u = urlsplit(icon)
            require(u.netloc in ("", "localhost"))
            icon = unquote(u.path)
        p = Path(icon).expanduser()
        require(
            p.is_absolute()
            and p.suffix.lower()
            in (".png", ".jpg", ".jpeg", ".webp", ".icns", ".tiff", ".gif", ".heic")
            and p.is_file(),
            "invalid local image",
        )
    else:
        require(
            re.fullmatch(r"[a-z0-9]+(?:\.[a-z0-9]+)*", icon)
            or re.fullmatch(
                r"(?:[\U0001F000-\U0001FAFF\u2300-\u27ff][\ufe0f\U0001F3FB-\U0001F3FF]?){1,2}",
                icon,
            ),
            "invalid symbol or emoji",
        )


def payload(card):
    require(
        isinstance(card, dict)
        and any(
            card.get(k) is not None
            for k in (
                "title",
                "subtitle",
                "updatedAt",
                "text",
                "metrics",
                "items",
                "actions",
            )
        ),
        "expected CommandCardPayload",
    )

    def strings(obj, keys):
        for k in keys:
            require(
                obj.get(k) is None or isinstance(obj[k], str), "invalid card string"
            )

    strings(card, ("title", "subtitle", "updatedAt", "text"))
    for field in ("metrics", "items", "actions"):
        rows = card.get(field)
        if rows is None:
            continue
        require(isinstance(rows, list), "expected array")
        for row in rows:
            require(isinstance(row, dict) and string(row.get("label")))
            strings(row, ("value", "badge", "tone", "copy", "openUrl"))
            if field != "actions":
                require(isinstance(row.get("value"), str))
            if row.get("openUrl") is not None:
                validate_url(row["openUrl"], True)
            if row.get("cmd") is not None:
                argv(row["cmd"])
            if row.get("confirm") is not None:
                require(type(row["confirm"]) is bool)
            if row.get("progress") is not None:
                require(
                    type(row["progress"]) in (int, float)
                    and math.isfinite(row["progress"])
                    and 0 <= row["progress"] <= 1
                )


def trial(tool):
    args = tool["cmd"].copy()
    args[0] = os.path.expanduser(args[0])
    env = {
        key: os.environ[key]
        for key in ("HOME", "PATH", "LANG", "TMPDIR")
        if key in os.environ
    }
    # Keep command output and subprocess diagnostics out of the RPC stream.
    with (
        tempfile.TemporaryFile() as output,
        subprocess.Popen(
            args,
            cwd=os.path.expanduser(tool.get("cwd", "")) or None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as job,
    ):
        try:
            code = job.wait(timeout=min(8, tool.get("timeoutSec", 8)))
        except subprocess.TimeoutExpired:
            os.killpg(job.pid, signal.SIGKILL)
            raise ValueError("command timed out") from None
        require(code == 0, "command failed")
        output.seek(0)
        raw = output.read(262145)
        require(len(raw) <= 262144, "card exceeds 256 KiB")
        payload(json.loads(raw.decode("utf-8")))


def validate(tool, run=True):
    require(isinstance(tool, dict))
    runtime = tool.get("runtime", "web_url")
    require(
        runtime in RUNTIMES
        and set(tool) <= FIELDS[runtime] | {"name", "runtime", "icon", "size", "id"}
    )
    require(
        string(tool.get("name")) and len(tool["name"].strip()) <= 40, "invalid name"
    )
    require(tool.get("size", "standard") in SIZES, "invalid size")
    if "icon" in tool:
        validate_icon(tool["icon"])
    if runtime == "command":
        argv(tool.get("cmd"))
        t = tool.get("timeoutSec", 8)
        require(type(t) in (int, float) and 0 < t <= 60, "invalid timeout")
        if "cwd" in tool:
            require(string(tool["cwd"]) and Path(tool["cwd"]).expanduser().is_dir())
        if run:
            trial(tool)
    elif runtime == "web_bundle":
        entry = tool.get("entryFile", "index.html")
        root = tool.get("bundlePath")
        require(
            string(root)
            and string(entry)
            and "\\" not in entry
            and ".." not in Path(entry).parts
            and ".." not in Path(root).parts
            and not Path(entry).is_absolute(),
            "invalid bundle path",
        )
        folder = Path(root).expanduser().resolve()
        file = (folder / entry).resolve()
        require(
            folder.is_dir()
            and file.is_relative_to(folder)
            and file.is_file()
            and file.suffix.lower() in (".html", ".htm"),
            "missing or unsafe HTML entry",
        )
    else:
        allow = tool.get("allowInsecureHTTP", False)
        require(type(allow) is bool and type(tool.get("autoStart", False)) is bool)
        validate_url(tool.get("url"), allow)
        if "healthUrl" in tool:
            validate_url(tool["healthUrl"], allow)
        if "startCmd" in tool:
            argv(tool["startCmd"])


def scaffold(root, slug, runtime, name=None):
    require(
        isinstance(slug, str) and re.fullmatch(SLUG, slug) and runtime in RUNTIMES,
        "invalid slug or runtime",
    )
    tool = {
        "name": name if name is not None else slug[:40],
        "runtime": runtime,
        "size": "standard",
    }
    require(string(tool["name"]) and len(tool["name"]) <= 40)
    if runtime == "web_url":
        return dict(
            tool, url="https://example.org/", autoStart=False, allowInsecureHTTP=False
        )
    parent = root / "tools"
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not parent.is_symlink(), "unsafe tools directory")
    folder = parent / slug
    folder.mkdir(mode=0o700)
    if runtime == "command":
        file = folder / "main.py"
        file.write_text(COMMAND, encoding="utf-8")
        file.chmod(0o755)
        return dict(tool, cmd=[str(file)], timeoutSec=8)
    (folder / "index.html").write_text(HTML, encoding="utf-8")
    return dict(tool, bundlePath=str(folder), entryFile="index.html")


def read_json(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        return json.load(f)


def registry(root):
    try:
        doc = read_json(root / "toolbox.json")
    except FileNotFoundError:
        return {"version": 1, "tools": []}
    require(
        isinstance(doc, dict)
        and type(doc.get("version")) is int
        and doc["version"] == 1
        and isinstance(doc.get("tools"), list),
        "expected toolbox v1",
    )
    seen = set()
    for item in doc["tools"]:
        require(
            isinstance(item, dict)
            and string(item.get("name"))
            and string(item.get("id")),
            "invalid existing tool",
        )
        key = uuid.UUID(item["id"])
        require(key not in seen, "duplicate id")
        seen.add(key)
    return doc


def write(root, doc):
    with tempfile.NamedTemporaryFile(
        dir=root, mode="w", encoding="utf-8", delete=False
    ) as f:
        try:
            os.fchmod(f.fileno(), 0o600)
            json.dump(doc, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, root / "toolbox.json")
        finally:
            Path(f.name).unlink(missing_ok=True)


def mutate(root, op, args):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(
        os.open(root / ".toolbox.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600),
        "r+",
    ) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        doc = registry(root)
        items = doc["tools"]
        if op == "toolbox_add":
            item = dict(args["tool"], id=str(uuid.uuid4()).upper())
            items.append(item)
        else:
            uid = uuid.UUID(args["id"])
            index = next(
                (i for i, v in enumerate(items) if uuid.UUID(v["id"]) == uid), None
            )
            require(index is not None, "tool not found")
            item = items[index]
            if op == "toolbox_remove":
                require(
                    args.get("delete_files", False) is False,
                    "disk deletion is unsupported",
                )
                items.pop(index)
            else:
                patch = args["tool"]
                if patch.get("runtime", item.get("runtime", "web_url")) != item.get(
                    "runtime", "web_url"
                ):
                    item = {
                        k: v
                        for k, v in item.items()
                        if k in ("id", "name", "size", "icon")
                    }
                items[index] = item = {**item, **patch, "id": item["id"]}
        if op != "toolbox_remove":
            item.setdefault("runtime", "web_url")
            item.setdefault("size", "standard")
            validate(item, run=False)
        write(root, doc)
        return item
