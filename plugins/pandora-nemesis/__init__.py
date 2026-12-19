"""Pandora Nemesis 凭据系统薄插件。常驻智能体前端以服务令牌 + caller=Hermes 接入。"""
import json
import os
import urllib.error
import urllib.request

DEFAULT_ENDPOINT = "http://127.0.0.1:19030/rpc"


def _endpoint() -> str:
    return os.environ.get("PANDORA_NEMESIS_ENDPOINT", DEFAULT_ENDPOINT)


def _token() -> str:
    return os.environ.get("NEMESIS_SERVICE_TOKEN", "").strip()


def _call(action: str, params=None) -> str:
    body = {"action": action, "params": dict(params or {})}
    body["params"]["caller"] = "Hermes"
    headers = {"Content-Type": "application/json"}
    token = _token()
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(
        _endpoint(), data=json.dumps(body).encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": str(exc)[:300]}, ensure_ascii=False)


def nemesis_issue(args: dict, **kwargs) -> str:
    return _call("issue", {k: v for k, v in args.items() if v is not None})


def nemesis_verify(args: dict, **kwargs) -> str:
    return _call("verify", {k: v for k, v in args.items() if v is not None})


def nemesis_revoke(args: dict, **kwargs) -> str:
    return _call("revoke", {k: v for k, v in args.items() if v is not None})


SCHEMAS = {
    "nemesis_issue": {
        "name": "nemesis_issue",
        "description": "Request a consequence credential from Nemesis (N-01 issue).",
        "parameters": {"type": "object", "properties": {
            "action_type": {"type": "string", "description": "Action type, e.g. file.write."},
            "action_digest": {"type": "string", "description": "64-hex action digest."},
            "task_id": {"type": "string", "description": "Task id."},
            "source": {"type": "string", "description": "Request source."},
            "grade": {"type": "string", "description": "Source grade, e.g. user-approved."},
            "risk_level": {"type": "string", "description": "Optional risk level."},
            "env_scope": {"type": "string", "description": "Optional env scope."},
            "who": {"type": "string", "description": "Optional who."},
        }, "required": ["action_type", "action_digest", "task_id", "source", "grade"]},
    },
    "nemesis_verify": {
        "name": "nemesis_verify",
        "description": "Verify a credential before executing (N-02 verify).",
        "parameters": {"type": "object", "properties": {
            "cred_id": {"type": "string", "description": "Credential id."},
            "action_digest": {"type": "string", "description": "Action digest."},
            "action_type": {"type": "string", "description": "Action type."},
            "who": {"type": "string", "description": "Executor identity."},
        }, "required": ["cred_id", "action_digest", "action_type", "who"]},
    },
    "nemesis_revoke": {
        "name": "nemesis_revoke",
        "description": "Revoke a credential or task credentials (N-03 revoke).",
        "parameters": {"type": "object", "properties": {
            "cred_id": {"type": "string", "description": "Credential id."},
            "task_id": {"type": "string", "description": "Task id alternative."},
            "who": {"type": "string", "description": "Revoking identity."},
            "reason": {"type": "string", "description": "Optional reason."},
        }, "required": ["who"]},
    },
}

HANDLERS = {
    "nemesis_issue": nemesis_issue,
    "nemesis_verify": nemesis_verify,
    "nemesis_revoke": nemesis_revoke,
}


def register(ctx) -> None:
    """Register the Pandora Nemesis tools."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name, toolset="pandora_nemesis", schema=schema, handler=HANDLERS[name]
        )
