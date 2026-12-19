"""Pandora Hestia web search/extract provider for Hermes Agent (DeepSeek backend).

联网搜索与抓取走 Pandora Hestia 的 ``web_search``（H-20）与 ``web_fetch``（H-21）
云端代理：后端是 DeepSeek Search/Fetch，API Key 由 Hestia 单点托管（H-16 租约），
经 Iris 出网——Hermes 侧不存 Key、不直连 deepseek.com。

- provider name: ``pandora``（config: ``web.search_backend: pandora`` /
  ``web.extract_backend: pandora``）

Configuration via environment (all optional):

- ``PANDORA_HESTIA_ENDPOINT``  Hestia RPC endpoint, default ``http://127.0.0.1:19050/rpc``
- ``PANDORA_HESTIA_CALLER``    caller label sent to Hestia, default ``hermes``
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
from typing import Any

from agent.web_search_provider import WebSearchProvider

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://127.0.0.1:19050/rpc"
DEFAULT_CALLER = "hermes"
HTTP_TIMEOUT_SEC = 60.0



def _service_token() -> str:
    """Hestia 全量鉴权后的入向服务令牌（Bearer）。"""
    return (os.environ.get("PANDORA_HESTIA_SERVICE_TOKEN") or "").strip()


def _auth_headers() -> dict:
    headers = {"Content-Type": "application/json", "X-Pandora-Door": os.environ.get("PANDORA_RPC_DOOR", "")}
    token = _service_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers

def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


class PandoraWebProvider(WebSearchProvider):
    """Hestia H-20/H-21 云端搜索与抓取 provider（底层 DeepSeek Search/Fetch）。"""

    name = "pandora"

    @property
    def display_name(self) -> str:
        return "Pandora Web（DeepSeek 搜索/抓取）"

    def supports_extract(self) -> bool:
        """本 provider 实现了 extract()（走 Hestia H-21 web_fetch），必须显式声明，
        否则基类默认 False，web_extract 会把 pandora 误判为「只搜索」后端直接拒掉。"""
        return True

    def is_available(self) -> bool:
        return True

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        payload = {
            "method": "web_search",
            "params": {
                "query": query,
                "count": max(1, min(int(limit or 5), 50)),
                "need_content": False,
                "caller": _caller(),
            },
        }
        body = _rpc(payload)
        if body.get("code") != 0:
            detail = body.get("detail") or body.get("message") or "unknown error"
            return {"success": False, "error": f"hestia web_search failed: {detail}"}
        data = body.get("data") or {}
        results = data.get("results") or []
        web = []
        for position, item in enumerate(results[: max(1, int(limit or 5))], start=1):
            if not isinstance(item, dict):
                continue
            web.append({
                "title": str(item.get("title") or "").strip(),
                "url": str(item.get("url") or "").strip(),
                "description": str(item.get("summary") or item.get("content") or item.get("description") or "").strip(),
                "position": position,
            })
        logger.info("pandora web search '%s': %d results", query, len(web))
        return {"success": True, "data": {"web": web}}

    def extract(self, urls: list[str], **kwargs: Any) -> Any:
        out = []
        for url in urls:
            payload = {
                "method": "web_fetch",
                "params": {"url": url, "caller": _caller()},
            }
            body = _rpc(payload)
            if body.get("code") != 0:
                detail = body.get("detail") or body.get("message") or "unknown error"
                out.append({"url": url, "error": f"hestia web_fetch failed: {detail}"})
                continue
            data = body.get("data") or {}
            content = data.get("content")
            if not isinstance(content, str) or not content.strip():
                out.append({"url": url, "error": "empty content"})
                continue
            out.append({
                "url": url,
                "title": str(data.get("title") or "").strip(),
                "content": content,
                "raw_content": content,
            })
        return {"success": True, "data": out}


def _endpoint() -> str:
    return (os.environ.get("PANDORA_HESTIA_ENDPOINT") or DEFAULT_ENDPOINT).strip()


def _caller() -> str:
    return (os.environ.get("PANDORA_HESTIA_CALLER") or DEFAULT_CALLER).strip()


def _rpc(payload: dict) -> dict:
    request = urllib.request.Request(
        _endpoint(),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=_auth_headers(),
        method="POST",
    )
    with _opener().open(request, timeout=HTTP_TIMEOUT_SEC) as response:
        return json.loads(response.read().decode("utf-8"))


_PROVIDER = PandoraWebProvider()


def register(ctx) -> None:
    """Register the Pandora Hestia web search/extract provider."""
    ctx.register_web_search_provider(_PROVIDER)
