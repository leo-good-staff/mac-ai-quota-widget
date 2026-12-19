"""Line-delimited MCP, with stdout reserved for JSON-RPC responses."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from . import toolbox as tb

STRING = {"type": "string"}
CHANNEL = {"channel": STRING}
TOOL = {
    "tool": {
        "type": "object",
        "description": "HUD v1 tool or partial patch. Fields: name, runtime, size, icon, cmd (argv), cwd, timeoutSec, bundlePath, entryFile, url, healthUrl, autoStart, startCmd (argv), allowInsecureHTTP.",
    }
}
TOOLS = {
    "quota_status": ("Read redacted channel quotas", CHANNEL, []),
    "quota_refresh": ("Refresh via local daemon and read snapshot", CHANNEL, []),
    "toolbox_list": ("List registered custom tools", {}, []),
    "toolbox_scaffold": (
        "Create a starter and return a tool definition",
        {
            "slug": dict(STRING, pattern=tb.SLUG),
            "runtime": dict(STRING, enum=list(tb.RUNTIMES)),
            "name": STRING,
        },
        ["slug", "runtime"],
    ),
    "toolbox_validate": (
        "Validate a definition. Executes command tools locally. Only use reviewed code.",
        TOOL,
        ["tool"],
    ),
    "toolbox_add": (
        "Validate structure and register tool without rerunning commands",
        TOOL,
        ["tool"],
    ),
    "toolbox_update": (
        "Patch a tool by UUID without executing commands",
        {"id": STRING, **TOOL},
        ["id", "tool"],
    ),
    "toolbox_remove": (
        "Remove registration only",
        {
            "id": STRING,
            "delete_files": {"type": "boolean", "default": False, "enum": [False]},
        },
        ["id"],
    ),
}
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def safe_label(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value)


def timestamp(value):
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[0-9TZ:+.\-]{10,36}", value)
        else None
    )


def declared_periods(snapshot, row):
    # Only the channel's own short labels may cross this redaction boundary.
    registry = snapshot.get("provider_registry")
    for provider in registry if isinstance(registry, list) else []:
        if not isinstance(provider, dict) or provider.get("id") != row.get("provider"):
            continue
        ids, channels = provider.get("channel_ids"), provider.get("channels")
        if not isinstance(ids, list) or row["id"] not in ids or not isinstance(channels, list):
            continue
        for channel in channels:
            if not isinstance(channel, dict) or channel.get("id") != row["id"]:
                continue
            periods = channel.get("periods")
            if not isinstance(periods, list) or not 1 <= len(periods) <= 8:
                return {}
            labels = {}
            for period in periods:
                if not isinstance(period, dict):
                    return {}
                key, label = period.get("id"), period.get("label")
                if (not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", key)
                        or not isinstance(label, str) or len(label) > 6 or not label.isalnum()
                        or label in labels or key in labels.values()):
                    return {}
                labels[label] = key
            return labels
    # Legacy snapshots used the label as their only period identifier.
    return {"周": "week", "月": "month", "日": "day", "5h": "5h",
            "week": "week", "month": "month", "day": "day"}


def summary(root, channel):
    raw = tb.read_json(root / "quota-snapshot.json")
    tb.require(
        isinstance(raw, dict) and isinstance(raw.get("channels"), list),
        "invalid snapshot",
    )
    channels = []
    for row in raw["channels"]:
        if not isinstance(row, dict) or not safe_label(row.get("id")):
            continue
        if channel and channel not in (row["id"], row.get("provider")):
            continue
        gauges = []
        periods = declared_periods(raw, row)
        readings = row.get("gauges")
        for g in readings if isinstance(readings, list) else []:
            if not isinstance(g, dict) or not isinstance(label := g.get("period"), str):
                continue
            if label not in periods or g.get("period_id", periods[label]) != periods[label]:
                continue
            pct = g.get("remaining_pct")
            if type(pct) in (float, int) and 0 <= pct <= 100:
                gauges.append(
                    {
                        "period": g["period"],
                        "remaining_pct": pct,
                        "resets_at": timestamp(g.get("resets_at")),
                    }
                )
        item = {
            "id": row["id"],
            "status": row.get("status") if safe_label(row.get("status")) else "unknown",
            "gauges": gauges,
            "updated_at": timestamp(row.get("updated_at")),
        }
        if isinstance(row.get("credits"), dict):
            item["credits"] = {
                k: v
                for k, v in row["credits"].items()
                if k in ("remaining", "used", "total") and type(v) in (float, int)
            }
        channels.append(item)
    return {"generated_at": timestamp(raw.get("generated_at")), "channels": channels}


def call(name, args):
    tb.require(
        name in TOOLS and isinstance(args, dict), "unknown tool or invalid arguments"
    )
    _, fields, required = TOOLS[name]
    tb.require(
        set(required) <= args.keys() <= fields.keys(), "missing or unexpected arguments"
    )
    for k, v in args.items():
        tb.require(
            type(v)
            is {"string": str, "boolean": bool, "object": dict}[fields[k]["type"]],
            "invalid argument type",
        )
    root = (
        Path(os.environ.get("AI_QUOTA_CONFIG_DIR", "~/.config/ai-quota-hud"))
        .expanduser()
        .absolute()
    )
    tb.require(not root.is_symlink(), "unsafe configuration directory")
    if name.startswith("quota_"):
        channel = args.get("channel")
        tb.require(channel is None or safe_label(channel), "invalid channel")
        if name == "quota_refresh":
            exe = os.environ.get("AI_QUOTA_DAEMON_BIN", "~/.local/bin/ai-quota-daemon")
            cmd = [os.path.expanduser(exe), "refresh-now"]
            if channel:
                cmd.extend(["--provider", channel])
            try:
                subprocess.run(
                    cmd,
                    env={**os.environ, "AI_QUOTA_HOME": str(root)},
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                    check=True,
                )
            except subprocess.SubprocessError:
                raise ValueError("refresh failed or timed out") from None
        return summary(root, channel)
    if name == "toolbox_list":
        return tb.registry(root)["tools"]
    if name == "toolbox_scaffold":
        return tb.scaffold(root, **args)
    if name == "toolbox_validate":
        tb.validate(args["tool"])
        return {"valid": True}
    return tb.mutate(root, name, args)


def error(uid, code, msg):
    return {"jsonrpc": "2.0", "id": uid, "error": {"code": code, "message": msg}}


def dispatch(req):
    if (
        not isinstance(req, dict)
        or req.get("jsonrpc") != "2.0"
        or not isinstance(req.get("method"), str)
    ):
        return error(None, -32600, "Invalid Request")
    if "id" not in req:
        return None
    uid = req["id"]
    method = req["method"]
    params = req.get("params", {})
    if not isinstance(params, dict):
        return error(uid, -32602, "Invalid params")
    if method == "initialize":
        version = params.get("protocolVersion")
        result = {
            "protocolVersion": version if version in VERSIONS else VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "ai-quota-mcp", "version": "1.0.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": k,
                    "description": desc,
                    "inputSchema": {
                        "type": "object",
                        "properties": props,
                        "required": required,
                        "additionalProperties": False,
                    },
                }
                for k, (desc, props, required) in TOOLS.items()
            ]
        }
    elif method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in TOOLS:
            return error(uid, -32602, "Unknown tool")
        try:
            output = json.dumps(
                call(name, params.get("arguments", {})),
                ensure_ascii=False,
                allow_nan=False,
            )
            result = {"content": [{"type": "text", "text": output}]}
        except (ValueError, OSError, TypeError, RuntimeError, OverflowError) as e:
            message = (
                str(e)
                if type(e) is ValueError and len(str(e)) < 80
                else "Check file, permissions and tool definition"
            )
            result = {"isError": True, "content": [{"type": "text", "text": message}]}
    else:
        return error(uid, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": uid, "result": result}


def main():
    for line in sys.stdin.buffer:
        try:
            reply = dispatch(json.loads(line))
        except (ValueError, RecursionError):
            reply = error(None, -32700, "Parse error")
        except (TypeError, KeyError, OverflowError, OSError):
            reply = error(None, -32603, "Internal error")
        if reply is not None:
            print(json.dumps(reply), flush=True)
