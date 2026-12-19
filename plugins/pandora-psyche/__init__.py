"""Pandora persona tools for Hermes Agent (psyche /rpc).

Calls Pandora's loopback persona service ``POST {PANDORA_PSYCHE_ENDPOINT}``
(default ``http://127.0.0.1:19070/rpc``) on behalf of one owner
(``PANDORA_PSYCHE_OWNER``, default ``primary``).

Psyche gates every interface by *caller* (the envelope ``src`` field), not by a
token, so the caller name is part of the contract:

- ``end``  -> P-09 growth export, P-10 state/reason read, X-05 growth projection
              (the end-client read faces; this plugin uses them by default)
- ``muse`` -> X-06 persona summary (eight traits, modulation, mood, bond tier,
              level). Psyche denies every other caller with
              ``PSYCHE__E_IDENTITY_MISMATCH``.

``psyche_persona`` therefore defaults its caller to ``PANDORA_PSYCHE_PERSONA_CALLER``
or ``muse`` — reading the persona summary means Hermes speaks as the Muse caller.
That is a role assumption, not a technicality: psyche trusts the declared caller
and expects the Iris gateway to be the only path that can claim an internal
caller name. Set ``PANDORA_PSYCHE_PERSONA_CALLER=end`` to stay in the end role
(the call will fail with psyche's own identity-mismatch error), or register
Hermes as a first-class Psyche caller (add it to ``Caller`` in
``crates/psyche/psyche-core/src/p.rs`` and to the X-06 whitelist in
``crates/psyche/psyche-server/src/actions.rs``) and pass that name here.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://127.0.0.1:19070/rpc"
DEFAULT_OWNER = "primary"
DEFAULT_CALLER = "hermes"
DEFAULT_PERSONA_CALLER = "hermes"
HTTP_TIMEOUT_SEC = 10.0


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _endpoint() -> str:
    return (os.environ.get("PANDORA_PSYCHE_ENDPOINT") or DEFAULT_ENDPOINT).strip()


def _owner() -> str:
    return (os.environ.get("PANDORA_PSYCHE_OWNER") or DEFAULT_OWNER).strip()


def _caller() -> str:
    return (os.environ.get("PANDORA_PSYCHE_CALLER") or DEFAULT_CALLER).strip()


def _persona_caller() -> str:
    return (os.environ.get("PANDORA_PSYCHE_PERSONA_CALLER") or DEFAULT_PERSONA_CALLER).strip()


def _service_token() -> str:
    """psyche 全量鉴权后的入向服务令牌（Bearer），缺令牌服务端 403 fail-closed。"""
    return (os.environ.get("PANDORA_PSYCHE_SERVICE_TOKEN") or "").strip()


def _post(envelope: dict) -> dict:
    headers = {"Content-Type": "application/json", "X-Pandora-Door": os.environ.get("PANDORA_RPC_DOOR", "")}
    token = _service_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        _endpoint(),
        data=json.dumps(envelope, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with _opener().open(request, timeout=HTTP_TIMEOUT_SEC) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
        except Exception:
            return {"error": f"psyche HTTP {exc.code}", "detail": raw[:300]}
    except Exception as exc:
        return {"error": "psyche request failed", "detail": str(exc)[:300]}
    if not isinstance(data, dict):
        return {"error": "psyche returned a non-object response"}
    if data.get("code"):
        return {
            "error": f"psyche {data.get('code')}",
            "detail": str(data.get("message") or "")[:300],
            "trace_id": data.get("trace_id"),
        }
    return data


def _action(action: str, caller: str) -> dict:
    return _post({"action": action, "src": caller, "owner_id": _owner()})


def _interface(interface: str, caller: str) -> dict:
    return _post({
        "interface": interface,
        "src": caller,
        "identity": _owner(),
        "body": {},
    })


def _denied_hint(out: dict) -> dict:
    """Make an identity-mismatch failure say what to do about it."""
    if out.get("error", "").endswith("PSYCHE__E_IDENTITY_MISMATCH"):
        return {
            **out,
            "hint": (
                "psyche gates this interface by caller. The end caller reads P-09 / P-10 / "
                "X-05; the persona summary (X-06) is served to the muse caller only. Either "
                "register Hermes as a Psyche caller, or set PANDORA_PSYCHE_PERSONA_CALLER."
            ),
        }
    return out


# -- tools -------------------------------------------------------------------


def psyche_persona(args: dict, **kwargs) -> str:
    """Eight traits, modulation, mood, bond tier and level (X-06 persona_get)."""
    caller = str(args.get("caller") or _persona_caller()).strip()
    out = _denied_hint(_action("persona_get", caller))
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    return json.dumps({
        "owner": out.get("owner"),
        "as_of_ms": out.get("as_of_ms"),
        "traits": out.get("traits") or [],
        "modulation": out.get("modulation"),
        "mood": out.get("mood"),
        "bond_tier": out.get("bond_tier"),
        "level": out.get("level"),
        "degraded": bool(out.get("degraded")),
        "degraded_reason": out.get("degraded_reason"),
    }, ensure_ascii=False)


def psyche_growth(args: dict, **kwargs) -> str:
    """Growth projection: level, exp, eight attribute bars, streak (X-05, end caller)."""
    caller = str(args.get("caller") or _caller()).strip()
    out = _denied_hint(_action("growth_get", caller))
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    return json.dumps(out, ensure_ascii=False)


def psyche_growth_export(args: dict, **kwargs) -> str:
    """Growth export: level, xp, bond, tier, eta, g (P-09, end caller)."""
    caller = str(args.get("caller") or _caller()).strip()
    out = _denied_hint(_interface("P-09", caller))
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    return json.dumps(out, ensure_ascii=False)


def psyche_state(args: dict, **kwargs) -> str:
    """State snapshot and the reason chain behind it (P-10, end caller)."""
    caller = str(args.get("caller") or _caller()).strip()
    out = _denied_hint(_interface("P-10", caller))
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    return json.dumps(out, ensure_ascii=False)


SCHEMAS = {
    "psyche_persona": {
        "name": "psyche_persona",
        "description": (
            "Read the Pandora persona summary for the configured owner (psyche X-06): the eight "
            "traits, modulation, mood, bond tier and level. Psyche serves this to the 'muse' caller "
            "only; the caller is taken from the 'caller' argument, else PANDORA_PSYCHE_PERSONA_CALLER."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "caller": {
                    "type": "string",
                    "description": "Psyche caller identity to declare (default: muse).",
                },
            },
        },
    },
    "psyche_growth": {
        "name": "psyche_growth",
        "description": (
            "Read the Pandora growth projection (psyche X-05): level, current exp, exp to next "
            "level, the eight attribute bars and the streak of days with positive growth."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "caller": {"type": "string", "description": "Psyche caller identity (default: end)."},
            },
        },
    },
    "psyche_growth_export": {
        "name": "psyche_growth_export",
        "description": (
            "Read the Pandora growth export (psyche P-09): level, xp, bond, bond tier, eta and g."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "caller": {"type": "string", "description": "Psyche caller identity (default: end)."},
            },
        },
    },
    "psyche_state": {
        "name": "psyche_state",
        "description": (
            "Read the Pandora state snapshot and the reason chain behind it (psyche P-10). "
            "Returns PSYCHE__E_NO_STATE when no snapshot exists yet."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "caller": {"type": "string", "description": "Psyche caller identity (default: end)."},
            },
        },
    },
}

HANDLERS = {
    "psyche_persona": psyche_persona,
    "psyche_growth": psyche_growth,
    "psyche_growth_export": psyche_growth_export,
    "psyche_state": psyche_state,
}


def register(ctx) -> None:
    """Register the Pandora persona tools."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(name=name, toolset="pandora_psyche", schema=schema, handler=HANDLERS[name])
