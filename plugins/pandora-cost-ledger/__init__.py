"""Pandora cost ledger for Hermes — dsh-cost-meter ported as a plugin.

Every provider API response fires ``post_api_request``; this plugin appends one JSON line
per request to ``$HERMES_HOME/ledger/ledger.jsonl`` with the normalized token usage
(``agent.usage_pricing.normalize_usage`` output), the request's model/provider/base_url
and timing. No pricing work happens on the hook path (the hook stays O(write one line)).

The ``cost_ledger`` tool aggregates the ledger over a window and prices each record with
Hermes' own ``agent.usage_pricing.estimate_usage_cost`` (models.dev pricing + official
docs snapshot), so the ledger never invents prices: records the catalog has no rate for
are counted as unpriced.
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LEDGER_LOCK = threading.Lock()
_MAX_APPEND_BYTES = 64 * 1024 * 1024  # rotate at 64 MB -> ledger.jsonl.1
_PRECISION = 6


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        return Path(get_hermes_home())
    except Exception:
        pass
    raw = os.environ.get("HERMES_HOME")
    return Path(raw) if raw else (Path.home() / ".hermes")


def _ledger_dir() -> Path:
    return _hermes_home() / "ledger"


def _ledger_path() -> Path:
    return _ledger_dir() / "ledger.jsonl"


def _append_record(record: dict[str, Any]) -> None:
    path = _ledger_path()
    line = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    with _LEDGER_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.exists() and path.stat().st_size + len(line) > _MAX_APPEND_BYTES:
                rotated = path.with_name("ledger.jsonl.1")
                os.replace(path, rotated)
        except OSError:
            pass
        with open(path, "ab") as fh:
            fh.write(line)


def _to_jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def on_post_api_request(**kwargs: Any) -> None:
    """``post_api_request`` hook: one ledger line per provider API request."""
    try:
        usage = kwargs.get("usage")
        if not isinstance(usage, dict) or not usage:
            return
        started = kwargs.get("started_at")
        ended = kwargs.get("ended_at")
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "epoch": round(time.time(), 3),
            "started_at": _to_jsonable(started),
            "ended_at": _to_jsonable(ended),
            "session_id": kwargs.get("session_id") or "",
            "turn_id": kwargs.get("turn_id"),
            "api_request_id": kwargs.get("api_request_id") or "",
            "task_id": kwargs.get("task_id") or "",
            "platform": kwargs.get("platform") or "",
            "model": kwargs.get("response_model") or kwargs.get("model") or "",
            "provider": kwargs.get("provider") or "",
            "base_url": kwargs.get("base_url") or "",
            "api_mode": kwargs.get("api_mode") or "",
            "finish_reason": kwargs.get("finish_reason") or "",
            "api_duration": kwargs.get("api_duration"),
            "usage": _to_jsonable(usage),
            "message_count": kwargs.get("message_count"),
            "assistant_tool_call_count": kwargs.get("assistant_tool_call_count"),
        }
        _append_record(record)
    except Exception:
        # The hook must never break a turn.
        pass


# --------------------------------------------------------------------------- pricing

def _canonical_usage(usage: dict[str, Any]) -> Any:
    from agent.usage_pricing import CanonicalUsage  # type: ignore

    allowed = {f.name for f in fields(CanonicalUsage)}
    data: dict[str, Any] = {}
    for key, value in usage.items():
        if key not in allowed:
            continue
        if key == "cache_write_by_ttl" and isinstance(value, list):
            value = tuple(tuple(item) for item in value if isinstance(item, (list, tuple)))
        data[key] = value
    data.setdefault("raw_usage", None)
    return CanonicalUsage(**data)


# ------------------------------------------------------------------- custom prices
# ``prices.json`` (next to this file) holds operator-maintained per-1M-token
# rates: {"models": {"<model_id>": {"input_per_1m": N, "output_per_1m": N,
# "cache_read_per_1m": N|null, "cache_write_per_1m": N|null, "currency": "USD"}},
# "budgets": {"daily": N}, "updated_at": iso8601}. Lookup order in
# _price_record: exact model key -> longest key the model id ends with ->
# built-in Hermes pricing -> unpriced. A rate may legitimately be 0 (free tier).

_PRICES_CACHE: tuple[float, dict[str, Any]] | None = None


def _prices_path() -> Path:
    return Path(__file__).resolve().parent / "prices.json"


def _load_prices() -> dict[str, Any]:
    """Read prices.json (mtime-cached; missing/corrupt file counts as no prices)."""
    global _PRICES_CACHE
    path = _prices_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    if _PRICES_CACHE is not None and _PRICES_CACHE[0] == mtime:
        return _PRICES_CACHE[1]
    data: dict[str, Any] = {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(parsed, dict):
            data = parsed
    except (OSError, ValueError):
        data = {}
    _PRICES_CACHE = (mtime, data)
    return data


def _custom_price_entry(model: str, prices: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Exact key match first, else the longest key the model id ends with."""
    models = prices.get("models")
    if not isinstance(models, dict) or not models:
        return None
    entry = models.get(model)
    if isinstance(entry, dict):
        return model, entry
    best_key = ""
    for key, value in models.items():
        key = str(key)
        if isinstance(value, dict) and key and model.endswith(key) and len(key) > len(best_key):
            best_key = key
    if not best_key:
        return None
    return best_key, models[best_key]


