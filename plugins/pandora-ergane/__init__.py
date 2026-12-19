"""Pandora Ergane 执行编排薄插件。常驻智能体前端以 caller=Hermes 接入 ergane-shell。"""
import json
import os
import urllib.error
import urllib.request

DEFAULT_ENDPOINT = "http://127.0.0.1:19096/rpc"


def _endpoint() -> str:
    return os.environ.get("PANDORA_ERGANE_ENDPOINT", DEFAULT_ENDPOINT)


def _service_token() -> str:
    """Ergane 服务令牌（全量鉴权后所有业务调用必需；进程级 env 注入）。"""
    return (os.environ.get("PANDORA_ERGANE_SERVICE_TOKEN") or "").strip()


def _call(action: str, params=None) -> str:
    body = {"action": action, "params": dict(params or {})}
    body["params"]["caller"] = "Hermes"
    data = json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    token = _service_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        _endpoint(), data=data, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": str(exc)[:300]}, ensure_ascii=False)


def ergane_arm_capability(args: dict, **kwargs) -> str:
    params = {k: v for k, v in args.items() if v is not None}
    params.setdefault("capability_req", {})
    return _call("ergane.arm.capability.query", params)


def ergane_task_dispatch(args: dict, **kwargs) -> str:
    params = {k: v for k, v in args.items() if v is not None}
    return _call("ergane.task.dispatch", params)


def ergane_trajectory_replay(args: dict, **kwargs) -> str:
    params = {k: v for k, v in args.items() if v is not None}
    return _call("ergane.trajectory.replay", params)


SCHEMAS = {
    "ergane_arm_capability": {
        "name": "ergane_arm_capability",
        "description": "Query execution arm capabilities (E-01 ergane.arm.capability.query).",
        "parameters": {"type": "object", "properties": {
            "capability_req": {"type": "object", "description": "Capability requirement; {} for all."},
        }},
    },
    "ergane_task_dispatch": {
        "name": "ergane_task_dispatch",
        "description": "Dispatch an execution task to an arm (E-05 ergane.task.dispatch).",
        "parameters": {"type": "object", "properties": {
            "exec_request": {"type": "object", "description": "Required dispatch request: exec_id/task fields."},
        }, "required": ["exec_request"]},
    },
    "ergane_trajectory_replay": {
        "name": "ergane_trajectory_replay",
        "description": "Replay an execution trajectory (E-12 ergane.trajectory.replay).",
        "parameters": {"type": "object", "properties": {
            "run_id": {"type": "string", "description": "Run id (or task_id)."},
            "task_id": {"type": "string", "description": "Task id alternative."},
        }},
    },
}

HANDLERS = {
    "ergane_arm_capability": ergane_arm_capability,
    "ergane_task_dispatch": ergane_task_dispatch,
    "ergane_trajectory_replay": ergane_trajectory_replay,
}


def register(ctx) -> None:
    """Register the Pandora Ergane tools."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name, toolset="pandora_ergane", schema=schema, handler=HANDLERS[name]
        )
