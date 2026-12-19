"""Domestic image generation providers for Hermes Agent (Pandora 登记待配 key).

五家国内生图供应商全部登记，配好各自 key 即可在 image_gen 选择器启用：

- ``dashscope``  阿里百炼通义万相 wan2.2（DASHSCOPE_API_KEY，异步任务制）
- ``zhipu``      智谱 CogView-4（ZHIPU_API_KEY，异步任务制）
- ``volcengine`` 火山引擎方舟豆包 Seedream 4.0（VOLCENGINE_ARK_KEY，异步任务制）
- ``minimax``    MiniMax 图像生成 image-01（MINIMAX_API_KEY，同步出图）
- ``hunyuan``    腾讯混元生图 2.0（HUNYUAN_SECRET_ID + HUNYUAN_SECRET_KEY 双密钥，腾讯云 API 3.0 签名 v3）

Configuration via environment (all optional — 无 key 时 provider 在选择器保持未配置态):

- ``DASHSCOPE_API_KEY``   百炼 API Key（sk- 开头）
- ``ZHIPU_API_KEY``       智谱 API Key
- ``VOLCENGINE_ARK_KEY``  火山方舟 API Key
- ``MINIMAX_API_KEY``     MiniMax API Key
- ``HUNYUAN_SECRET_ID`` / ``HUNYUAN_SECRET_KEY``  腾讯云 SecretId / SecretKey（混元生图控制台开通）
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
import urllib.request
from typing import Any

from agent.image_gen_provider import ImageGenProvider

logger = logging.getLogger(__name__)

_SIZES = {"landscape": "1536*1024", "square": "1024*1024", "portrait": "1024*1536"}
_TIMEOUT = 120.0
_POLL_INTERVAL_SEC = 2.0
_POLL_MAX = 60


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _post(url: str, headers: dict, body: dict) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST")
    with _opener().open(request, timeout=_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def _get(url: str, headers: dict) -> dict:
    request = urllib.request.Request(url, headers=headers, method="GET")
    with _opener().open(request, timeout=_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def _download_b64(url: str) -> str:
    with _opener().open(url, timeout=_TIMEOUT) as response:
        return base64.b64encode(response.read()).decode("utf-8")


def _tencent_signed_post(action: str, version: str, region: str, body: dict,
                        secret_id: str, secret_key: str) -> dict:
    """腾讯云 API 3.0 POST（签名 v3 / TC3-HMAC-SHA256）：公共参数进 query，
    JSON 进 body；Authorization 头由 SecretId/SecretKey 现场派生。"""
    import datetime
    import hashlib
    import hmac
    import urllib.parse

    service = "aiart"
    timestamp = str(int(time.time()))
    date = datetime.datetime.fromtimestamp(int(timestamp),
                                         datetime.timezone.utc).strftime("%Y-%m-%d")
    # 公共参数（query 串参与签名）
    params = {
        "Action": action, "Version": version, "Region": region,
        "Timestamp": timestamp, "Nonce": "1",
    }
    canonical_uri = "/"
    canonical_params = "&".join(
        f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(str(params[k]), safe='')}"
        for k in sorted(params))
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    canonical_headers = f"content-type:application/json; charset=utf-8\nhost:aiart.tencentcloudapi.com\n"
    signed_headers = "content-type;host"
    canonical_request = (
        "POST\n" + canonical_uri + "\n" + canonical_params + "\n"
        + canonical_headers + "\n" + signed_headers + "\n"
        + hashlib.sha256(payload).hexdigest())
    credential_scope = f"{date}/{service}/tc3_request"
    string_to_sign = (
        "TC3-HMAC-SHA256\n" + timestamp + "\n" + credential_scope + "\n"
        + hashlib.sha256(canonical_request.encode("utf-8")).hexdigest())
    secret_date = hmac.new(
        (secret_key.encode("utf-8")), date.encode("utf-8"),
        hashlib.sha256).digest()
    secret_service = hmac.new(secret_date, service.encode("utf-8"),
                              hashlib.sha256).digest()
    secret_signing = hmac.new(secret_service, b"tc3_request",
                              hashlib.sha256).digest()
    signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"),
                        hashlib.sha256).hexdigest()
    headers = {
        "Authorization": (
            f"TC3-HMAC-SHA256 Credential={secret_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"),
        "Content-Type": "application/json; charset=utf-8",
        "Host": "aiart.tencentcloudapi.com",
        "X-TC-Action": action, "X-TC-Version": version,
        "X-TC-Region": region,
    }
    url = ("https://aiart.tencentcloudapi.com/?" + urllib.parse.urlencode(params))
    request = urllib.request.Request(
        url, data=payload, headers=headers, method="POST")
    with _opener().open(request, timeout=_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def _fail(provider: str, prompt: str, error: str) -> dict[str, Any]:
    return {"success": False, "image": None, "error": f"{provider} image generation failed: {error}",
            "provider": provider, "prompt": prompt}


class _DomesticProvider(ImageGenProvider):
    """共享骨架：name/display_name 与统一失败回包。"""

    provider_id: str
    label: str

    @property
    def name(self) -> str:
        return self.provider_id

    @property
    def display_name(self) -> str:
        return self.label


class DashScopeWanProvider(_DomesticProvider):
    """阿里百炼通义万相（wan2.2-t2i，异步任务制）。"""

    provider_id = "dashscope"
    label = "DashScope 万相"

    def is_available(self) -> bool:
        return bool((os.environ.get("DASHSCOPE_API_KEY") or "").strip())

    def list_models(self) -> list[dict[str, Any]]:
        return [
            {"id": "wan2.2-t2i-plus", "display": "Wan2.2 T2I Plus（高质量）"},
            {"id": "wan2.2-t2i-flash", "display": "Wan2.2 T2I Flash（快）"},
        ]

    def default_model(self) -> str:
        return "wan2.2-t2i-flash"

    def generate(self, prompt: str, aspect_ratio: str = "square", **kwargs: Any) -> dict[str, Any]:
        key = (os.environ.get("DASHSCOPE_API_KEY") or "").strip()
        if not key:
            return _fail(self.provider_id, prompt, "DASHSCOPE_API_KEY is not set")
        model = kwargs.get("model") or self.default_model()
        size = _SIZES.get(aspect_ratio, _SIZES["square"]).replace("*", "x")
        try:
            body = _post(
                "https://dashscope.aliyuncs.com/api/v1/services/aigc/text2image/image-synthesis",
                {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "X-DashScope-Async": "enable"},
                {"model": model, "input": {"prompt": prompt},
                 "parameters": {"size": size, "n": 1}},
            )
            task_id = (body.get("output") or {}).get("task_id")
            if not task_id:
                return _fail(self.provider_id, prompt, f"no task_id: {str(body)[:160]}")
            for _ in range(_POLL_MAX):
                import time as _t

                _t.sleep(_POLL_INTERVAL_SEC)
                task = _get(
                    f"https://dashscope.aliyuncs.com/api/v1/tasks/{task_id}",
                    {"Authorization": f"Bearer {key}"},
                )
                status = (task.get("output") or {}).get("task_status")
                if status == "SUCCEEDED":
                    results = (task.get("output") or {}).get("results") or []
                    if not results or not results[0].get("url"):
                        return _fail(self.provider_id, prompt, "succeeded without image url")
                    return {"success": True, "image": _download_b64(results[0]["url"]),
                            "provider": self.provider_id, "prompt": prompt,
                            "aspect_ratio": aspect_ratio}
                if status == "FAILED":
                    return _fail(self.provider_id, prompt,
                                f"task failed: {str(task.get('output'))[:160]}")
            return _fail(self.provider_id, prompt, "task polling timed out")
        except Exception as exc:
            logger.warning("dashscope image gen failed: %s", exc)
            return _fail(self.provider_id, prompt, str(exc))


class ZhipuCogViewProvider(_DomesticProvider):
    """智谱 CogView-4（异步任务制）。"""

    provider_id = "zhipu"
    label = "Zhipu CogView"

    def is_available(self) -> bool:
        return bool((os.environ.get("ZHIPU_API_KEY") or "").strip())

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": "cogview-4", "display": "CogView-4"}]

    def default_model(self) -> str:
        return "cogview-4"

    def generate(self, prompt: str, aspect_ratio: str = "square", **kwargs: Any) -> dict[str, Any]:
        key = (os.environ.get("ZHIPU_API_KEY") or "").strip()
        if not key:
            return _fail(self.provider_id, prompt, "ZHIPU_API_KEY is not set")
        model = kwargs.get("model") or self.default_model()
        size = _SIZES.get(aspect_ratio, _SIZES["square"]).replace("*", "x")
        try:
            body = _post(
                "https://open.bigmodel.cn/api/paas/v4/image/generate",
                {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                {"model": model, "prompt": prompt, "size": size},
            )
            task_id = ((body.get("data") or {}).get("task_id"))
            if not task_id:
                return _fail(self.provider_id, prompt, f"no task_id: {str(body)[:160]}")
            for _ in range(_POLL_MAX):
                import time as _t

                _t.sleep(_POLL_INTERVAL_SEC)
                task = _get(
                    f"https://open.bigmodel.cn/api/paas/v4/image/query/{task_id}",
                    {"Authorization": f"Bearer {key}"},
                )
                task_status = task.get("task_status")
                if task_status == "SUCCESS":
                    image_url = (task.get("data") or {}).get("image_url")
                    if not image_url:
                        return _fail(self.provider_id, prompt, "succeeded without image url")
                    return {"success": True, "image": _download_b64(image_url),
                            "provider": self.provider_id, "prompt": prompt,
                            "aspect_ratio": aspect_ratio}
                if task_status == "FAIL":
                    return _fail(self.provider_id, prompt,
                                f"task failed: {str(task)[:160]}")
            return _fail(self.provider_id, prompt, "task polling timed out")
        except Exception as exc:
            logger.warning("zhipu image gen failed: %s", exc)
            return _fail(self.provider_id, prompt, str(exc))


class VolcengineSeedreamProvider(_DomesticProvider):
    """火山引擎方舟豆包 Seedream 4.0（异步任务制）。"""

    provider_id = "volcengine"
    label = "豆包 Seedream"

    def is_available(self) -> bool:
        return bool((os.environ.get("VOLCENGINE_ARK_KEY") or "").strip())

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": "doubao-seedream-4-0-250828", "display": "Seedream 4.0"}]

    def default_model(self) -> str:
        return "doubao-seedream-4-0-250828"

    def generate(self, prompt: str, aspect_ratio: str = "square", **kwargs: Any) -> dict[str, Any]:
        key = (os.environ.get("VOLCENGINE_ARK_KEY") or "").strip()
        if not key:
            return _fail(self.provider_id, prompt, "VOLCENGINE_ARK_KEY is not set")
        model = kwargs.get("model") or self.default_model()
        size = _SIZES.get(aspect_ratio, _SIZES["square"]).replace("*", "x")
        try:
            body = _post(
                "https://ark.cn-beijing.volces.com/api/v3/images/generations",
                {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                {"model": model, "prompt": prompt, "size": size,
                 "response_format": "url"},
            )
            data = body.get("data") or []
            if data and data[0].get("url"):
                return {"success": True, "image": _download_b64(data[0]["url"]),
                        "provider": self.provider_id, "prompt": prompt,
                        "aspect_ratio": aspect_ratio}
            gen_id = body.get("id")
            if not gen_id:
                return _fail(self.provider_id, prompt, f"no image result: {str(body)[:160]}")
            for _ in range(_POLL_MAX):
                import time as _t

                _t.sleep(_POLL_INTERVAL_SEC)
                task = _get(
                    f"https://ark.cn-beijing.volces.com/api/v3/images/generations/{gen_id}",
                    {"Authorization": f"Bearer {key}"},
                )
                data = task.get("data") or []
                if data and data[0].get("url"):
                    return {"success": True, "image": _download_b64(data[0]["url"]),
                            "provider": self.provider_id, "prompt": prompt,
                            "aspect_ratio": aspect_ratio}
                if task.get("error") or task.get("code"):
                    return _fail(self.provider_id, prompt, f"task failed: {str(task)[:160]}")
            return _fail(self.provider_id, prompt, "task polling timed out")
        except Exception as exc:
            logger.warning("volcengine image gen failed: %s", exc)
            return _fail(self.provider_id, prompt, str(exc))


class MiniMaxImageProvider(_DomesticProvider):
    """MiniMax 图像生成（image-01，同步出图）。"""

    provider_id = "minimax"
    label = "MiniMax image-01"

    def is_available(self) -> bool:
        return bool((os.environ.get("MINIMAX_API_KEY") or "").strip())

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": "image-01", "display": "MiniMax image-01"}]

    def default_model(self) -> str:
        return "image-01"

    def generate(self, prompt: str, aspect_ratio: str = "square", **kwargs: Any) -> dict[str, Any]:
        key = (os.environ.get("MINIMAX_API_KEY") or "").strip()
        if not key:
            return _fail(self.provider_id, prompt, "MINIMAX_API_KEY is not set")
        model = kwargs.get("model") or self.default_model()
        size_map = {"landscape": "1280x720", "square": "1024x1024", "portrait": "720x1280"}
        try:
            body = _post(
                "https://api.minimaxi.com/v1/image_generation",
                {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                {"model": model, "prompt": prompt,
                 "aspect_ratio": {"landscape": "16:9", "square": "1:1", "portrait": "9:16"}.get(aspect_ratio, "1:1")},
            )
            image = body.get("image") or (body.get("data") or [{}])[0].get("image")
            if not image:
                return _fail(self.provider_id, prompt, f"no image result: {str(body)[:160]}")
            if str(image).startswith("http"):
                return {"success": True, "image": _download_b64(str(image)),
                        "provider": self.provider_id, "prompt": prompt,
                        "aspect_ratio": aspect_ratio}
            return {"success": True, "image": str(image),
                    "provider": self.provider_id, "prompt": prompt,
                    "aspect_ratio": aspect_ratio}
        except Exception as exc:
            logger.warning("minimax image gen failed: %s", exc)
            return _fail(self.provider_id, prompt, str(exc))


class HunyuanImageProvider(_DomesticProvider):
    """腾讯混元生图 2.0（aiart.tencentcloudapi.com，腾讯云 API 3.0 签名 v3）。

    凭据为 SecretId/SecretKey 双密钥（HUNYUAN_SECRET_ID / HUNYUAN_SECRET_KEY），
    走 TC3-HMAC-SHA256 签名；接口 TextToImageRapid（同步文生图）。
    """

    provider_id = "hunyuan"
    label = "腾讯混元 Image"

    def is_available(self) -> bool:
        return bool((os.environ.get("HUNYUAN_SECRET_ID") or "").strip()
                    and (os.environ.get("HUNYUAN_SECRET_KEY") or "").strip())

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": "TextToImageRapid", "display": "混元生图 2.0（同步）"}]

    def default_model(self) -> str:
        return "TextToImageRapid"

    def generate(self, prompt: str, aspect_ratio: str = "square", **kwargs: Any) -> dict[str, Any]:
        secret_id = (os.environ.get("HUNYUAN_SECRET_ID") or "").strip()
        secret_key = (os.environ.get("HUNYUAN_SECRET_KEY") or "").strip()
        if not secret_id or not secret_key:
            return _fail(self.provider_id, prompt,
                        "HUNYUAN_SECRET_ID / HUNYUAN_SECRET_KEY are not set")
        resolution_map = {"landscape": "1280:720", "square": "1024:1024",
                         "portrait": "720:1280"}
        try:
            result = _tencent_signed_post(
                "TextToImageRapid", "2022-12-29", "ap-guangzhou",
                {"Prompt": prompt,
                 "Resolution": resolution_map.get(aspect_ratio, "1024:1024")},
                secret_id, secret_key)
            picture_url = (((result.get("Response") or {}).get("PictureUrl"))
                          or (result.get("Response") or {}).get("PictureUrls"))
            if not picture_url:
                return _fail(self.provider_id, prompt,
                            f"no picture url: {str(result)[:200]}")
            if isinstance(picture_url, list):
                picture_url = picture_url[0]
            return {"success": True, "image": _download_b64(str(picture_url)),
                    "provider": self.provider_id, "prompt": prompt,
                    "aspect_ratio": aspect_ratio}
        except Exception as exc:
            logger.warning("hunyuan image gen failed: %s", exc)
            return _fail(self.provider_id, prompt, str(exc))


_PROVIDERS = [
    DashScopeWanProvider(), ZhipuCogViewProvider(), VolcengineSeedreamProvider(),
    MiniMaxImageProvider(), HunyuanImageProvider(),
]


def register(ctx) -> None:
    """Register the three domestic image generation providers."""
    for provider in _PROVIDERS:
        ctx.register_image_gen_provider(provider)