def _per_m_rate(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _custom_amount_usd(entry: dict[str, Any], usage: dict[str, Any]) -> float | None:
    """sum(tokens * per-1M rate) / 1e6. Missing cache rates bill as 0; a custom
    entry without numeric input/output rates is invalid (returns None)."""
    input_rate = _per_m_rate(entry.get("input_per_1m"))
    output_rate = _per_m_rate(entry.get("output_per_1m"))
    if input_rate is None or output_rate is None:
        return None
    cache_read_rate = _per_m_rate(entry.get("cache_read_per_1m"))
    cache_write_rate = _per_m_rate(entry.get("cache_write_per_1m"))
    amount = (
        _num(usage.get("input_tokens")) * input_rate
        + _num(usage.get("output_tokens")) * output_rate
        + _num(usage.get("cache_read_tokens")) * (0.0 if cache_read_rate is None else cache_read_rate)
        + _num(usage.get("cache_write_tokens")) * (0.0 if cache_write_rate is None else cache_write_rate)
    ) / 1_000_000.0
    return amount



# --- DeepSeek official price catalog (api-docs.deepseek.com "Models & Pricing"),
# built in so untagged channels price automatically (dsh parity: automatic model
# matching + peak/off-peak tiers + synced official prices). Users override any
# model via prices.json; this sits between custom and Hermes' models.dev catalog.
# Peak windows: 01:00-04:00 and 06:00-10:00 UTC Mon-Fri (Chinese public holidays
# not modelled), everything else off-peak at exactly half price. DeepSeek bills
# cache-miss input at the input rate with no separate cache-write fee, so
# cache_write_tokens join the input side. Rates are USD per 1M tokens.
_OFFICIAL_CATALOG: list[dict[str, Any]] = [
    {
        "id": "deepseek-v4.1-flash",
        "match": ["deepseek-v4.1-flash", "deepseek-v4-flash", "deepseek-flash"],
        "peak": {"input": 0.30, "output": 1.20, "cache_read": 0.006},
        "offpeak": {"input": 0.15, "output": 0.60, "cache_read": 0.003},
        "source": "official:deepseek:api-docs.deepseek.com/pricing",
    },
    {
        "id": "deepseek-v4.1-flash-magpie",
        "match": ["opendesign/deepseek-v4.1-flash", "magpie/deepseek-v4.1-flash", "deepseek-v4.1-flash-1214"],
        "peak": {"input": 0.30, "output": 1.20, "cache_read": 0.006},
        "offpeak": {"input": 0.15, "output": 0.60, "cache_read": 0.003},
        "source": "official:deepseek:api-docs.deepseek.com/pricing (magpie 网关路由同价)",
    },
    {
        "id": "mimo-v2.6-flash",
        "match": ["xiaomi/mimo-v2.6-flash", "mimo-v2.6-flash", "mimo-v2-flash"],
        "peak": {"input": 0.40, "output": 1.60, "cache_read": 0.008},
        "offpeak": {"input": 0.20, "output": 0.80, "cache_read": 0.004},
        "source": "official:xiaomi:platform.xiaomimimo.com (年费计划外按量档)",
    },
    {
        "id": "mimo-v2.5-tts",
        "match": ["mimo-v2.5-tts", "xiaomi/mimo-v2.5-tts"],
        "peak": {"input": 0.0, "output": 0.0, "cache_read": 0.0},
        "offpeak": {"input": 0.0, "output": 0.0, "cache_read": 0.0},
        "source": "official:xiaomi:TTS 按字符计费，token 口径记 0",
    },
    {
        "id": "deepseek-v4-pro",
        "match": ["deepseek-v4.1-pro", "deepseek-v4-pro", "deepseek-pro"],
        "peak": {"input": 1.32, "output": 3.96, "cache_read": 0.044},
        "offpeak": {"input": 0.66, "output": 1.98, "cache_read": 0.022},
        "source": "official:deepseek:api-docs.deepseek.com/pricing",
    },
]


# --------------------------------------------------------------------------- FX (裁定第 6 条)
# 三层汇率（照 dsh-cost-meter）：目录默认值 → prices.json fx_rates 覆盖 →
# 手动 exchange_rate/currency 覆盖 → 自动刷新（经 Hestia web_fetch 拉 open.er-api.com，
# 6 小时缓存，失败静默回落上层）。USD 为记账基准，CNY 为展示换算。

_DEFAULT_FX_RATES: dict[str, float] = {"CNY": 7.2, "EUR": 0.93}
_FX_CACHE: tuple[float, dict[str, float]] | None = None  # (fetched_at, rates)
_FX_REFRESH_SECS = 6 * 3600


def _auth_headers() -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    token = (os.environ.get("PANDORA_HESTIA_SERVICE_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _hestia_web_fetch(url: str) -> dict[str, Any] | None:
    """经 Hestia H-21 抓一个 URL，返回解析后的 JSON（汇率接口回 JSON 文本）。"""
    try:
        import urllib.request

        payload = json.dumps({
            "method": "web_fetch",
            "params": {"url": url, "caller": "hermes"},
        }).encode("utf-8")
        request = urllib.request.Request(
            "http://127.0.0.1:19050/rpc",
            data=payload,
            headers=_auth_headers(),
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=45) as response:
            body = json.loads(response.read().decode("utf-8"))
        if body.get("code") != 0:
            return None
        data = body.get("data") or {}
        content = data.get("content")
        if not isinstance(content, str):
            return None
        parsed = json.loads(content)
        if isinstance(parsed, dict) and isinstance(parsed.get("rates"), dict):
            rates = {}
            for code, value in parsed["rates"].items():
                try:
                    number = float(value)
                    if number > 0:
                        rates[code] = number
                except (TypeError, ValueError):
                    continue
            if rates:
                return rates
    except Exception:
        return None
    return None


def _refresh_fx() -> None:
    """自动刷新汇率（经 Hestia 出网拉 open.er-api.com），成功则更新内存缓存。"""
    global _FX_CACHE
    rates = _hestia_web_fetch("https://open.er-api.com/v6/latest/USD")
    if rates:
        _FX_CACHE = (time.time(), rates)


def _fx_rates() -> dict[str, float]:
    """三层汇率：手动/配置覆盖优先，自动刷新只补 USD 之外币种，目录默认兜底。"""
    rates = dict(_DEFAULT_FX_RATES)
    prices = _load_prices()
    stored = prices.get("fx_rates")
    if isinstance(stored, dict):
        for code, value in stored.items():
            try:
                number = float(value)
                if number > 0:
                    rates[str(code).upper()] = number
            except (TypeError, ValueError):
                continue
    manual_rate = prices.get("exchange_rate")
    manual_currency = str(prices.get("currency") or "CNY").upper()
    try:
        manual_number = float(manual_rate)
        if manual_number > 0:
            rates[manual_currency] = manual_number
    except (TypeError, ValueError):
        pass
    if _FX_CACHE is None or time.time() - _FX_CACHE[0] > _FX_REFRESH_SECS:
        _refresh_fx()
    if _FX_CACHE is not None:
        for code, value in _FX_CACHE[1].items():
            if code != "USD":
                try:
                    number = float(value)
                    if number > 0:
                        rates[code] = number
                except (TypeError, ValueError):
                    continue
    return rates


def _cny_of(amount_usd: float | None) -> float | None:
    """美元金额 → 人民币展示金额（记账基准仍是 USD）。"""
    if amount_usd is None:
        return None
    try:
        amount = float(amount_usd)
    except (TypeError, ValueError):
        return None
    return round(amount * _fx_rates().get("CNY", _DEFAULT_FX_RATES["CNY"]), 2)


def _sync_official_prices() -> None:
    """官方报价自动同步（裁定第 6 条）：经 Hestia 抓 DeepSeek 价格页，解析后写回
    prices.json models；失败静默——内置官方目录兜底。"""
    try:
        import re

        content = None
        try:
            import urllib.request

            payload = json.dumps({
                "method": "web_fetch",
                "params": {"url": "https://api-docs.deepseek.com/quick_start/pricing", "caller": "hermes"},
            }).encode("utf-8")
            request = urllib.request.Request(
                "http://127.0.0.1:19050/rpc",
                data=payload,
                headers=_auth_headers(),
                method="POST",
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=45) as response:
                body = json.loads(response.read().decode("utf-8"))
            if body.get("code") == 0:
                content = (body.get("data") or {}).get("content")
        except Exception:
            content = None
        if not content or "100万" not in content:
            return
        numbers = re.findall(r"(\d+\.\d+)", content)
        if len(numbers) < 6:
            return
        prices = _load_prices()
        models = prices.setdefault("models", {})
        models["deepseek-v4.1-flash"] = {
            "input_per_1m": numbers[0], "output_per_1m": numbers[1],
            "cache_read_per_1m": numbers[2], "source": "synced:deepseek-pricing",
        }
        models["deepseek-v4-pro"] = {
            "input_per_1m": numbers[3], "output_per_1m": numbers[4],
            "cache_read_per_1m": numbers[5], "source": "synced:deepseek-pricing",
        }
        _PRICES_CACHE = None
        Path(_prices_path()).write_text(
            json.dumps(prices, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        return


def _official_tier(ts: str) -> str:
    """'peak' | 'offpeak' from an ISO timestamp (UTC). No ts -> offpeak (the
    cheaper, majority schedule)."""
    try:
        from datetime import datetime, timezone

        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        t = t.astimezone(timezone.utc)
        if t.weekday() >= 5:
            return "offpeak"
        hour = t.hour
        return "peak" if (1 <= hour < 4 or 6 <= hour < 10) else "offpeak"
    except Exception:
        return "offpeak"


def _official_price(model: str, record: dict[str, Any]) -> dict[str, Any] | None:
    """Longest-key substring match on the model id, then peak/off-peak rates."""
    low = model.lower()
    best: tuple[str, dict[str, Any]] | None = None
    for entry in _OFFICIAL_CATALOG:
        for key in entry["match"]:
            if key in low and (best is None or len(key) > len(best[0])):
                best = (key, entry)
    if best is None:
        return None
    _, entry = best
    tier = _official_tier(record.get("ts") or record.get("started_at") or "")
    rates = entry["peak"] if tier == "peak" else entry["offpeak"]

    def _n(v: Any) -> float:
        try:
            return float(v or 0)
        except Exception:
            return 0.0

    usage = record.get("usage") or {}
    in_tok = _n(usage.get("input_tokens")) + _n(usage.get("cache_write_tokens"))
    out_tok = _n(usage.get("output_tokens"))
    cr_tok = _n(usage.get("cache_read_tokens"))
    amount = (
        in_tok * float(rates["input"])
        + out_tok * float(rates["output"])
        + cr_tok * float(rates["cache_read"])
    ) / 1_000_000.0
    return {
        "amount_usd": str(round(amount, _PRECISION)),
        "status": "priced-official",
        "source": f"{entry['source']}:{entry['id']}:{tier}",
    }


def _price_record(record: dict[str, Any]) -> dict[str, Any]:
    """{"amount_usd": "0.012345" | None, "status": ..., "source": ...}.

    Pricing order: prices.json exact model match -> longest key-suffix match
    (status "priced-custom", source "custom:<key>"), then Hermes built-in
    pricing (models.dev + official docs). No rate at all means status
    "unpriced" with amount_usd None. Token counts come from usage.input_tokens /
    output_tokens / cache_read_tokens / cache_write_tokens.
    """
    model = str(record.get("model") or "").strip()
    if not model:
        return {"amount_usd": None, "status": "unknown", "source": "no-model"}
    usage = record.get("usage") or {}
    custom = _custom_price_entry(model, _load_prices())
    if custom is not None:
        key, entry = custom
        amount = _custom_amount_usd(entry, usage)
        if amount is not None:
            return {
                "amount_usd": str(round(amount, _PRECISION)),
                "status": "priced-custom",
                "source": f"custom:{key}",
            }
    official = _official_price(model, record)
    if official is not None:
        return official

    try:
        from agent.usage_pricing import estimate_usage_cost  # type: ignore

        cu = _canonical_usage(usage)
        result = estimate_usage_cost(
            model,
            cu,
            provider=(record.get("provider") or None),
            base_url=(record.get("base_url") or None),
        )
        amount = getattr(result, "amount_usd", None)
        if amount is None:
            return {
                "amount_usd": None,
                "status": "unpriced",
                "source": str(getattr(result, "source", "") or "") or "builtin",
            }
        return {
            "amount_usd": str(round(float(amount), _PRECISION)),
            "status": str(getattr(result, "status", "") or ""),
            "source": str(getattr(result, "source", "") or ""),
        }
    except Exception as exc:  # pragma: no cover - pricing is best-effort
        return {"amount_usd": None, "status": "unpriced", "source": f"error: {exc}"[:200]}


# --------------------------------------------------------------------------- ledger read

def _iter_records() -> list[dict[str, Any]]:
    path = _ledger_path()
    rows: list[dict[str, Any]] = []
    for candidate in (path.with_name("ledger.jsonl.1"), path):
        try:
            with open(candidate, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
        except FileNotFoundError:
            continue
    return rows


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def cost_ledger(args: dict[str, Any] | None = None, **kwargs: Any) -> str:
    """Aggregate the ledger over a look-back window and price every record."""
    args = args or {}
    days = args.get("days")
    try:
        days = 7 if days is None else int(days)
    except (TypeError, ValueError):
        days = 7
    if days < 0:
        days = 7
    session_filter = str(args.get("session_id") or "").strip()
    limit = args.get("limit")
    try:
        limit = max(0, min(100, int(limit or 0)))
    except (TypeError, ValueError):
        limit = 0

    cutoff = time.time() - days * 86400 if days else 0.0
    rows = [
        r for r in _iter_records()
        if _num(r.get("epoch")) >= cutoff
        and (not session_filter or str(r.get("session_id") or "") == session_filter)
    ]

    totals = {
        "requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 0,
        "cost_usd": 0.0,
        "cost_cny": 0.0,
        "fx_cny": None,
        "unpriced_requests": 0,
    }
    by_model: dict[str, dict[str, Any]] = {}

    _sync_official_prices()
    totals["fx_cny"] = _fx_rates().get("CNY")

    for record in rows:
        usage = record.get("usage") or {}
        price = _price_record(record)
        model = str(record.get("model") or "(unknown)")
        bucket = by_model.setdefault(model, {
            "requests": 0, "input_tokens": 0, "output_tokens": 0,
            "cache_read_tokens": 0, "cache_write_tokens": 0,
            "total_tokens": 0, "cost_usd": 0.0, "cost_cny": 0.0, "unpriced_requests": 0,
        })
        inp = int(_num(usage.get("input_tokens")))
        out = int(_num(usage.get("output_tokens")))
        cr = int(_num(usage.get("cache_read_tokens")))
        cw = int(_num(usage.get("cache_write_tokens")))
        rt = int(_num(usage.get("reasoning_tokens")))
        total = int(_num(usage.get("total_tokens"))) or (inp + out + cr + cw)

        totals["requests"] += 1
        totals["input_tokens"] += inp
        totals["output_tokens"] += out
        totals["cache_read_tokens"] += cr
        totals["cache_write_tokens"] += cw
        totals["reasoning_tokens"] += rt
        totals["total_tokens"] += total

        bucket["requests"] += 1
        bucket["input_tokens"] += inp
        bucket["output_tokens"] += out
        bucket["cache_read_tokens"] += cr
        bucket["cache_write_tokens"] += cw
        bucket["total_tokens"] += total

        amount = price.get("amount_usd")
        if amount is None:
            totals["unpriced_requests"] += 1
            bucket["unpriced_requests"] += 1
        else:
            value = float(amount)
            totals["cost_usd"] += value
            bucket["cost_usd"] += value
            cny = _cny_of(amount)
            if cny is not None:
                totals["cost_cny"] += cny
                bucket["cost_cny"] += cny

    for bucket in by_model.values():
        bucket["cost_usd"] = round(bucket["cost_usd"], _PRECISION)
        bucket["cost_cny"] = round(bucket["cost_cny"], 2)
    totals["cost_usd"] = round(totals["cost_usd"], _PRECISION)
    totals["cost_cny"] = round(totals["cost_cny"], 2)

    result: dict[str, Any] = {
        "window_days": days,
        "session_id": session_filter or None,
        "totals": totals,
        "by_model": by_model,
        "ledger": str(_ledger_path()),
        "ledger_exists": _ledger_path().exists(),
        "recent": rows[-limit:] if limit else [],
    }
    return json.dumps(result, ensure_ascii=False)


SCHEMA = {
    "name": "cost_ledger",
    "description": (
        "Aggregate the Hermes cost ledger (one record per provider API request: token usage, "
        "cache read/write, cost priced with Hermes' models.dev pricing). Returns totals, a "
        "per-model breakdown and optionally the newest records in the window."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "days": {"type": "integer", "description": "Look-back window in days (default 7; 0 = whole ledger)."},
            "session_id": {"type": "string", "description": "Only count records from this session id."},
            "limit": {"type": "integer", "description": "Include the newest N records (0-100, default 0 = none)."},
        },
    },
}


def register(ctx) -> None:
    ctx.register_hook("post_api_request", on_post_api_request)
    ctx.register_tool(name="cost_ledger", toolset="pandora_cost", schema=SCHEMA, handler=cost_ledger)
