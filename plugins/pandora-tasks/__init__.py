"""Pandora task board tools for Hermes Agent (Metis /rpc).

Hermes is a registered caller of Pandora's Metis service for the two task-board
upstream endpoints (M-20 item read, M-21 item write):

- ``task_list``     -> ``item_list``   (task board upstream; grouped by kind into
                                       schedule / todo / doing columns, same as 2.4)
- ``task_create``   -> ``item_op`` op=create
- ``task_update``   -> ``item_op`` op=update
- ``task_complete`` -> ``item_op`` op=complete (+ Psyche milestone event, task XP)
- ``task_cancel``   -> ``item_op`` op=cancel

Transport: ``POST {PANDORA_METIS_ENDPOINT}/rpc`` with ``Authorization: Bearer
$PANDORA_METIS_SERVICE_TOKEN`` and ``X-Caller-System: hermes``. Metis only trusts
the caller derived from the token + that header, and the hermes caller is allowed
the item read/write actions only.

Task state machine: the states are registered / ready / doing / blocked / done /
canceled / expired; a freshly created item becomes ready (unless due). A task
with an executor cannot skip doing, so call task_update(state="doing") first;
a todo without executor can be completed directly.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://127.0.0.1:19020/rpc"
DEFAULT_CALLER = "hermes"
DEFAULT_OWNER = "hermes"
DEFAULT_PSYCHE_ENDPOINT = "http://127.0.0.1:19070"
HTTP_TIMEOUT_SEC = 10.0
PSYCHE_TIMEOUT_SEC = 3.0
DEFAULT_LIST_LIMIT = 100
MAX_LIST_LIMIT = 500
# Growth ledger parameter table: task low tier = 10 xp (daily cap 15 on the ledger).
TASK_XP_AMOUNT = 10
TASK_XP_SOURCE = "task"


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _endpoint() -> str:
    return (os.environ.get("PANDORA_METIS_ENDPOINT") or DEFAULT_ENDPOINT).strip()


def _caller() -> str:
    return (os.environ.get("PANDORA_METIS_CALLER") or DEFAULT_CALLER).strip()


def _owner() -> str:
    return (
        os.environ.get("PANDORA_METIS_OWNER")
        or os.environ.get("PANDORA_PSYCHE_OWNER")
        or DEFAULT_OWNER
    ).strip()


def _psyche_endpoint() -> str:
    return (os.environ.get("PSYCHE_ENDPOINT") or DEFAULT_PSYCHE_ENDPOINT).strip()


def _rpc(action: str, params: dict, *, timeout: float = HTTP_TIMEOUT_SEC) -> dict:
    token = (os.environ.get("PANDORA_METIS_SERVICE_TOKEN") or "").strip()
    if not token:
        return {"error": "metis token missing (PANDORA_METIS_SERVICE_TOKEN)"}
    body = dict(params)
    body.setdefault("identity", {"owner_id": _owner()})
    envelope = {
        "request_id": f"hermes-{uuid.uuid4().hex[:16]}",
        "action": action,
        "params": body,
    }
    request = urllib.request.Request(
        _endpoint(),
        data=json.dumps(envelope, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Pandora-Door": os.environ.get("PANDORA_RPC_DOOR", ""),
            "Authorization": f"Bearer {token}",
            "X-Caller-System": _caller(),
        },
        method="POST",
    )
    try:
        with _opener().open(request, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
        except Exception:
            return {"error": f"metis HTTP {exc.code}", "detail": raw[:300]}
    except Exception as exc:
        return {"error": f"metis {action} request failed", "detail": str(exc)[:300]}
    if not isinstance(data, dict):
        return {"error": "metis returned a non-object response"}
    if data.get("ok") is True:
        out = data.get("data")
        return out if isinstance(out, dict) else {"data": out}
    return {
        "error": f"metis {action} failed",
        "code": data.get("code"),
        "reason": data.get("reason"),
        "transport": data.get("transport"),
    }


def _post_psyche_event(event: dict) -> tuple[bool, dict]:
    url = _psyche_endpoint().rstrip("/") + "/events"
    request = urllib.request.Request(
        url,
        data=json.dumps(event, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Pandora-Door": os.environ.get("PANDORA_RPC_DOOR", "")},
        method="POST",
    )
    try:
        with _opener().open(request, timeout=PSYCHE_TIMEOUT_SEC) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return True, payload if isinstance(payload, dict) else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return False, {"code": exc.code, "body": raw[:200]}
    except Exception as exc:
        return False, {"code": "transport", "message": str(exc)[:200]}


def _task_completed_event() -> dict:
    return {
        "event_id": f"hermes-{_owner()}-{uuid.uuid4().hex[:16]}",
        "event_type": "upgrade",
        "semantic_label": "milestone",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "payload": {
            "intensity": 2,
            "growth": {"amount": TASK_XP_AMOUNT, "source": TASK_XP_SOURCE},
        },
    }


def _item_brief(item: dict) -> dict:
    return {
        "item_id": item.get("item_id"),
        "title": item.get("title"),
        "kind": item.get("kind"),
        "state": item.get("state"),
        "due_ts": item.get("due_ts"),
        "source_ref": item.get("source_ref", ""),
    }


# -- tools -------------------------------------------------------------------


def task_list(args: dict, **kwargs) -> str:
    params: dict[str, Any] = {}
    date = str(args.get("date") or "").strip()
    if date:
        params["date"] = date
    try:
        limit = int(args.get("limit") or DEFAULT_LIST_LIMIT)
    except (TypeError, ValueError):
        limit = DEFAULT_LIST_LIMIT
    params["limit"] = max(1, min(MAX_LIST_LIMIT, limit))

    out = _rpc("item_list", params)
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    rows = out.get("items") or []
    columns: dict[str, list[dict]] = {"schedule": [], "todo": [], "doing": []}
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = str(row.get("kind") or "todo")
        if kind == "schedule":
            columns["schedule"].append(_item_brief(row))
        elif kind == "task":
            columns["doing"].append(_item_brief(row))
        else:
            columns["todo"].append(_item_brief(row))
    return json.dumps({"count": out.get("count", len(rows)), "columns": columns}, ensure_ascii=False)


def task_create(args: dict, **kwargs) -> str:
    title = str(args.get("title") or "").strip()
    if not title:
        return json.dumps({"error": "title is required"}, ensure_ascii=False)
    kind = str(args.get("kind") or "todo").strip().lower()
    if kind not in ("todo", "task", "schedule"):
        return json.dumps({"error": "kind must be todo, task or schedule"}, ensure_ascii=False)
    params: dict[str, Any] = {
        "op": "create",
        "instruction_id": f"hermes-task-{uuid.uuid4().hex}",
        "title": title,
        "kind": kind,
    }
    for key in ("due_ts", "start_ts"):
        value = args.get(key)
        if value not in (None, ""):
            params[key] = value
    out = _rpc("item_op", params)
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    return json.dumps(
        {
            "item_id": out.get("item_id"),
            "state": out.get("state"),
            "item": _item_brief(out.get("item") or {}),
        },
        ensure_ascii=False,
    )


def task_update(args: dict, **kwargs) -> str:
    item_id = str(args.get("item_id") or "").strip()
    if not item_id:
        return json.dumps({"error": "item_id is required"}, ensure_ascii=False)
    params: dict[str, Any] = {
        "op": "update",
        "item_id": item_id,
        "instruction_id": f"hermes-task-{uuid.uuid4().hex}",
    }
    fields: dict[str, Any] = {}
    title = args.get("title")
    if title not in (None, ""):
        params["title"] = str(title).strip()
    for key in ("due_ts", "start_ts"):
        value = args.get(key)
        if value not in (None, ""):
            fields[key] = value
    state = args.get("state")
    if state not in (None, ""):
        fields["state"] = str(state).strip().lower()
        if args.get("receipt_success") is True:
            fields["receipt_success"] = True
        reason = args.get("reason")
        if reason not in (None, ""):
            fields["reason"] = str(reason).strip()
        elif fields["state"] == "blocked":
            return json.dumps(
                {"error": "reason is required when setting state=blocked"}, ensure_ascii=False
            )
    if not fields and "title" not in params:
        return json.dumps(
            {"error": "nothing to update: pass title, due_ts, start_ts or state"},
            ensure_ascii=False,
        )
    if fields:
        params["fields"] = fields
    out = _rpc("item_op", params)
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    return json.dumps(
        {
            "item_id": out.get("item_id"),
            "state": out.get("state"),
            "item": _item_brief(out.get("item") or {}),
        },
        ensure_ascii=False,
    )


def task_complete(args: dict, **kwargs) -> str:
    item_id = str(args.get("item_id") or "").strip()
    if not item_id:
        return json.dumps({"error": "item_id is required"}, ensure_ascii=False)
    fields: dict[str, Any] = {"state": "done"}
    if args.get("receipt_success") is True:
        fields["receipt_success"] = True
    reason = args.get("reason")
    if reason not in (None, ""):
        fields["reason"] = str(reason).strip()
    out = _rpc(
        "item_op",
        {
            "op": "complete",
            "item_id": item_id,
            "instruction_id": f"hermes-task-{uuid.uuid4().hex}",
            "fields": fields,
        },
    )
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    result: dict[str, Any] = {
        "item_id": out.get("item_id"),
        "state": out.get("state"),
        "item": _item_brief(out.get("item") or {}),
    }
    if out.get("state") == "done":
        ok, detail = _post_psyche_event(_task_completed_event())
        result["xp_event"] = "posted" if ok else {"error": "psyche event failed", "detail": detail}
        result["xp_granted"] = TASK_XP_AMOUNT if ok else 0
    return json.dumps(result, ensure_ascii=False)


def task_cancel(args: dict, **kwargs) -> str:
    item_id = str(args.get("item_id") or "").strip()
    if not item_id:
        return json.dumps({"error": "item_id is required"}, ensure_ascii=False)
    fields: dict[str, Any] = {"state": "canceled"}
    reason = args.get("reason")
    if reason not in (None, ""):
        fields["reason"] = str(reason).strip()
    out = _rpc(
        "item_op",
        {
            "op": "cancel",
            "item_id": item_id,
            "instruction_id": f"hermes-task-{uuid.uuid4().hex}",
            "fields": fields,
        },
    )
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    return json.dumps(
        {
            "item_id": out.get("item_id"),
            "state": out.get("state"),
            "item": _item_brief(out.get("item") or {}),
        },
        ensure_ascii=False,
    )


SCHEMAS = {
    "task_list": {
        "name": "task_list",
        "description": (
            "List the user's Pandora task board (Metis items) and group them into the three board "
            "columns: schedule / todo / doing (items of kind task). Optional date filter in Asia/Shanghai "
            "calendar day (YYYY-MM-DD) on due or start time."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "date": {
                    "type": "string",
                    "description": "Optional day filter YYYY-MM-DD (Asia/Shanghai), matches due_ts or start_ts that day.",
                },
                "limit": {"type": "integer", "description": "Max items, 1-500 (default 100)."},
            },
        },
    },
    "task_create": {
        "name": "task_create",
        "description": (
            "Create one item on the user's Pandora task board: kind todo (待办, no executor, can be completed "
            "directly), task (任务, has executor and must go ready → doing → done), or schedule (日程, given a "
            "start time). due_ts / start_ts accept RFC3339 or YYYY-MM-DD (Asia/Shanghai)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Item title."},
                "kind": {
                    "type": "string",
                    "enum": ["todo", "task", "schedule"],
                    "description": "Item kind; default todo.",
                },
                "due_ts": {"type": "string", "description": "Optional due time (RFC3339 or YYYY-MM-DD)."},
                "start_ts": {"type": "string", "description": "Optional start time (RFC3339 or YYYY-MM-DD)."},
            },
            "required": ["title"],
        },
    },
    "task_update": {
        "name": "task_update",
        "description": (
            "Update an item's title, due_ts, start_ts, or move its state. Valid manual transitions: "
            "ready → doing; doing → blocked (reason required); blocked → doing; non-terminal → canceled "
            "(reason recommended). Use task_complete for done."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "item_id": {"type": "string", "description": "Item id from task_list / task_create."},
                "title": {"type": "string", "description": "New title (optional)."},
                "due_ts": {"type": "string", "description": "New due time (optional)."},
                "start_ts": {"type": "string", "description": "New start time (optional)."},
                "state": {
                    "type": "string",
                    "enum": ["doing", "blocked"],
                    "description": "Target state for an open item (doing / blocked).",
                },
                "reason": {"type": "string", "description": "Reason; required when state=blocked."},
            },
            "required": ["item_id"],
        },
    },
    "task_complete": {
        "name": "task_complete",
        "description": (
            "Mark an item as done. A todo without executor can be completed directly; a task item must be in "
            "doing first (pass receipt_success=true when a successful execution receipt exists). Completing a "
            "task grants task XP (10) through Pandora's growth ledger."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "item_id": {"type": "string", "description": "Item id to complete."},
                "receipt_success": {
                    "type": "boolean",
                    "description": "True when a successful execution receipt backs the completion.",
                },
                "reason": {"type": "string", "description": "Optional note."},
            },
            "required": ["item_id"],
        },
    },
    "task_cancel": {
        "name": "task_cancel",
        "description": "Cancel an open item on the task board (terminal state, cannot be revived).",
        "parameters": {
            "type": "object",
            "properties": {
                "item_id": {"type": "string", "description": "Item id to cancel."},
                "reason": {"type": "string", "description": "Optional cancel reason."},
            },
        },
    },
}

HANDLERS = {
    "task_list": task_list,
    "task_create": task_create,
    "task_update": task_update,
    "task_complete": task_complete,
    "task_cancel": task_cancel,
}


def register(ctx) -> None:
    """Register the Pandora task board tools."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(name=name, toolset="pandora_tasks", schema=schema, handler=HANDLERS[name])
