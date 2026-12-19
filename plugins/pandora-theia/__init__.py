"""Pandora Theia 观测薄插件。常驻智能体前端以 params.caller=Hermes 只读接入。"""
import json
import os
import urllib.error
import urllib.request

DEFAULT_ENDPOINT = "http://127.0.0.1:19095/rpc"


def _endpoint() -> str:
    return os.environ.get("PANDORA_THEIA_ENDPOINT", DEFAULT_ENDPOINT)


def _call(action: str, params=None) -> str:
    body = {"action": action, "params": dict(params or {})}
    body["params"]["caller"] = "Hermes"
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        _endpoint(), data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": str(exc)[:300]}, ensure_ascii=False)


def theia_state_light(args: dict, **kwargs) -> str:
    return _call("state_light")


def theia_system_status(args: dict, **kwargs) -> str:
    return _call("system_status")


def theia_backup_status(args: dict, **kwargs) -> str:
    params = {k: v for k, v in args.items() if v is not None}
    return _call("backup_status_read", params)


SCHEMAS = {
    "theia_state_light": {
        "name": "theia_state_light",
        "description": "Read Theia state light (blue/yellow/red + reason_code).",
        "parameters": {"type": "object", "properties": {}},
    },
    "theia_system_status": {
        "name": "theia_system_status",
        "description": "Read Theia system status snapshot (green/yellow/red).",
        "parameters": {"type": "object", "properties": {}},
    },
    "theia_backup_status": {
        "name": "theia_backup_status",
        "description": "Read backup and restore drill status (Theia backup_status_read).",
        "parameters": {"type": "object", "properties": {
            "scope": {"type": "string", "description": "Scope, default all."},
            "object": {"type": "string", "description": "Optional object filter."},
        }},
    },
}

HANDLERS = {
    "theia_state_light": theia_state_light,
    "theia_system_status": theia_system_status,
    "theia_backup_status": theia_backup_status,
}


def register(ctx) -> None:
    """Register the Pandora Theia observation tools."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name, toolset="pandora_theia", schema=schema, handler=HANDLERS[name]
        )
