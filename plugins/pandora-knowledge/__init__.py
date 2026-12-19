"""Pandora Clio 知识系统薄插件。常驻智能体前端以 caller=Hermes 只读接入。"""
import json
import os
import urllib.request

DEFAULT_ENDPOINT = "http://127.0.0.1:19010/rpc"


def _endpoint() -> str:
    return os.environ.get("PANDORA_CLIO_ENDPOINT", DEFAULT_ENDPOINT)


def _owner() -> str:
    return os.environ.get("PANDORA_OWNER", "hermes")


def _service_token() -> str:
    """clio-server 全量鉴权后的入向服务令牌（Bearer），缺令牌服务端 401 fail-closed。"""
    return (os.environ.get("PANDORA_CLIO_SERVICE_TOKEN") or "").strip()


def _call(action: str, payload: dict) -> str:
    body = {"identity": {"owner_id": _owner()}, "caller": "Hermes"}
    body.update({k: v for k, v in payload.items() if v is not None})
    data = json.dumps({"action": action, "input": body}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    token = _service_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        _endpoint(), data=data, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": str(exc)[:300]}, ensure_ascii=False)


def knowledge_search(args: dict, **kwargs) -> str:
    q = args.get("query") or args.get("q") or ""
    return _call("query", {"raw": q, "q": q, "top_k": args.get("top_k", 5),
                           "scope": args.get("scope", "wiki"),
                           "collection_filter": args.get("collection_filter")})


def knowledge_page(args: dict, **kwargs) -> str:
    return _call("get_page", {k: v for k, v in args.items() if v is not None})


def browse_knowledge(args: dict, **kwargs) -> str:
    return _call("browse_knowledge", {k: v for k, v in args.items() if v is not None})


def kb_search(args: dict, **kwargs) -> str:
    return _call("kb_search", {"query": args.get("query", ""),
                               "page_size": args.get("page_size", 10)})


def kb_doc_list(args: dict, **kwargs) -> str:
    return _call("kb_doc_list", {"cursor": args.get("cursor"), "limit": args.get("limit", 20)})


def kb_doc_get(args: dict, **kwargs) -> str:
    return _call("kb_doc_get", {"doc_id": args.get("doc_id", "")})


def source_register(args: dict, **kwargs) -> str:
    return _call("register_source", {k: v for k, v in args.items() if v is not None})


SCHEMAS = {
    "knowledge_search": {
        "name": "knowledge_search",
        "description": "Search Pandora knowledge entries via Clio (C-04 query).",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Search query."},
            "top_k": {"type": "integer", "description": "Max entries, default 5."},
            "scope": {"type": "string", "description": "Scope, e.g. wiki."},
        }, "required": ["query"]},
    },
    "knowledge_page": {
        "name": "knowledge_page",
        "description": "Read a compiled knowledge page (Clio get_page).",
        "parameters": {"type": "object", "properties": {
            "page_id": {"type": "string", "description": "Page id."},
            "doc_id": {"type": "string", "description": "Document id."},
        }},
    },
    "browse_knowledge": {
        "name": "browse_knowledge",
        "description": "Browse knowledge collections and attachments (Clio browse_knowledge).",
        "parameters": {"type": "object", "properties": {
            "cursor": {"type": "string", "description": "Paging cursor."},
            "doc_id": {"type": "string", "description": "Optional doc id."},
        }},
    },
    "kb_search": {
        "name": "kb_search",
        "description": "Search the ima knowledge base via Clio (kb_search).",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Search query."},
            "page_size": {"type": "integer", "description": "Max results, default 10."},
        }, "required": ["query"]},
    },
    "kb_doc_list": {
        "name": "kb_doc_list",
        "description": "List knowledge base documents via Clio (kb_doc_list).",
        "parameters": {"type": "object", "properties": {
            "cursor": {"type": "string", "description": "Paging cursor."},
            "limit": {"type": "integer", "description": "Max entries, default 20."},
        }},
    },
    "source_register": {
        "name": "source_register",
        "description": "Register a material source into a Clio collection (register_source, C-09).",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "Source title."},
            "uri": {"type": "string", "description": "Source URI."},
            "fetch_mode": {"type": "string", "description": "Fetch mode."},
            "collection_id": {"type": "string", "description": "Target collection id."},
            "source_type": {"type": "string", "description": "Source type."},
            "content": {"type": "string", "description": "Source body text (clio-server requires it)."},
        }, "required": ["title", "uri", "content"]},
    },
    "kb_doc_get": {
        "name": "kb_doc_get",
        "description": "Read a knowledge base document via Clio (kb_doc_get).",
        "parameters": {"type": "object", "properties": {
            "doc_id": {"type": "string", "description": "Document id."},
        }, "required": ["doc_id"]},
    },
}

HANDLERS = {
    "knowledge_search": knowledge_search,
    "knowledge_page": knowledge_page,
    "browse_knowledge": browse_knowledge,
    "kb_search": kb_search,
    "kb_doc_list": kb_doc_list,
    "kb_doc_get": kb_doc_get,
    "source_register": source_register,
}


def register(ctx) -> None:
    """Register the Pandora knowledge tools."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name, toolset="pandora_knowledge", schema=schema, handler=HANDLERS[name]
        )
