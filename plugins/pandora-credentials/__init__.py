"""Pandora credential custody plugin for Hermes Agent.

第三方凭据（微信读书 API Key 等）统一托管在 Pandora Hestia（H-26
credential_custody），Hermes 侧 .env 不再存第三方凭据。

- ``credential_save(name, secret)``   —— 密封落库（Hestia AES-256-GCM 字段级加密）
- ``credential_get(name)``            —— 解封取回（核对用）
- ``credential_delete(name)``         —— 物理删除

声明过的凭据（credential_map）在会话终端子进程 spawn 时经
``register_session_env`` 惰性从 Hestia 拉取并注入为环境变量，模型开终端
跑 curl 时直接可用。

Configuration via environment (all optional):

- ``PANDORA_HESTIA_ENDPOINT``     Hestia RPC endpoint, default ``http://127.0.0.1:19050/rpc``
- ``PANDORA_HESTIA_CALLER``       caller label sent to Hestia, default ``hermes``
- ``PANDORA_CREDENTIAL_OWNER``    凭据归属前端, default ``hermes``
- ``PANDORA_CREDENTIAL_MAP``     注入映射, ``凭据名:环境变量名`` 逗号分隔,
                                  default ``weread:WEREAD_API_KEY``
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://127.0.0.1:19050/rpc"
DEFAULT_CALLER = "hermes"
DEFAULT_OWNER = "hermes"
DEFAULT_CREDENTIAL_MAP = "weread:WEREAD_API_KEY"
HTTP_TIMEOUT_SEC = 15.0
SECRET_MAX_LEN = 4096


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _endpoint() -> str:
    return (os.environ.get("PANDORA_HESTIA_ENDPOINT") or DEFAULT_ENDPOINT).strip()


def _caller() -> str:
    return (os.environ.get("PANDORA_HESTIA_CALLER") or DEFAULT_CALLER).strip()


def _owner() -> str:
    return (os.environ.get("PANDORA_CREDENTIAL_OWNER") or DEFAULT_OWNER).strip()


def _credential_map() -> dict[str, str]:
    """credential_name -> env_var 映射。"""
    raw = (os.environ.get("PANDORA_CREDENTIAL_MAP") or DEFAULT_CREDENTIAL_MAP).strip()
    mapping: dict[str, str] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        name, _, env_var = item.partition(":")
        if name.strip() and env_var.strip():
            mapping[name.strip()] = env_var.strip()
    return mapping


def _service_token() -> str:
    """Hestia 服务令牌（Hestia 全量鉴权后所有业务调用必需；进程级 env 注入）。"""
    return (os.environ.get("PANDORA_HESTIA_SERVICE_TOKEN") or "").strip()


def _hestia_call(action: str, **params: Any) -> dict:
    payload = {"method": "credential_custody", "params": {"action": action, "caller": _caller()}}
    payload["params"].update(params)
    headers = {"Content-Type": "application/json"}
    token = _service_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        _endpoint(),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with _opener().open(request, timeout=HTTP_TIMEOUT_SEC) as response:
            body = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as error:
        return {"code": -1, "message": f"hestia unreachable: {error}"}
    if body.get("code") != 0:
        return {"code": body.get("code"), "message": body.get("message"), "detail": body.get("detail")}
    return {"code": 0, "data": body.get("data") or {}}


def credential_save(args: dict, **kwargs: Any) -> str:
    name = str(args.get("name") or "").strip()
    secret = str(args.get("secret") or "")
    if not name or not secret:
        return json.dumps({"ok": False, "reason": "name_and_secret_required"})
    if len(secret) > SECRET_MAX_LEN:
        return json.dumps({"ok": False, "reason": "secret_too_long", "limit": SECRET_MAX_LEN})
    result = _hestia_call("put", owner=_owner(), name=name, secret=secret)
    if result["code"] != 0:
        return json.dumps({"ok": False, "reason": "hestia_error", "detail": result.get("detail")})
    data = result["data"]
    return json.dumps({"ok": True, "credential_ref": data.get("credential_ref"), "is_new": data.get("is_new")})


def credential_get(args: dict, **kwargs: Any) -> str:
    name = str(args.get("name") or "").strip()
    if not name:
        return json.dumps({"ok": False, "reason": "name_required"})
    result = _hestia_call("get", owner=_owner(), name=name)
    if result["code"] != 0:
        return json.dumps({"ok": False, "reason": "not_found", "detail": result.get("detail")})
    data = result["data"]
    # 回显尾部核对用：不打印全文，只给尾 4 位与长度。
    secret = str(data.get("secret") or "")
    return json.dumps({
        "ok": True,
        "credential_ref": data.get("credential_ref"),
        "secret_tail": secret[-4:] if secret else "",
        "secret_len": len(secret),
    })


def credential_delete(args: dict, **kwargs: Any) -> str:
    name = str(args.get("name") or "").strip()
    if not name:
        return json.dumps({"ok": False, "reason": "name_required"})
    result = _hestia_call("delete", owner=_owner(), name=name)
    if result["code"] != 0:
        return json.dumps({"ok": False, "reason": "not_found", "detail": result.get("detail")})
    return json.dumps({"ok": True, "deleted": True})


SCHEMAS: dict[str, dict] = {
    "credential_save": {
        "type": "function",
        "function": {
            "name": "credential_save",
            "description": (
                "把第三方凭据（API Key 等）密封存入 Pandora Hestia 托管"
                "（AES-256-GCM 加密落库，按 owner+name 幂等）。"
                "用户说『把这个 key 存起来』时调用：name 填凭据名（如 weread），"
                "secret 填原文。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "凭据名，如 weread"},
                    "secret": {"type": "string", "description": "凭据原文"},
                },
                "required": ["name", "secret"],
            },
        },
    },
    "credential_get": {
        "type": "function",
        "function": {
            "name": "credential_get",
            "description": (
                "核对已托管凭据（不回显全文，只回尾 4 位与长度）。"
                "用户问『我存的 key 还在吗』时调用。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "凭据名，如 weread"},
                },
                "required": ["name"],
            },
        },
    },
    "credential_delete": {
        "type": "function",
        "function": {
            "name": "credential_delete",
            "description": "物理删除 Hestia 托管的凭据（用户明确要求删除时调用）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "凭据名，如 weread"},
                },
                "required": ["name"],
            },
        },
    },
}

HANDLERS = {
    "credential_save": credential_save,
    "credential_get": credential_get,
    "credential_delete": credential_delete,
}


def _session_env_resolver(session_id: str) -> dict[str, str] | None:
    """会话终端子进程 spawn 时惰性拉取声明过的凭据并注入环境变量。"""
    mapping = _credential_map()
    if not mapping:
        return None
    injected: dict[str, str] = {}
    for name, env_var in mapping.items():
        result = _hestia_call("get", owner=_owner(), name=name)
        if result["code"] == 0 and result.get("data", {}).get("secret"):
            injected[env_var] = str(result["data"]["secret"])
        else:
            logger.warning("credential %s unavailable for session env injection: %s", name, result.get("message"))
    return injected or None


def register(ctx) -> None:
    """Register the credential tools and the session env provider."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(name=name, toolset="pandora_credentials", schema=schema, handler=HANDLERS[name])
    try:
        names = list(_credential_map().values())
        if names:
            ctx.register_session_env(names, _session_env_resolver)
            logger.info("pandora-credentials: session env injection armed for %s", names)
    except Exception as error:  # noqa: BLE001 — env 注册失败不得挡工具注册
        logger.warning("pandora-credentials: session env registration failed: %s", error)
