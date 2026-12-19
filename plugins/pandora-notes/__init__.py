"""Pandora notes tools for Hermes Agent (noted /rpc).

Calls Pandora's loopback notes service ``POST {PANDORA_NOTE_ENDPOINT}/rpc``
(``{"action", "input"}`` envelope) on behalf of a fixed owner
(``PANDORA_NOTE_OWNER``, default ``hermes``):

- ``note_search``  -> ``note.query.run``   (list notes / filter by title or tag)
- ``note_read``    -> ``note.present``     (editor render model flattened to text)
- ``note_create``  -> ``note.block.sync``  (new note with paragraph blocks)
- ``note_append``  -> ``note.present`` + ``note.block.sync`` (full-block write-back)
- ``note_delete``  -> ``note.note.delete`` (soft delete into recycle bin)

Note: ``note.block.sync`` is a full-list sync -- blocks missing from the request
are soft-deleted. ``note_append`` therefore re-sends every existing block
(existing blocks are re-numbered with sequential order keys, which matches how
this plugin creates them) and adds the new paragraph blocks after them.
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
import uuid
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://127.0.0.1:19110/rpc"
DEFAULT_OWNER = "hermes"
DEFAULT_COLLECTION = "personal"
HTTP_TIMEOUT_SEC = 20.0
DEFAULT_SEARCH_LIMIT = 20
MAX_SEARCH_LIMIT = 200
MAX_APPEND_CHARS = 20000


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _endpoint() -> str:
    return (os.environ.get("PANDORA_NOTE_ENDPOINT") or DEFAULT_ENDPOINT).strip()


def _owner() -> str:
    return (os.environ.get("PANDORA_NOTE_OWNER") or DEFAULT_OWNER).strip()


def _service_token() -> str:
    """noted 全量鉴权后的入向服务令牌（Bearer），缺令牌服务端 401 fail-closed。"""
    return (os.environ.get("PANDORA_NOTE_SERVICE_TOKEN") or "").strip()


def _rpc(action: str, payload: dict) -> dict:
    body = dict(payload)
    body["identity"] = {"owner_id": _owner()}
    headers = {"Content-Type": "application/json", "X-Pandora-Door": os.environ.get("PANDORA_RPC_DOOR", "")}
    token = _service_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        _endpoint(),
        data=json.dumps({"action": action, "input": body}, ensure_ascii=False).encode("utf-8"),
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
            return {"error": f"noted HTTP {exc.code}", "detail": raw[:300]}
    except Exception as exc:
        return {"error": f"noted {action} request failed", "detail": str(exc)[:300]}
    if not isinstance(data, dict):
        return {"error": "noted returned a non-object response"}
    if data.get("ok") is True:
        out = data.get("output")
        return out if isinstance(out, dict) else {"output": out}
    err = data.get("error") or {}
    message = err.get("message") if isinstance(err, dict) else str(err)
    return {"error": f"noted {action} failed", "detail": str(message or data)[:300]}


def _paragraphs(text: str) -> list[str]:
    """Split text into non-empty paragraph chunks separated by blank lines."""
    cleaned = (text or "").replace("\r\n", "\n").strip()
    if not cleaned:
        return []
    parts = [p.strip() for p in re.split(r"\n\s*\n", cleaned)]
    return [p for p in parts if p]


def _order_key(index: int) -> str:
    return f"{index:06d}"


def _render_block_text(block: dict) -> str:
    props = block.get("props") or {}
    kind = str(block.get("block_type") or "")
    text = str(props.get("text") or "")
    if kind == "heading":
        try:
            level = max(1, min(6, int(props.get("level") or 1)))
        except (TypeError, ValueError):
            level = 1
        return ("#" * level) + " " + text
    if kind == "code":
        return f"```\n{text}\n```"
    if kind == "divider":
        return "---"
    if kind == "list":
        items = props.get("items")
        if isinstance(items, list) and items:
            return "\n".join("- " + str(item) for item in items)
        return text
    if kind in ("paragraph", "quote", "callout", "table", "region_quote", "decision",
                "people", "method", "topic", "image", "attachment", "embed"):
        return text or json.dumps(props, ensure_ascii=False)
    return text or json.dumps(props, ensure_ascii=False)


# -- tools -------------------------------------------------------------------


def note_search(args: dict, **kwargs) -> str:
    query = str(args.get("query") or "").strip()
    tag = str(args.get("tag") or "").strip()
    try:
        limit = int(args.get("limit") or DEFAULT_SEARCH_LIMIT)
    except (TypeError, ValueError):
        limit = DEFAULT_SEARCH_LIMIT
    limit = max(1, min(MAX_SEARCH_LIMIT, limit))

    query_def: dict[str, Any] = {}
    filters = {}
    if query:
        filters["note.title"] = query
    if tag:
        filters["tag.path"] = tag
    if filters:
        query_def["filter"] = filters

    out = _rpc("note.query.run", {"query_def": query_def})
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    rows = out.get("rows") or []
    notes = []
    for row in rows[:limit]:
        notes.append({
            "note_id": row.get("note_id"),
            "title": row.get("title"),
            "tags": row.get("tags") or [],
            "block_count": row.get("block_count"),
            "created_at": row.get("created_at"),
        })
    return json.dumps({
        "count": len(notes),
        "total": len(rows),
        "truncated": bool(out.get("truncated")) or len(rows) > limit,
        "notes": notes,
    }, ensure_ascii=False)


def _present(note_id: str) -> dict:
    return _rpc("note.present", {
        "presentation_request_id": f"hermes-{uuid.uuid4().hex}",
        "view_kind": "editor",
        "note_id": note_id,
    })


def note_read(args: dict, **kwargs) -> str:
    note_id = str(args.get("note_id") or "").strip()
    if not note_id:
        return json.dumps({"error": "note_id is required"}, ensure_ascii=False)
    out = _present(note_id)
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    model = out.get("render_model") or {}
    blocks = model.get("blocks") or []
    lines = [_render_block_text(b) for b in blocks]
    return json.dumps({
        "note_id": model.get("note_id") or note_id,
        "title": model.get("title") or "",
        "note_version": model.get("note_version"),
        "block_count": len(blocks),
        "text": "\n\n".join(line for line in lines if line),
    }, ensure_ascii=False)


def note_create(args: dict, **kwargs) -> str:
    title = str(args.get("title") or "").strip()
    content = str(args.get("content") or "")
    if not title:
        return json.dumps({"error": "title is required"}, ensure_ascii=False)
    paras = _paragraphs(content)
    if not paras:
        return json.dumps({"error": "content is required"}, ensure_ascii=False)
    blocks = [
        {"block_type": "paragraph", "order_key": _order_key(i + 1), "props": {"text": text}}
        for i, text in enumerate(paras)
    ]
    out = _rpc("note.block.sync", {
        "title": title,
        "noteset_id": "",
        "collection_id": str(args.get("collection_id") or DEFAULT_COLLECTION),
        "base_version": 0,
        "blocks": blocks,
    })
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    return json.dumps({
        "note_id": out.get("note_id"),
        "version": out.get("version"),
        "created": out.get("created"),
        "block_count": len(blocks),
    }, ensure_ascii=False)


def note_append(args: dict, **kwargs) -> str:
    note_id = str(args.get("note_id") or "").strip()
    content = str(args.get("content") or "")[:MAX_APPEND_CHARS]
    if not note_id:
        return json.dumps({"error": "note_id is required"}, ensure_ascii=False)
    paras = _paragraphs(content)
    if not paras:
        return json.dumps({"error": "content is required"}, ensure_ascii=False)
    current = _present(note_id)
    if "error" in current:
        return json.dumps(current, ensure_ascii=False)
    model = current.get("render_model") or {}
    existing = model.get("blocks") or []
    blocks = []
    for i, block in enumerate(existing):
        blocks.append({
            "block_id": block.get("block_id"),
            "block_type": block.get("block_type"),
            "order_key": _order_key(i + 1),
            "props": block.get("props") or {},
            "review_flag": block.get("review_flag") or "current",
        })
    start = len(existing)
    for j, text in enumerate(paras):
        blocks.append({
            "block_type": "paragraph",
            "order_key": _order_key(start + j + 1),
            "props": {"text": text},
        })
    out = _rpc("note.block.sync", {
        "note_id": note_id,
        "title": model.get("title") or "",
        "noteset_id": "",
        "collection_id": DEFAULT_COLLECTION,
        "base_version": int(model.get("note_version") or 0),
        "blocks": blocks,
    })
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    if out.get("conflict"):
        return json.dumps({
            "error": "version conflict; read the note again before appending",
            "conflict": True,
            "conflict_detail": out.get("conflict_detail"),
        }, ensure_ascii=False)
    return json.dumps({
        "note_id": out.get("note_id") or note_id,
        "version": out.get("version"),
        "block_count": len(blocks),
        "appended": len(paras),
    }, ensure_ascii=False)


def note_delete(args: dict, **kwargs) -> str:
    note_id = str(args.get("note_id") or "").strip()
    if not note_id:
        return json.dumps({"error": "note_id is required"}, ensure_ascii=False)
    out = _rpc("note.note.delete", {"note_id": note_id})
    if "error" in out:
        return json.dumps(out, ensure_ascii=False)
    return json.dumps({
        "note_id": note_id,
        "state": out.get("state"),
        "purge_after": out.get("purge_after"),
    }, ensure_ascii=False)


SCHEMAS = {
    "note_search": {
        "name": "note_search",
        "description": (
            "Search or list the user's Pandora notes (noted). Without arguments it lists the most "
            "recent notes; query filters by title keyword, tag filters by tag path."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Title keyword to filter by (optional)."},
                "tag": {"type": "string", "description": "Tag path filter (optional)."},
                "limit": {"type": "integer", "description": "Max notes to return, 1-200 (default 20)."},
            },
        },
    },
    "note_read": {
        "name": "note_read",
        "description": "Read one Pandora note by note_id; returns its title and full text.",
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string", "description": "Note id from note_search / note_create."},
            },
            "required": ["note_id"],
        },
    },
    "note_create": {
        "name": "note_create",
        "description": "Create a new Pandora note with a title and text content (blank-line separated paragraphs).",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Note title."},
                "content": {"type": "string", "description": "Note body text; blank lines separate paragraphs."},
            },
            "required": ["title", "content"],
        },
    },
    "note_append": {
        "name": "note_append",
        "description": (
            "Append text to the end of an existing Pandora note (keeps existing content). "
            "Returns the new note version."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string", "description": "Target note id."},
                "content": {"type": "string", "description": "Text to append; blank lines separate paragraphs."},
            },
            "required": ["note_id", "content"],
        },
    },
    "note_delete": {
        "name": "note_delete",
        "description": "Delete (soft delete into the recycle bin) a Pandora note by note_id.",
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string", "description": "Note id to delete."},
            },
            "required": ["note_id"],
        },
    },
}

HANDLERS = {
    "note_search": note_search,
    "note_read": note_read,
    "note_create": note_create,
    "note_append": note_append,
    "note_delete": note_delete,
}


def register(ctx) -> None:
    """Register the Pandora notes tools."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(name=name, toolset="pandora_notes", schema=schema, handler=HANDLERS[name])
