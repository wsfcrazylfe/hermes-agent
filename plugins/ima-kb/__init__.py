"""ima knowledge base tools for Hermes Agent (official ima OpenAPI).

Calls ima's open API (``POST {IMA_BASE_URL}/openapi/wiki/v1/<action>``) directly
with the ``ima-openapi-clientid`` / ``ima-openapi-apikey`` headers:

- ``ima_kb_search`` -> ``search_knowledge``
- ``ima_kb_read``   -> ``get_media_info`` + fetch the returned text URL
- ``ima_kb_list``   -> ``get_knowledge_list`` (root or a folder)

Configuration (Hermes environment, ``$HERMES_HOME/.env``):
``IMA_BASE_URL`` (default ``https://ima.qq.com``), ``IMA_CLIENT_ID``,
``IMA_API_KEY``, ``IMA_KNOWLEDGE_BASE_ID`` (default knowledge base).
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://ima.qq.com"
DEFAULT_SEARCH_LIMIT = 8
DEFAULT_LIST_LIMIT = 20
DEFAULT_READ_CHARS = 6000
MAX_READ_CHARS = 20000
HTTP_TIMEOUT_SEC = 25.0
BINARY_MEDIA_TYPES = {"1", "3", "4", "5", "9", "15"}
FOLDER_MEDIA_TYPE = "99"


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _knowledge_base_id(override: Any = None) -> str:
    return str(override or "").strip() or _env("IMA_KNOWLEDGE_BASE_ID")


def _post(action: str, body: dict) -> dict:
    client_id = _env("IMA_CLIENT_ID")
    api_key = _env("IMA_API_KEY")
    if not client_id or not api_key:
        return {"error": "ima OpenAPI credentials missing (IMA_CLIENT_ID / IMA_API_KEY in $HERMES_HOME/.env)"}
    base = (_env("IMA_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "https://" + base
    request = urllib.request.Request(
        f"{base}/openapi/wiki/v1/{action}",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "ima-openapi-clientid": client_id,
            "ima-openapi-apikey": api_key,
        },
        method="POST",
    )
    try:
        with _opener().open(request, timeout=HTTP_TIMEOUT_SEC) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return {"error": f"ima {action} HTTP {exc.code}", "detail": exc.read().decode("utf-8", "replace")[:300]}
    except Exception as exc:
        return {"error": f"ima {action} request failed", "detail": str(exc)[:300]}
    code = payload.get("retcode", payload.get("code", 0))
    if str(code) != "0":
        return {"error": f"ima {action} failed (code {code})", "detail": str(payload.get("msg") or payload.get("errmsg") or "")[:300]}
    data = payload.get("data")
    return data if isinstance(data, dict) else {"data": data}


def _clamp(value: Any, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def ima_kb_search(args: dict, **kwargs) -> str:
    query = str(args.get("query") or "").strip()
    if not query:
        return json.dumps({"error": "query is required"}, ensure_ascii=False)
    kb = _knowledge_base_id(args.get("knowledge_base_id"))
    if not kb:
        return json.dumps({"error": "IMA_KNOWLEDGE_BASE_ID is not configured"}, ensure_ascii=False)
    limit = _clamp(args.get("limit"), 1, 50, DEFAULT_SEARCH_LIMIT)
    data = _post("search_knowledge", {"query": query, "cursor": "", "knowledge_base_id": kb})
    if "error" in data and "info_list" not in data:
        return json.dumps(data, ensure_ascii=False)
    raw = data.get("info_list") or []
    results = []
    for item in raw[:limit]:
        media_type = str(item.get("media_type") or "")
        results.append({
            "media_id": item.get("media_id") or "",
            "title": item.get("title") or "",
            "media_type": media_type,
            "kind": "folder" if media_type == FOLDER_MEDIA_TYPE else "doc",
            "snippet": item.get("highlight_content") or "",
            "parent_folder_id": item.get("parent_folder_id") or "",
        })
    return json.dumps({"query": query, "returned": len(raw), "count": len(results), "results": results},
                      ensure_ascii=False)


def ima_kb_read(args: dict, **kwargs) -> str:
    media_id = str(args.get("media_id") or "").strip()
    if not media_id:
        return json.dumps({"error": "media_id is required"}, ensure_ascii=False)
    max_chars = _clamp(args.get("max_chars"), 500, MAX_READ_CHARS, DEFAULT_READ_CHARS)
    info = _post("get_media_info", {"media_id": media_id})
    if "url_info" not in info:
        return json.dumps(info, ensure_ascii=False)
    media_type = str(info.get("media_type") or "")
    url = str((info.get("url_info") or {}).get("url") or "")
    if media_type == FOLDER_MEDIA_TYPE:
        return json.dumps({"error": "media_id is a folder; use ima_kb_list with folder_id", "media_type": media_type},
                          ensure_ascii=False)
    if media_type in BINARY_MEDIA_TYPES:
        return json.dumps({
            "media_id": media_id,
            "media_type": media_type,
            "text_available": False,
            "note": "binary original (pdf/doc/xlsx/pptx...), no markdown text via OpenAPI; open it in the ima client",
        }, ensure_ascii=False)
    if not url:
        return json.dumps({"error": "ima returned no content url", "media_type": media_type}, ensure_ascii=False)
    try:
        with _opener().open(url, timeout=HTTP_TIMEOUT_SEC) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        return json.dumps({"error": "download failed", "detail": str(exc)[:300]}, ensure_ascii=False)
    return json.dumps({
        "media_id": media_id,
        "media_type": media_type,
        "total_chars": len(text),
        "truncated": len(text) > max_chars,
        "content": text[:max_chars],
    }, ensure_ascii=False)


def ima_kb_list(args: dict, **kwargs) -> str:
    kb = _knowledge_base_id(args.get("knowledge_base_id"))
    if not kb:
        return json.dumps({"error": "IMA_KNOWLEDGE_BASE_ID is not configured"}, ensure_ascii=False)
    body = {
        "cursor": str(args.get("cursor") or ""),
        "limit": _clamp(args.get("limit"), 1, 50, DEFAULT_LIST_LIMIT),
        "knowledge_base_id": kb,
    }
    folder_id = str(args.get("folder_id") or "").strip()
    if folder_id:
        body["folder_id"] = folder_id
    data = _post("get_knowledge_list", body)
    if "knowledge_list" not in data:
        return json.dumps(data, ensure_ascii=False)
    items = []
    for item in data.get("knowledge_list") or []:
        media_type = str(item.get("media_type") or "")
        items.append({
            "media_id": item.get("media_id") or item.get("folder_id") or "",
            "title": item.get("title") or item.get("name") or "",
            "media_type": media_type,
            "kind": "folder" if media_type == FOLDER_MEDIA_TYPE else "doc",
            "parent_folder_id": item.get("parent_folder_id") or "",
            "tags": item.get("tags") or [],
        })
    return json.dumps({
        "folder_id": folder_id,
        "count": len(items),
        "items": items,
        "next_cursor": data.get("next_cursor") or "",
        "is_end": bool(data.get("is_end", True)),
    }, ensure_ascii=False)


SCHEMAS = {
    "ima_kb_search": {
        "name": "ima_kb_search",
        "description": (
            "Search the user's ima knowledge base (ima.copilot OpenAPI search_knowledge). "
            "Use it when the user asks about material stored in their ima knowledge base, "
            "or before answering questions that may be covered by their notes and documents."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query."},
                "limit": {"type": "integer", "description": "Max results to return, 1-50 (default 8)."},
            },
            "required": ["query"],
        },
    },
    "ima_kb_read": {
        "name": "ima_kb_read",
        "description": (
            "Read a document from the user's ima knowledge base by media_id (from ima_kb_search or "
            "ima_kb_list). Returns markdown text truncated to max_chars; binary files (pdf/doc/xlsx/pptx) "
            "have no text via this API."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "media_id": {"type": "string", "description": "Document media_id from ima_kb_search / ima_kb_list."},
                "max_chars": {"type": "integer", "description": "Max characters to return, 500-20000 (default 6000)."},
            },
            "required": ["media_id"],
        },
    },
    "ima_kb_list": {
        "name": "ima_kb_list",
        "description": (
            "List the user's ima knowledge base (root, or the contents of a folder_id). "
            "Use it to browse folders and discover document media_ids."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "folder_id": {"type": "string", "description": "Folder id to list; omit for the knowledge base root."},
                "cursor": {"type": "string", "description": "Pagination cursor from a previous ima_kb_list call."},
                "limit": {"type": "integer", "description": "Page size, 1-50 (default 20)."},
            },
        },
    },
}

HANDLERS = {
    "ima_kb_search": ima_kb_search,
    "ima_kb_read": ima_kb_read,
    "ima_kb_list": ima_kb_list,
}


def register(ctx) -> None:
    """Register the ima knowledge base tools."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(name=name, toolset="ima_kb", schema=schema, handler=HANDLERS[name])
