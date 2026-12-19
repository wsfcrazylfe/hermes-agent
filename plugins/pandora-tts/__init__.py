"""MiMo TTS provider for Hermes Agent (Pandora Hestia speech_synthesis proxy).

语音合成走 Pandora Hestia 的 ``speech_synthesis``（H-24）云端代理：小米 MiMo TTS
的 API Key 由 Hestia 单点托管，Hermes 侧不存 Key、不直连 xiaomi。

- provider name: ``mimo``（config: ``tts.provider: mimo``）
- 音色默认 ``冰糖``（config: ``tts.voice``）

Configuration via environment (all optional):

- ``PANDORA_HESTIA_ENDPOINT``  Hestia RPC endpoint, default ``http://127.0.0.1:19050/rpc``
- ``PANDORA_HESTIA_CALLER``    caller label sent to Hestia, default ``hermes``
"""

from __future__ import annotations

import base64
import json
import logging
import os
import urllib.request
from typing import Any, Optional

from agent.tts_provider import TTSProvider

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://127.0.0.1:19050/rpc"
DEFAULT_CALLER = "hermes"
DEFAULT_VOICE = "冰糖"
DEFAULT_FORMAT = "mp3"
DEFAULT_MODEL = "mimo-v2.5-tts"
HTTP_TIMEOUT_SEC = 90.0

VOICES = [
    {"id": "冰糖", "display": "冰糖（中文女）", "language": "zh-CN"},
    {"id": "茉莉", "display": "茉莉（中文女）", "language": "zh-CN"},
    {"id": "苏打", "display": "苏打（中文男）", "language": "zh-CN"},
    {"id": "白桦", "display": "白桦（中文男）", "language": "zh-CN"},
    {"id": "Mia", "display": "Mia（英文女）", "language": "en-US"},
    {"id": "Chloe", "display": "Chloe（英文女）", "language": "en-US"},
    {"id": "Milo", "display": "Milo（英文男）", "language": "en-US"},
    {"id": "Dean", "display": "Dean（英文男）", "language": "en-US"},
]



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


def _endpoint() -> str:
    return (os.environ.get("PANDORA_HESTIA_ENDPOINT") or DEFAULT_ENDPOINT).strip()


def _caller() -> str:
    return (os.environ.get("PANDORA_HESTIA_CALLER") or DEFAULT_CALLER).strip()


def _synthesize_via_hestia(text: str, voice: str, fmt: str) -> tuple[str, str]:
    """Call Hestia speech_synthesis (H-24) and return (audio_b64, format)."""
    payload = {
        "method": "speech_synthesis",
        "params": {
            "text": text,
            "voice": voice,
            "format": fmt,
            "caller": _caller(),
        },
    }
    request = urllib.request.Request(
        _endpoint(),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=_auth_headers(),
        method="POST",
    )
    with _opener().open(request, timeout=HTTP_TIMEOUT_SEC) as response:
        raw = response.read()
    body = json.loads(raw.decode("utf-8"))
    if body.get("code") != 0:
        detail = body.get("detail") or {}
        reason = detail.get("reason") or detail.get("code") or ""
        raise RuntimeError(
            f"hestia speech_synthesis failed: code={body.get('code')} "
            f"message={body.get('message')} reason={reason}"
        )
    data = body.get("data") or {}
    audio_b64 = data.get("audio_b64")
    if not isinstance(audio_b64, str) or not audio_b64:
        raise RuntimeError("hestia speech_synthesis: missing audio_b64 in reply")
    return audio_b64, str(data.get("format") or fmt)


class MiMoTtsProvider(TTSProvider):
    """小米 MiMo TTS，经 Pandora Hestia H-24 云端代理（Key 由 Hestia 托管）。"""

    @property
    def name(self) -> str:
        return "mimo"

    @property
    def display_name(self) -> str:
        return "MiMo TTS（Pandora Hestia）"

    def is_available(self) -> bool:
        return bool(_endpoint())

    def list_voices(self) -> list[dict[str, Any]]:
        return [dict(voice) for voice in VOICES]

    def default_voice(self) -> Optional[str]:
        return DEFAULT_VOICE

    def default_model(self) -> Optional[str]:
        return DEFAULT_MODEL

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": self.display_name,
            "badge": "Pandora",
            "tag": DEFAULT_MODEL,
            "env_vars": [],
        }

    def synthesize(
        self,
        text: str,
        output_path: str,
        *,
        voice: Optional[str] = None,
        model: Optional[str] = None,
        speed: Optional[float] = None,
        format: str = DEFAULT_FORMAT,
        **extra: Any,
    ) -> str:
        if not text or not text.strip():
            raise ValueError("mimo tts: text is empty")
        chosen_voice = (voice or "").strip() or DEFAULT_VOICE
        fmt = (format or DEFAULT_FORMAT).strip().lower()
        if fmt not in ("mp3", "wav"):
            fmt = DEFAULT_FORMAT
        audio_b64, _returned = _synthesize_via_hestia(text, chosen_voice, fmt)
        audio = base64.b64decode(audio_b64)
        if not audio:
            raise RuntimeError("mimo tts: empty audio payload")
        with open(output_path, "wb") as handle:
            handle.write(audio)
        return output_path


def register(ctx) -> None:
    """Register the MiMo TTS provider (tts.provider: mimo)."""
    ctx.register_tts_provider(MiMoTtsProvider())
