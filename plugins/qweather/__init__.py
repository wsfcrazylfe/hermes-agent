"""Weather tool for Hermes Agent (Pandora Hestia cloud proxy).

天气取数走 Pandora Hestia 的 ``weather_tool``（H-15）云端代理：和风天气 API Key
由 Hestia 单点托管，Hermes 侧不存 Key、不直连 QWeather。

- ``weather_get`` -> 当前实况与可选的逐小时/逐日预报。

Configuration via environment (all optional):

- ``PANDORA_HESTIA_ENDPOINT``  Hestia RPC endpoint, default ``http://127.0.0.1:19050/rpc``
- ``PANDORA_HESTIA_CALLER``    caller label sent to Hestia, default ``hermes``
- ``PANDORA_WEATHER_CITY``     default city display name, e.g. ``西安``
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://127.0.0.1:19050/rpc"
DEFAULT_CALLER = "hermes"
DEFAULT_CITY = "西安"
HTTP_TIMEOUT_SEC = 25.0


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _endpoint() -> str:
    return (os.environ.get("PANDORA_HESTIA_ENDPOINT") or DEFAULT_ENDPOINT).strip()


def _caller() -> str:
    return (os.environ.get("PANDORA_HESTIA_CALLER") or DEFAULT_CALLER).strip()


def _default_city() -> str:
    return (os.environ.get("PANDORA_WEATHER_CITY") or DEFAULT_CITY).strip()


def _auth_headers() -> dict:
    """Hestia 入向服务令牌（Bearer）与门头。"""
    headers = {
        "Content-Type": "application/json",
        "X-Pandora-Door": os.environ.get("PANDORA_RPC_DOOR", ""),
    }
    token = (os.environ.get("PANDORA_HESTIA_SERVICE_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _weather_tool(city: str) -> dict:
    """Call Hestia weather_tool and return the card object."""
    payload = {
        "method": "weather_tool",
        "params": {
            "city": city,
            "tool": "qweather",
            "params_ref": "hermes",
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
            f"hestia weather_tool failed: code={body.get('code')} "
            f"message={body.get('message')} reason={reason}"
        )
    data = body.get("data") or {}
    card = data.get("card")
    if not isinstance(card, dict):
        raise RuntimeError("hestia weather_tool: missing card in reply")
    return card


def _fmt_now(card: dict) -> dict:
    wind = card.get("wind") or {}
    return {
        "temp": card.get("temperature"),
        "text": card.get("phenomenon"),
        "wind_dir": wind.get("direction"),
        "wind_scale": wind.get("scale"),
        "humidity": card.get("humidity"),
        "feels_like": card.get("feels_like"),
        "obs_time": card.get("as_of"),
    }


def _fmt_24h(hourly: list) -> list:
    out = []
    for h in hourly[:8]:
        wind = h.get("wind") or {}
        out.append({
            "time": h.get("forecast_time"),
            "temp": h.get("temperature"),
            "text": h.get("condition_text"),
            "wind_dir": wind.get("direction"),
            "wind_scale": wind.get("scale"),
            "humidity": h.get("humidity"),
        })
    return out


def _fmt_7d(daily: list) -> list:
    out = []
    for d in daily[:7]:
        day = d.get("daytime") or {}
        night = d.get("nighttime") or {}
        day_wind = day.get("wind") or {}
        out.append({
            "date": (d.get("forecast_start_time") or "")[:10],
            "text_day": day.get("condition_text"),
            "text_night": night.get("condition_text"),
            "temp_max": day.get("temperature_max"),
            "temp_min": night.get("temperature_min"),
            "wind_dir_day": day_wind.get("direction"),
            "wind_scale_day": day_wind.get("scale"),
        })
    return out


def weather_get(args: dict) -> dict:
    """Current conditions and optional forecast for a city (default: 西安)."""
    city = str(args.get("location") or "").strip() or _default_city()
    forecast = str(args.get("forecast") or "now").strip().lower()
    if forecast not in ("now", "24h", "7d"):
        raise RuntimeError("weather_get: forecast must be one of now / 24h / 7d")

    card = _weather_tool(city)
    result: dict[str, Any] = {
        "ok": True,
        "city": card.get("city") or city,
        "source": card.get("source"),
        "now": _fmt_now(card),
    }
    if forecast == "24h":
        result["forecast"] = {
            "type": "24h",
            "hours": _fmt_24h(card.get("hourly_forecast") or []),
        }
    elif forecast == "7d":
        result["forecast"] = {
            "type": "7d",
            "days": _fmt_7d(card.get("daily_forecast") or []),
        }
    return json.dumps(result, ensure_ascii=False)


SCHEMAS = {
    "weather_get": {
        "name": "weather_get",
        "description": (
            "Get current weather and optional forecast for a city through the "
            "Pandora Hestia weather proxy (和风天气，云端托管 Key，Hermes 不持 Key). "
            "Default city is 西安. forecast: now (current conditions), "
            "24h (hourly next 8 hours) or 7d (daily 7 days)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "location": {
                    "type": "string",
                    "description": "City name (e.g. 北京 / 西安); default 西安.",
                },
                "forecast": {
                    "type": "string",
                    "enum": ["now", "24h", "7d"],
                    "description": "now = current conditions only; 24h = hourly forecast; 7d = 7-day forecast. Default now.",
                },
            },
            "required": [],
        },
    },
}

HANDLERS = {
    "weather_get": weather_get,
}


def register(ctx) -> None:
    """Register the weather tool."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(name=name, toolset="qweather", schema=schema, handler=HANDLERS[name])
