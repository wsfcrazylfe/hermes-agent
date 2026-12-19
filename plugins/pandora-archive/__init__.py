"""Pandora session archive tool for Hermes Agent (Metis M-07 archive).

``session_archive`` submits a conversation transcript to Pandora's Metis
service as ``action=archive`` (M-07). Metis writes the original text to Rhea
(R-05, ``owner_system=metis``, ``doc_kind=conversation``), sends Mn-20 to
Mnemos for memory extraction, and when ``sink_templates`` is given triggers
Z-19 ``note.sink`` on the note service.

Transport: ``POST $PANDORA_METIS_ENDPOINT/rpc`` with
``Authorization: Bearer $PANDORA_METIS_SERVICE_TOKEN`` and
``X-Caller-System: hermes``.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
import uuid
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://127.0.0.1:19020/rpc"
DEFAULT_CALLER = "hermes"
DEFAULT_OWNER = "hermes"
HTTP_TIMEOUT_SEC = 60.0
SINK_TEMPLATES = ("decisions", "people", "methods", "topics")


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _endpoint() -> str:
    return (os.environ.get("PANDORA_METIS_ENDPOINT") or DEFAULT_ENDPOINT).strip()


def _token() -> str:
    return (os.environ.get("PANDORA_METIS_SERVICE_TOKEN") or "").strip()


def _caller() -> str:
    return (os.environ.get("PANDORA_METIS_CALLER") or DEFAULT_CALLER).strip()


def _owner() -> str:
    return (os.environ.get("PANDORA_METIS_OWNER") or DEFAULT_OWNER).strip()


def session_archive(args: dict) -> str:
    """Archive one conversation session through Metis M-07."""
    session_id = str(args.get("session_id") or "").strip() or str(uuid.uuid4())
    turns = args.get("turns") or []
    text = str(args.get("text") or "").strip()
    if not isinstance(turns, list) or (not turns and not text):
        raise RuntimeError("session_archive: turns or text is required")
    templates = [
        str(item).strip().lower()
        for item in (args.get("sink_templates") or [])
        if str(item).strip().lower() in SINK_TEMPLATES
    ]
    turn_to = max(1, len(turns)) if turns else 1
    params: dict[str, Any] = {
        "session_id": session_id,
        "scope": {"turn_from": 1, "turn_to": turn_to},
        "identity": {"owner_id": _owner()},
        "title": str(args.get("title") or "").strip() or f"对话 {session_id}",
    }
    if turns:
        params["turns"] = turns
    if text:
        params["transcript"] = text
    if templates:
        params["sink_templates"] = templates
    payload = {"request_id": str(uuid.uuid4()), "action": "archive", "params": params}
    token = _token()
    headers = {"Content-Type": "application/json", "X-Caller-System": _caller(), "X-Pandora-Door": os.environ.get("PANDORA_RPC_DOOR", "")}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        _endpoint(),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with _opener().open(request, timeout=HTTP_TIMEOUT_SEC) as response:
        body = json.loads(response.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError(
            f"metis archive failed: code={body.get('code')} reason={body.get('reason')}"
        )
    data = body.get("data") or {}
    return json.dumps({"ok": True, **data}, ensure_ascii=False)


SCHEMAS = {
    "session_archive": {
        "name": "session_archive",
        "description": (
            "Archive a conversation session into Pandora: original text goes to Rhea (R-05), "
            "memory extraction runs in Mnemos (Mn-20), optional note sink templates trigger "
            "Z-19 note.sink. Provide turns [{role, content}] or text; session_id optional."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "Session id (UUID); generated if omitted."},
                "turns": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Conversation turns as [{role: user|assistant, content: str}].",
                },
                "text": {"type": "string", "description": "Plain transcript text when turns is absent."},
                "title": {"type": "string", "description": "Archive title; defaults to 对话 <session_id>."},
                "sink_templates": {
                    "type": "array",
                    "items": {"type": "string", "enum": list(SINK_TEMPLATES)},
                    "description": "Note sink templates to trigger after archive.",
                },
            },
            "required": [],
        },
    },
}

HANDLERS = {"session_archive": session_archive}


def register(ctx) -> None:
    """Register the archive tool."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name, toolset="pandora_archive", schema=schema, handler=HANDLERS[name]
        )
