"""Xiaomi MiMo ASR transcription provider for Hermes Agent (Pandora Hestia speech_recognition proxy).

语音识别走 Pandora Hestia 的 ``speech_recognition``（H-25）云端代理：小米 MiMo
mimo-v2.5-asr 的 API Key 由 Hestia 单点托管，Hermes 侧不存 Key、不直连
xiaomimimo.com。

- provider name: ``xiaomi``（config: ``stt.provider: xiaomi``）
- 语言默认 ``zh``（stt.language 优先）

Configuration via environment (all optional):

- ``PANDORA_HESTIA_ENDPOINT``  Hestia RPC endpoint, default ``http://127.0.0.1:19050/rpc``
- ``PANDORA_HESTIA_CALLER``    caller label sent to Hestia, default ``hermes``
"""

from __future__ import annotations

import base64
import json
import logging
import os
import subprocess
import tempfile
import urllib.request
from typing import Any

from agent.transcription_provider import TranscriptionProvider

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://127.0.0.1:19050/rpc"
DEFAULT_CALLER = "hermes"
DEFAULT_LANGUAGE = "zh"
HTTP_TIMEOUT_SEC = 120.0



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


class HestiaAsrProvider(TranscriptionProvider):
    """Hestia H-25 云端识别 provider（底层小米 MiMo mimo-v2.5-asr）。"""

    name = "xiaomi"

    @property
    def display_name(self) -> str:
        return "Pandora STT（小米 MiMo ASR）"

    def is_available(self) -> bool:
        return True

    def default_model(self) -> str:
        return "mimo-v2.5-asr"

    def transcribe(
        self, file_path: str, *, model: str | None = None, language: str | None = None, **extra: Any,
    ) -> dict[str, Any]:
        wav_path = file_path
        tmp_wav = None
        try:
            wav_path = _ensure_wav(file_path)
        except Exception as exc:
            return {"success": False, "transcript": "", "provider": self.name,
                    "error": f"audio conversion failed: {exc}"}
        try:
            with open(wav_path, "rb") as fh:
                audio_b64 = base64.b64encode(fh.read()).decode("utf-8")
            payload = {
                "method": "speech_recognition",
                "params": {
                    "audio_b64": audio_b64,
                    "format": os.path.splitext(wav_path)[1].lstrip(".").lower() or "wav",
                    "language": language or DEFAULT_LANGUAGE,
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
                body = json.loads(response.read().decode("utf-8"))
            if body.get("code") != 0:
                detail = body.get("detail") or body.get("message") or "unknown error"
                return {"success": False, "transcript": "", "provider": self.name,
                        "error": str(detail)}
            data = body.get("data") or {}
            transcript = str(data.get("transcript") or "").strip()
            if not transcript:
                return {"success": False, "transcript": "", "provider": self.name,
                        "error": f"empty transcript: {str(body)[:200]}"}
            return {"success": True, "transcript": transcript, "provider": self.name}
        except Exception as exc:
            logger.warning("hestia asr failed: %s", exc)
            return {"success": False, "transcript": "", "provider": self.name,
                    "error": f"hestia speech_recognition call failed: {exc}"}
        finally:
            if tmp_wav and os.path.exists(tmp_wav):
                try:
                    os.remove(tmp_wav)
                except OSError:
                    pass


def _ensure_wav(file_path: str) -> str:
    """Hermes 语音消息常带 webm/opus/m4a 等容器；Hestia H-25 只声明收 wav/mp3，
    其它容器先用 ffmpeg 转 16k 单声道 wav 再送。"""
    suffix = os.path.splitext(file_path)[1].lower()
    if suffix in (".wav", ".mp3"):
        return file_path
    fd, tmp_wav = tempfile.mkstemp(suffix=".wav", prefix="hestia-asr-")
    os.close(fd)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", file_path,
         "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", tmp_wav],
        check=True, capture_output=True, timeout=120,
    )
    return tmp_wav


def _endpoint() -> str:
    return (os.environ.get("PANDORA_HESTIA_ENDPOINT") or DEFAULT_ENDPOINT).strip()


def _caller() -> str:
    return (os.environ.get("PANDORA_HESTIA_CALLER") or DEFAULT_CALLER).strip()


_PROVIDER = HestiaAsrProvider()


def register(ctx) -> None:
    """Register the Hestia H-25 transcription provider."""
    ctx.register_transcription_provider(_PROVIDER)
