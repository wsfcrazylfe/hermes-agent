"""Pandora console backend — mounted under /api/plugins/pandora-ui/.

Reads the gateway state directly (read-only):
  * state.db          -> sessions + session_model_usage (context & cost tab)
  * goals/*.json      -> goal objects from pandora-goal
  * team_tasks/*.json -> shared task boards from subagent-team
  * genui/specs.jsonl -> UI specs emitted by the genui_emit tool
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter

router = APIRouter()


def _hermes_home() -> Path:
    raw = os.environ.get("HERMES_HOME")
    if raw:
        return Path(raw)
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        return Path(get_hermes_home())
    except Exception:
        return Path.home() / ".hermes"


def _db() -> sqlite3.Connection | None:
    path = _hermes_home() / "state.db"
    if not path.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        return con
    except sqlite3.Error:
        return None


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


@router.get("/context")
def context() -> dict:
    """Session token/cost overview from state.db (sessions + session_model_usage)."""
    con = _db()
    if con is None:
        return {"available": False, "error": "state.db not found", "sessions": [], "by_model": [], "totals": {}}
    try:
        rows = con.execute(
            "SELECT id, title, model, api_call_count, input_tokens, output_tokens, cache_read_tokens, "
            "cache_write_tokens, reasoning_tokens, estimated_cost_usd, message_count, last_activity_at, "
            "billing_provider FROM sessions WHERE COALESCE(archived, 0) = 0 "
            "ORDER BY COALESCE(last_activity_at, 0) DESC LIMIT 40"
        ).fetchall()
        sessions = [
            {
                "session_id": r["id"],
                "title": r["title"] or "",
                "model": r["model"] or "",
                "provider": r["billing_provider"] or "",
                "api_calls": int(_num(r["api_call_count"])),
                "input_tokens": int(_num(r["input_tokens"])),
                "output_tokens": int(_num(r["output_tokens"])),
                "cache_read_tokens": int(_num(r["cache_read_tokens"])),
                "cache_write_tokens": int(_num(r["cache_write_tokens"])),
                "reasoning_tokens": int(_num(r["reasoning_tokens"])),
                "cost_usd": round(_num(r["estimated_cost_usd"]), 6),
                "messages": int(_num(r["message_count"])),
                "last_activity_at": _num(r["last_activity_at"]),
            }
            for r in rows
        ]
        by_model_rows = con.execute(
            "SELECT model, COUNT(*) AS sessions, SUM(COALESCE(api_call_count,0)) AS calls, "
            "SUM(COALESCE(input_tokens,0)) AS input_tokens, SUM(COALESCE(output_tokens,0)) AS output_tokens, "
            "SUM(COALESCE(cache_read_tokens,0)) AS cache_read_tokens, "
            "SUM(COALESCE(cache_write_tokens,0)) AS cache_write_tokens, "
            "SUM(COALESCE(estimated_cost_usd,0)) AS cost_usd "
            "FROM sessions WHERE COALESCE(archived, 0) = 0 AND COALESCE(model,'') <> '' GROUP BY model"
        ).fetchall()
        by_model = [
            {
                "model": r["model"],
                "sessions": int(_num(r["sessions"])),
                "api_calls": int(_num(r["calls"])),
                "input_tokens": int(_num(r["input_tokens"])),
                "output_tokens": int(_num(r["output_tokens"])),
                "cache_read_tokens": int(_num(r["cache_read_tokens"])),
                "cache_write_tokens": int(_num(r["cache_write_tokens"])),
                "cost_usd": round(_num(r["cost_usd"]), 6),
            }
            for r in by_model_rows
        ]
        totals_row = con.execute(
            "SELECT COUNT(*) AS sessions, SUM(COALESCE(api_call_count,0)) AS calls, "
            "SUM(COALESCE(input_tokens,0)) AS input_tokens, SUM(COALESCE(output_tokens,0)) AS output_tokens, "
            "SUM(COALESCE(cache_read_tokens,0)) AS cache_read_tokens, "
            "SUM(COALESCE(cache_write_tokens,0)) AS cache_write_tokens, "
            "SUM(COALESCE(estimated_cost_usd,0)) AS cost_usd "
            "FROM sessions WHERE COALESCE(archived, 0) = 0"
        ).fetchone()
        totals = {
            "sessions": int(_num(totals_row["sessions"])),
            "api_calls": int(_num(totals_row["calls"])),
            "input_tokens": int(_num(totals_row["input_tokens"])),
            "output_tokens": int(_num(totals_row["output_tokens"])),
            "cache_read_tokens": int(_num(totals_row["cache_read_tokens"])),
            "cache_write_tokens": int(_num(totals_row["cache_write_tokens"])),
            "cost_usd": round(_num(totals_row["cost_usd"]), 6),
        }
        return {"available": True, "totals": totals, "by_model": by_model, "sessions": sessions}
    except sqlite3.Error as exc:
        return {"available": False, "error": str(exc), "sessions": [], "by_model": [], "totals": {}}
    finally:
        con.close()


@router.get("/sessions")
def sessions() -> dict:
    """Session list for the inspector tab."""
    data = context()
    items = [
        {
            "session_id": s["session_id"],
            "title": s["title"],
            "model": s["model"],
            "messages": s["messages"],
            "last_activity_at": s["last_activity_at"],
        }
        for s in data.get("sessions", [])
    ]
    return {"sessions": items}


@router.get("/inspector")
def inspector(session_id: str = "", limit: int = 200) -> dict:
    """Raw messages of one session (for debugging / anomaly hunting)."""
    con = _db()
    if con is None:
        return {"available": False, "messages": []}
    limit = max(1, min(1000, int(limit or 200)))
    try:
        if not session_id:
            row = con.execute(
                "SELECT id FROM sessions WHERE COALESCE(archived,0)=0 ORDER BY COALESCE(last_activity_at,0) DESC LIMIT 1"
            ).fetchone()
            session_id = row["id"] if row else ""
        if not session_id:
            return {"available": True, "session_id": "", "messages": [], "total": 0}
        rows = con.execute(
            "SELECT rowid AS rid, role, tool_name, substr(content, 1, 800) AS snippet, token_count, timestamp "
            "FROM messages WHERE session_id = ? ORDER BY rowid ASC LIMIT ?",
            (session_id, limit),
        ).fetchall()
        total = con.execute("SELECT COUNT(*) AS n FROM messages WHERE session_id = ?", (session_id,)).fetchone()["n"]
        messages = [
            {
                "index": int(r["rid"]),
                "role": r["role"] or "",
                "tool_name": r["tool_name"] or "",
                "content": r["snippet"] or "",
                "tokens": int(_num(r["token_count"])),
                "ts": _num(r["timestamp"]),
            }
            for r in rows
        ]
        return {"available": True, "session_id": session_id, "messages": messages, "total": int(total)}
    except sqlite3.Error as exc:
        return {"available": False, "error": str(exc), "messages": []}
    finally:
        con.close()


def _json_dir(directory: Path) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    try:
        files = sorted(directory.glob("*.json"))
    except OSError:
        return out
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict):
            out.append((path.stem, payload))
    return out


@router.get("/timeline")
def timeline() -> dict:
    """Goals (pandora-goal) + shared task boards (subagent-team) with weighted progress."""
    home = _hermes_home()
    goals: list[dict] = []
    for key, state in _json_dir(home / "goals"):
        for goal in state.get("goals", []) or []:
            if not isinstance(goal, dict):
                continue
            goals.append(
                {
                    "board": key,
                    "id": goal.get("id") or "",
                    "title": goal.get("title") or "",
                    "success_criteria": goal.get("success_criteria") or "",
                    "status": goal.get("status") or "",
                    "round": int(_num(goal.get("round"))),
                    "max_rounds": int(_num(goal.get("max_rounds"))),
                    "notes": goal.get("notes") or [],
                    "updated_at": goal.get("updated_at") or "",
                }
            )
    boards: list[dict] = []
    for key, state in _json_dir(home / "team_tasks"):
        tasks = state.get("tasks") or []
        view = []
        for t in tasks:
            if not isinstance(t, dict):
                continue
            view.append(
                {
                    "id": t.get("id") or "",
                    "subject": t.get("subject") or "",
                    "status": t.get("status") or "",
                    "owner": t.get("owner") or "",
                    "blocked_by": t.get("blockedBy") or [],
                    "write_scopes": t.get("writeScopes") or [],
                }
            )
        done = sum(1 for t in view if t["status"] == "completed")
        boards.append({"board": key, "tasks": view, "total": len(view), "completed": done})
    return {"goals": goals, "boards": boards}


@router.get("/genui")
def genui(limit: int = 20) -> dict:
    """Newest genui specs (from the genui_emit tool)."""
    path = _hermes_home() / "genui" / "specs.jsonl"
    specs: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        lines = []
    for line in lines[-max(1, min(200, int(limit or 20))):]:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            specs.append(record)
    specs.reverse()
    return {"specs": specs}


# --------------------------------------------------------------------- ledger

def _num_f(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _ledger_module() -> Any:
    """The pandora-cost-ledger plugin module (already loaded by the gateway, else by path)."""
    import importlib.util
    import sys

    for mod in list(sys.modules.values()):
        f = getattr(mod, "__file__", "") or ""
        if "pandora-cost-ledger" in f:
            return mod
    path = _hermes_home() / "plugins" / "pandora-cost-ledger" / "__init__.py"
    if not path.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location("pandora_cost_ledger_console", path)
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


# ------------------------------------------------------------------- prices
# Hand-filled per-1M-token prices shared with the pandora-cost-ledger plugin:
# $HERMES_HOME/plugins/pandora-cost-ledger/prices.json. Writes are atomic
# (tmp file + rename). Optional top-level "budgets": {"daily": N} feeds the
# console budget bar.

_TZ8 = timezone(timedelta(hours=8))


def _prices_path() -> Path:
    return _hermes_home() / "plugins" / "pandora-cost-ledger" / "prices.json"


def _load_prices() -> dict:
    try:
        data = json.loads(_prices_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"models": {}}
    if not isinstance(data, dict):
        return {"models": {}}
    if not isinstance(data.get("models"), dict):
        data["models"] = {}
    return data


def _save_prices(data: dict) -> dict:
    payload = dict(data or {})
    if not isinstance(payload.get("models"), dict):
        payload["models"] = {}
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    path = _prices_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("prices.json.tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(path))
    return payload


def _match_custom_price(model: str, prices: dict) -> tuple[str, dict] | None:
    """Exact key match first, else the longest key the model id ends with."""
    models = prices.get("models") or {}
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


@router.get("/prices")
def get_prices() -> dict:
    """Hand-filled prices + pricing source per model seen in the last 30 days."""
    prices = _load_prices()
    models_in_ledger: list[dict] = []
    mod = _ledger_module()
    if mod is not None:
        cutoff = datetime.now(timezone.utc).timestamp() - 30 * 86400
        names: set[str] = set()
        try:
            for rec in mod._iter_records() or []:
                if _num_f(rec.get("epoch")) < cutoff:
                    continue
                name = str(rec.get("model") or "").strip()
                if name:
                    names.add(name)
        except Exception:
            names = set()
        for name in sorted(names):
            if _match_custom_price(name, prices) is not None:
                models_in_ledger.append({"model": name, "priced": True, "source": "custom"})
                continue
            try:
                price = mod._price_record({"model": name, "usage": {"input_tokens": 1000000}})
            except Exception:
                price = {"amount_usd": None, "status": "unpriced"}
            status = str(price.get("status") or "").lower()
            if price.get("amount_usd") is None or "unpriced" in status:
                models_in_ledger.append({"model": name, "priced": False, "source": "unpriced"})
            else:
                models_in_ledger.append({"model": name, "priced": True, "source": "builtin"})
    return {"ok": True, "prices": prices, "models_in_ledger": models_in_ledger}


@router.post("/prices")
def upsert_price(payload: dict) -> dict:
    """Upsert one model's per-1M-token prices into prices.json (atomic write)."""
    if not isinstance(payload, dict):
        return {"ok": False, "error": "body must be a json object"}
    model = str(payload.get("model") or "").strip()
    if not model:
        return {"ok": False, "error": "model is required"}
    try:
        input_per_1m = float(payload.get("input_per_1m"))
        output_per_1m = float(payload.get("output_per_1m"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "input_per_1m and output_per_1m must be numbers"}

    def _optional(name: str) -> float | None:
        value = payload.get(name)
        if value is None or value == "":
            return None
        return float(value)

    try:
        cache_read_per_1m = _optional("cache_read_per_1m")
        cache_write_per_1m = _optional("cache_write_per_1m")
    except (TypeError, ValueError):
        return {"ok": False, "error": "cache_read_per_1m/cache_write_per_1m must be numbers or null"}
    prices = _load_prices()
    models = prices.setdefault("models", {})
    models[model] = {
        "input_per_1m": input_per_1m,
        "output_per_1m": output_per_1m,
        "cache_read_per_1m": cache_read_per_1m,
        "cache_write_per_1m": cache_write_per_1m,
        "currency": "USD",
    }
    saved = _save_prices(prices)
    return {"ok": True, "model": model, "prices": saved}


# --------------------------------------------------------- ledger aggregates

def _empty_bucket() -> dict:
    return {"requests": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_usd": 0.0}


def _add_bucket(bucket: dict, inp: int, out: int, total: int, cost: float) -> None:
    bucket["requests"] += 1
    bucket["input_tokens"] += inp
    bucket["output_tokens"] += out
    bucket["total_tokens"] += total
    bucket["cost_usd"] += cost


def _round_bucket(bucket: dict) -> dict:
    out = dict(bucket)
    out["cost_usd"] = round(out["cost_usd"], 6)
    return out


def _ledger_aggregates(mod: Any, days: int, data: dict) -> dict:
    """today / month (UTC+8), daily trend, hourly heatmap, top session costs."""
    now = datetime.now(_TZ8)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = today_start.replace(day=1)
    days = max(1, int(days or 30))
    trend_start = today_start - timedelta(days=days - 1)
    heat_start = today_start - timedelta(days=6)
    floor = min(trend_start, month_start, heat_start).timestamp()
    try:
        records = [r for r in (mod._iter_records() or []) if _num_f(r.get("epoch")) >= floor]
    except Exception:
        records = []

    today = _empty_bucket()
    month = _empty_bucket()
    trend: list[dict] = []
    for i in range(days):
        day = trend_start + timedelta(days=i)
        trend.append({"date": day.strftime("%m-%d"), "requests": 0, "cost_usd": 0.0, "total_tokens": 0})
    trend_map = {t["date"]: t for t in trend}
    heat_acc: dict = {}
    sess_acc: dict = {}

    for rec in records:
        epoch = _num_f(rec.get("epoch"))
        try:
            dt = datetime.fromtimestamp(epoch, _TZ8) if epoch else now
        except (OverflowError, OSError, ValueError):
            dt = now
        usage = rec.get("usage") or {}
        inp = int(_num_f(usage.get("input_tokens")))
        out = int(_num_f(usage.get("output_tokens")))
        cr = int(_num_f(usage.get("cache_read_tokens")))
        cw = int(_num_f(usage.get("cache_write_tokens")))
        total = int(_num_f(usage.get("total_tokens"))) or (inp + out + cr + cw)
        try:
            amount = mod._price_record(rec).get("amount_usd")
        except Exception:
            amount = None
        cost = float(amount) if amount is not None else 0.0

        if dt >= today_start:
            _add_bucket(today, inp, out, total, cost)
        if dt >= month_start:
            _add_bucket(month, inp, out, total, cost)
        if dt >= trend_start:
            t = trend_map.get(dt.strftime("%m-%d"))
            if t is not None:
                t["requests"] += 1
                t["cost_usd"] += cost
                t["total_tokens"] += total
            sid = str(rec.get("session_id") or "")
            if sid:
                s = sess_acc.setdefault(sid, {"session_id": sid, "cost_usd": 0.0, "total_tokens": 0, "requests": 0})
                s["requests"] += 1
                s["total_tokens"] += total
                s["cost_usd"] += cost
        if dt >= heat_start:
            h = heat_acc.setdefault((dt.strftime("%m-%d"), dt.hour), {"requests": 0, "cost_usd": 0.0})
            h["requests"] += 1
            h["cost_usd"] += cost

    for t in trend:
        t["cost_usd"] = round(t["cost_usd"], 6)
    heatmap = [
        {"date": key[0], "hour": int(key[1]), "cost_usd": round(val["cost_usd"], 6)}
        for key, val in sorted(heat_acc.items())
        if val["requests"] > 0
    ]
    session_costs = sorted(
        (
            {
                "session_id": s["session_id"],
                "cost_usd": round(s["cost_usd"], 6),
                "total_tokens": int(s["total_tokens"]),
                "requests": int(s["requests"]),
            }
            for s in sess_acc.values()
        ),
        key=lambda s: s["cost_usd"],
        reverse=True,
    )[:12]
    totals = data.get("totals") or {}
    denom = _num_f(totals.get("input_tokens")) + _num_f(totals.get("cache_read_tokens")) + _num_f(totals.get("cache_write_tokens"))
    cache_hit_rate = (_num_f(totals.get("cache_read_tokens")) / denom) if denom > 0 else 0.0
    return {
        "today": _round_bucket(today),
        "month": _round_bucket(month),
        "trend": trend,
        "heatmap": heatmap,
        "cache_hit_rate": round(cache_hit_rate, 6),
        "session_costs": session_costs,
    }


@router.get("/ledger")
def ledger(days: int = 30, limit: int = 50) -> dict:
    """Cost ledger (pandora-cost-ledger): totals, by-model, newest priced records.

    Also reports today/month (UTC+8), the daily trend, the hourly heatmap,
    the global cache hit rate and top session costs.
    """
    mod = _ledger_module()
    if mod is None:
        return {"available": False, "error": "pandora-cost-ledger plugin not found"}
    try:
        data = json.loads(mod.cost_ledger({"days": int(days or 30), "limit": int(limit or 50)}))
    except Exception as exc:
        return {"available": False, "error": str(exc)}
    models = []
    for name, bucket in (data.get("by_model") or {}).items():
        row = dict(bucket or {})
        row["model"] = name
        denom = (
            _num_f(row.get("input_tokens"))
            + _num_f(row.get("cache_read_tokens"))
            + _num_f(row.get("cache_write_tokens"))
        )
        row["cache_hit_rate"] = round(_num_f(row.get("cache_read_tokens")) / denom, 6) if denom > 0 else 0.0
        row.setdefault("cost_usd", 0.0)
        models.append(row)
    models.sort(key=lambda r: _num_f(r.get("cost_usd")), reverse=True)
    recent = []
    for rec in data.get("recent") or []:
        usage = rec.get("usage") or {}
        price = mod._price_record(rec)
        recent.append(
            {
                "ts": rec.get("ts") or "",
                "epoch": _num_f(rec.get("epoch")),
                "session_id": rec.get("session_id") or "",
                "turn_id": rec.get("turn_id") or "",
                "model": rec.get("model") or "",
                "finish_reason": rec.get("finish_reason") or "",
                "input_tokens": int(_num_f(usage.get("input_tokens"))),
                "output_tokens": int(_num_f(usage.get("output_tokens"))),
                "cache_read_tokens": int(_num_f(usage.get("cache_read_tokens"))),
                "cache_write_tokens": int(_num_f(usage.get("cache_write_tokens"))),
                "cost_usd": price.get("amount_usd"),
                "cost_status": price.get("status"),
            }
        )
    out = {
        "available": True,
        "window_days": data.get("window_days"),
        "totals": data.get("totals") or {},
        "by_model": models,
        "recent": recent,
        "ledger_exists": data.get("ledger_exists"),
    }
    try:
        out.update(_ledger_aggregates(mod, int(days or 30), data))
    except Exception as exc:
        out["aggregates_error"] = str(exc)[:200]
    return out


# ------------------------------------------------------------- console (HTML)
# The console page is rendered here, server-side and self-contained, and shown in
# a sandboxed iframe (an opaque origin: it can reach nothing of the app, its
# storage or the preload bridge). No external resources, no fetch, no cookies.

import html as _html_mod
import time as _time_mod


def _h(value: Any) -> str:
    return _html_mod.escape("" if value is None else str(value))


def _fmt_ts(ts: Any) -> str:
    n = _num_f(ts)
    if not n:
        return ""
    if n > 1e12:
        n = n / 1000.0
    try:
        return _time_mod.strftime("%Y-%m-%d %H:%M:%S", _time_mod.localtime(n))
    except Exception:
        return ""


def _fmt_num(value: Any) -> str:
    n = _num_f(value)
    a = abs(n)
    if a >= 1e9:
        return "%.2fB" % (n / 1e9)
    if a >= 1e6:
        return "%.2fM" % (n / 1e6)
    if a >= 1e3:
        return "%.1fK" % (n / 1e3)
    return str(round(n, 3))


def _fmt_usd(value: Any) -> str:
    try:
        return "$%.4f" % float(value or 0)
    except (TypeError, ValueError):
        return "$0.0000"


def _table(headers: list, rows: list) -> str:
    head = "".join("<th>%s</th>" % _h(c) for c in headers)
    body = "".join("<tr>" + "".join("<td>%s</td>" % c for c in row) + "</tr>" for row in rows)
    return "<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>" % (head, body)


def _cards(items: list) -> str:
    return '<div class="cards">' + "".join(
        '<div class="card"><div class="cl">%s</div><div class="cv">%s</div></div>' % (_h(label), _h(value))
        for label, value in items
    ) + "</div>"


def _bar(pct: Any) -> str:
    try:
        w = max(0.0, min(100.0, float(pct or 0)))
    except (TypeError, ValueError):
        w = 0.0
    return '<div class="bar"><span style="width:%.1f%%"></span></div>' % w


def _stat_card(label: str, bucket: dict) -> str:
    return (
        '<div class="card"><div class="cl">%s</div><div class="cv">%s</div>'
        '<div class="mut">请求 %s · tokens %s</div></div>'
        % (
            _h(label),
            _h(_fmt_usd(bucket.get("cost_usd"))),
            _h(_fmt_num(bucket.get("requests"))),
            _h(_fmt_num(bucket.get("total_tokens"))),
        )
    )


_PRICE_SCRIPT = """
<script>
function savePrice(i){
  var g=function(id){var el=document.getElementById(id);return el?el.value:'';};
  var cr=g('pr'+i), cw=g('pw'+i);
  var body={
    model:g('pm'+i),
    input_per_1m:parseFloat(g('pi'+i)||'0')||0,
    output_per_1m:parseFloat(g('po'+i)||'0')||0,
    cache_read_per_1m:(cr===''?null:parseFloat(cr)),
    cache_write_per_1m:(cw===''?null:parseFloat(cw))
  };
  window.parent.postMessage({type:'pandora-prices-save',payload:body},'*');
  if (window.parent === window) {
    fetch('/api/plugins/pandora-ui/prices',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
      .then(function(){location.reload();},function(){location.reload();});
  }
}
</script>
"""


def _price_form() -> str:
    try:
        pdata = get_prices()
    except Exception as exc:
        return "<div class='mut'>定价不可用：%s</div>" % _h(exc)
    prices = pdata.get("prices") or {}
    items = pdata.get("models_in_ledger") or []
    head = (
        "<tr><th>模型</th><th>input/1M</th><th>output/1M</th>"
        "<th>cache_read/1M</th><th>cache_write/1M</th><th></th></tr>"
    )
    rows = []
    for i, item in enumerate(items):
        name = str(item.get("model") or "")
        hit = _match_custom_price(name, prices)
        entry = hit[1] if hit else {}
        if not item.get("priced"):
            note = "<div class='warn'>未定价，成本显示 0</div>"
        elif item.get("source") == "custom":
            note = "<div class='mut'>自定义价 · 匹配键 %s</div>" % _h(hit[0] if hit else "")
        else:
            note = "<div class='mut'>内置价</div>"

        def _v(key: str) -> str:
            value = entry.get(key) if entry else None
            return "" if value is None else str(value)

        rows.append(
            "<tr><td><div>%s</div>%s<input type='hidden' id='pm%d' value='%s'></td>"
            "<td><input class='pinput' id='pi%d' type='number' step='any' value='%s'></td>"
            "<td><input class='pinput' id='po%d' type='number' step='any' value='%s'></td>"
            "<td><input class='pinput' id='pr%d' type='number' step='any' value='%s'></td>"
            "<td><input class='pinput' id='pw%d' type='number' step='any' value='%s'></td>"
            "<td><button class='pbtn' type='button' onclick='savePrice(%d)'>保存</button></td></tr>"
            % (
                _h(name),
                note,
                i,
                _h(name),
                i,
                _h(_v("input_per_1m")),
                i,
                _h(_v("output_per_1m")),
                i,
                _h(_v("cache_read_per_1m")),
                i,
                _h(_v("cache_write_per_1m")),
                i,
            )
        )
    if not rows:
        rows.append("<tr><td colspan='6' class='mut'>近 30 天账本暂无模型</td></tr>")
    return "<table><thead>%s</thead><tbody>%s</tbody></table>%s" % (head, "".join(rows), _PRICE_SCRIPT)


def _cost_tab(ctx: dict, led: dict) -> str:
    """The 成本 tab, laid out like the dsh Cost page: 总览与预算 / 趋势与排行 /
    缓存与模型统计 / 会话成本分布 / 定价."""
    led = led if isinstance(led, dict) else {}
    ctx = ctx if isinstance(ctx, dict) else {}
    totals = led.get("totals") or {}
    today = led.get("today") or {}
    month = led.get("month") or {}

    # context mini card (the old context tab, condensed)
    ct = ctx.get("totals") or {}
    s = ""
    if not led.get("available"):
        s += "<div class='mut'>成本账本不可用：%s</div>" % _h(led.get("error") or "unknown")
    s += (
        '<div class="card minictx"><div class="cl">上下文（会话维度）</div>'
        '<div class="mut">会话 %s · API 调用 %s · 输入 %s · 输出 %s · 缓存读 %s · 成本 %s</div></div>'
        % (
            _h(_fmt_num(ct.get("sessions"))),
            _h(_fmt_num(ct.get("api_calls"))),
            _h(_fmt_num(ct.get("input_tokens"))),
            _h(_fmt_num(ct.get("output_tokens"))),
            _h(_fmt_num(ct.get("cache_read_tokens"))),
            _h(_fmt_usd(ct.get("cost_usd"))),
        )
    )

    # 1. 总览与预算
    budget = 0.0
    try:
        budget = float((_load_prices().get("budgets") or {}).get("daily") or 0)
    except (TypeError, ValueError):
        budget = 0.0
    if budget > 0:
        budget_line = (
            '<div class="row"><span class="lbl">预算 %s/日</span>%s'
            '<span class="mut">今日 %s / 预算 %s</span></div>'
            % (
                _h(_fmt_usd(budget)),
                _bar(_num_f(today.get("cost_usd")) / budget * 100),
                _h(_fmt_usd(today.get("cost_usd"))),
                _h(_fmt_usd(budget)),
            )
        )
    else:
        budget_line = '<div class="row"><span class="lbl">预算</span><span class="mut">未设预算</span></div>'
    s += "<h3>总览与预算</h3>"
    s += '<div class="cards">%s%s%s</div>' % (
        _stat_card("今日", today),
        _stat_card("本月", month),
        _stat_card("累计", totals),
    )
    s += budget_line

    # 2. 趋势与排行
    s += "<h3>趋势与排行</h3>"
    trend = led.get("trend") or []
    peak = max([0.0] + [_num_f(t.get("cost_usd")) for t in trend]) or 1.0
    bars = []
    for t in trend:
        h = _num_f(t.get("cost_usd")) / peak * 100
        bars.append(
            '<div class="cbarwrap"><div class="cbar" style="height:%.1f%%"></div>'
            '<div class="clab">%s<br>%s</div></div>'
            % (h if h > 0 else 1.5, _h(t.get("date")), _h(_fmt_usd(t.get("cost_usd"))))
        )
    s += '<div class="chart">%s</div>' % "".join(bars)
    total_cost = _num_f(totals.get("cost_usd")) or 1.0
    rank_rows = []
    for m in (led.get("by_model") or []):
        cost = _num_f(m.get("cost_usd"))
        rank_rows.append(
            [
                _h(m.get("model")),
                _h(_fmt_num(m.get("requests"))),
                _h(_fmt_num(m.get("total_tokens"))),
                _h(_fmt_usd(cost)),
                _bar(cost / total_cost * 100),
            ]
        )
    s += (
        _table(["模型", "请求数", "tokens", "成本", "成本占比"], rank_rows)
        if rank_rows
        else "<div class='mut'>暂无模型数据</div>"
    )

    # 3. 缓存与模型统计
    s += "<h3>缓存与模型统计</h3>"
    rate = _num_f(led.get("cache_hit_rate"))
    s += '<div class="big">%.2f%%</div>%s' % (rate * 100, _bar(rate * 100))
    inp = _num_f(totals.get("input_tokens"))
    out = _num_f(totals.get("output_tokens"))
    cw = _num_f(totals.get("cache_write_tokens"))
    cr = _num_f(totals.get("cache_read_tokens"))
    seg_total = (inp + out + cw + cr) or 1.0
    segs = [("input", inp, "seg1"), ("output", out, "seg2"), ("cache_write", cw, "seg3"), ("cache_read", cr, "seg4")]
    s += '<div class="stack">%s</div>' % "".join(
        '<span class="%s" style="width:%.2f%%"></span>' % (cls, v / seg_total * 100) for _, v, cls in segs
    )
    s += '<div class="stacklab">%s</div>' % "".join(
        '<span><span class="swatch %s"></span>%s %s</span>' % (cls, _h(name), _h(_fmt_num(v)))
        for name, v, cls in segs
    )
    cache_rows = []
    for m in (led.get("by_model") or []):
        r = _num_f(m.get("cache_hit_rate"))
        cache_rows.append([_h(m.get("model")), "%.2f%%" % (r * 100), _bar(r * 100)])
    s += (
        _table(["模型", "缓存命中率", ""], cache_rows)
        if cache_rows
        else "<div class='mut'>暂无模型数据</div>"
    )

    # 4. 会话成本分布
    s += "<h3>会话成本分布</h3>"
    sess = led.get("session_costs") or []
    if not sess:
        s += "<div class='mut'>暂无会话成本数据</div>"
    else:
        speak = max([0.0] + [_num_f(x.get("cost_usd")) for x in sess]) or 1.0
        for x in sess:
            s += '<div class="row"><span class="lbl">%s</span>%s<span class="mut">%s</span></div>' % (
                _h(str(x.get("session_id") or "")[:8]),
                _bar(_num_f(x.get("cost_usd")) / speak * 100),
                _h(_fmt_usd(x.get("cost_usd"))),
            )

    # 5. 定价
    s += "<h3>定价</h3>"
    s += _price_form()
    return s


def _render_spec(spec: Any) -> str:
    if not isinstance(spec, dict):
        return _h(spec)
    out = []
    if spec.get("title"):
        out.append("<h4>%s</h4>" % _h(spec.get("title")))
    kind = str(spec.get("type") or "")
    if kind == "table":
        cols = spec.get("columns") or []
        rows = [[_h(c) for c in (r or [])] for r in (spec.get("rows") or [])]
        out.append(_table([_h(c) for c in cols], rows))
    elif kind == "bars":
        items = [it for it in (spec.get("items") or []) if isinstance(it, dict)]
        mx = max([1.0] + [_num_f(it.get("value")) for it in items])
        for it in items:
            v = _num_f(it.get("value"))
            out.append(
                '<div class="row"><span class="lbl">%s</span>%s<span class="mut">%s</span></div>'
                % (_h(it.get("label")), _bar(v / mx * 100), _h(_fmt_num(v)))
            )
    elif kind == "cards":
        out.append(_cards([(c.get("title"), c.get("value")) for c in (spec.get("cards") or []) if isinstance(c, dict)]))
    elif kind == "text":
        out.append("<pre>%s</pre>" % _h(spec.get("body")))
    else:
        out.append("<pre>%s</pre>" % _h(json.dumps(spec, ensure_ascii=False)[:2000]))
    return "".join(out)


_CONSOLE_CSS = """
body{margin:0;padding:10px 14px;font:13px/1.5 -apple-system,'Segoe UI','Noto Sans SC',sans-serif;color:#1f2328;background:transparent}
@media (prefers-color-scheme:dark){body{color:#e6edf3}}
h1{font-size:16px;margin:0 0 8px}
h3{font-size:13px;margin:14px 0 6px;font-weight:600}
h4{font-size:12px;margin:10px 0 4px;font-weight:600}
nav{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px}
nav label{padding:3px 10px;border:1px solid rgba(128,128,128,.4);border-radius:6px;cursor:pointer;font-size:12px}
input.tab{display:none}
section{display:none}
.cards{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px}
.card{min-width:110px;padding:6px 10px;border:1px solid rgba(128,128,128,.3);border-radius:8px}
.cl{font-size:11px;opacity:.7}.cv{font-size:16px;font-weight:600}
table{width:100%;border-collapse:collapse;margin-bottom:10px;font-size:12px}
th{text-align:left;padding:3px 6px;border-bottom:1px solid rgba(128,128,128,.35);opacity:.8}
td{padding:3px 6px;border-bottom:1px solid rgba(128,128,128,.15);vertical-align:top}
pre{margin:0;white-space:pre-wrap;word-break:break-word;font:11px/1.45 ui-monospace,monospace}
.row{display:flex;gap:8px;align-items:center;margin-bottom:4px}
.lbl{min-width:90px;font-size:12px}
.bar{flex:1;height:8px;border-radius:4px;background:rgba(128,128,128,.25);overflow:hidden}
.bar>span{display:block;height:100%;background:#38bdf8}
.mut{opacity:.65;font-size:11px}
.msg{border-bottom:1px solid rgba(128,128,128,.15);padding:4px 0}
.card{border-radius:10px}
.minictx{margin-bottom:10px}
.big{font-size:28px;font-weight:700;line-height:1.2;margin:2px 0 6px}
.stack{display:flex;height:14px;border-radius:7px;overflow:hidden;margin:6px 0 3px}
.stack>span{display:block;height:100%}
.seg1{background:#38bdf8}.seg2{background:#f59e0b}.seg3{background:#a78bfa}.seg4{background:#34d399}
.swatch{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:3px;vertical-align:middle}
.stacklab{display:flex;gap:12px;flex-wrap:wrap;font-size:11px;opacity:.75;margin-bottom:8px}
.chart{display:flex;align-items:flex-end;gap:4px;height:110px;padding:6px 2px 0;border-bottom:1px solid rgba(128,128,128,.3);margin-bottom:6px}
.cbarwrap{flex:1;min-width:0;display:flex;flex-direction:column;justify-content:flex-end;align-items:center}
.cbar{width:100%;min-height:2px;border-radius:3px 3px 0 0;background:linear-gradient(180deg,#38bdf8,#2563eb)}
.clab{font-size:9px;opacity:.65;text-align:center;line-height:1.3;margin-top:3px}
.pinput{width:78px;padding:2px 4px;border:1px solid rgba(128,128,128,.4);border-radius:6px;font-size:11px;background:transparent;color:inherit}
.pbtn{padding:2px 10px;border:1px solid rgba(80,140,255,.55);border-radius:6px;background:rgba(80,140,255,.18);cursor:pointer;font-size:11px;color:inherit}
.warn{color:#e11d48;font-size:11px;margin-top:2px}
"""


def _console_html(ctx: dict, led: dict, tl: dict, insp: list, gen: dict) -> str:
    # --- tab 0: cost (dsh Cost page layout; context folded in as a mini card)
    s_cost = _cost_tab(ctx, led)

    # --- tab 1: timeline (goals + team boards)
    goals = (tl.get("goals") or []) if isinstance(tl, dict) else []
    boards = (tl.get("boards") or []) if isinstance(tl, dict) else []
    s2 = "<h3>目标（goal + ralph）</h3>"
    if not goals:
        s2 += "<div class='mut'>暂无目标</div>"
    for g in goals:
        mx = _num_f(g.get("max_rounds")) or 1.0
        pct = _num_f(g.get("round")) / mx * 100
        s2 += "<div class='row'><strong>%s</strong><span class='mut'>[%s] round %s/%s</span></div>%s" % (
            _h(g.get("title") or g.get("id")),
            _h(g.get("status")),
            _h(int(_num_f(g.get("round")))),
            _h(int(_num_f(g.get("max_rounds")))),
            _bar(pct),
        )
        s2 += "<div class='mut'>判据：%s</div>" % _h(g.get("success_criteria") or "")
        for n in (g.get("notes") or [])[-2:]:
            s2 += "<div class='mut'>%s</div>" % _h(n)
    s2 += "<h3>共享任务板（team_task_*）</h3>"
    if not boards:
        s2 += "<div class='mut'>暂无任务板</div>"
    for b in boards:
        total = _num_f(b.get("total")) or 1.0
        s2 += "<div class='row'><strong>%s</strong><span class='mut'>%s/%s</span></div>%s" % (
            _h(b.get("board")),
            _h(int(_num_f(b.get("completed")))),
            _h(int(_num_f(b.get("total")))),
            _bar(_num_f(b.get("completed")) / total * 100),
        )
        for task in b.get("tasks") or []:
            s2 += "<div class='row'><span class='mut'>%s</span><span>%s</span><span class='mut'>[%s]</span>%s%s</div>" % (
                _h(task.get("id")),
                _h(task.get("subject")),
                _h(task.get("status")),
                ("<span class='mut'>owner=%s</span>" % _h(task.get("owner"))) if task.get("owner") else "",
                ("<span class='mut'>blocked_by=%s</span>" % _h(",".join(task.get("blocked_by") or [])))
                if task.get("blocked_by")
                else "",
            )

    # --- tab 3: session inspector
    s3 = ""
    if not insp:
        s3 = "<div class='mut'>暂无会话</div>"
    for block in insp:
        msgs = block.get("messages") or []
        s3 += "<h3>%s <span class='mut'>共 %s 条 · %s</span></h3>" % (
            _h(block.get("session_id") or ""),
            _h(block.get("total") or len(msgs)),
            _h(_fmt_num(len(msgs)) + " 条已载"),
        )
        for m in msgs:
            label = "#%s %s%s%s · %s" % (
                _h(m.get("index")),
                _h(m.get("role")),
                (" · " + _h(m.get("tool_name"))) if m.get("tool_name") else "",
                (" · %s tok" % _h(m.get("tokens"))) if m.get("tokens") else "",
                _h(_fmt_ts(m.get("ts"))),
            )
            s3 += "<div class='msg'><div class='mut'>%s</div><pre>%s</pre></div>" % (label, _h(m.get("content") or ""))

    # --- tab 4: genui
    s4 = ""
    specs = (gen.get("specs") or []) if isinstance(gen, dict) else []
    if not specs:
        s4 = "<div class='mut'>暂无 GenUI 规格。让 agent 调 genui_emit 生成一个。</div>"
    for rec in specs:
        s4 += "<div class='msg'><div class='mut'>%s · %s</div>%s</div>" % (
            _h(rec.get("ts") or ""),
            _h(rec.get("id") or ""),
            _render_spec(rec.get("spec")),
        )

    tabs = [
        ("成本", s_cost),
        ("时间线", s2),
        ("会话检查器", s3),
        ("GenUI", s4),
    ]
    radios = "".join(
        '<input class="tab" type="radio" name="tab" id="t%d"%s>' % (i, " checked" if i == 0 else "")
        for i in range(len(tabs))
    )
    labels = "".join('<label for="t%d">%s</label>' % (i, _h(label)) for i, (label, _) in enumerate(tabs))
    sections = "".join('<section id="s%d">%s</section>' % (i, body) for i, (_, body) in enumerate(tabs))
    css = _CONSOLE_CSS + "".join(
        "#t%d:checked~#s%d{display:block}#t%d:checked~nav label[for='t%d']{background:rgba(80,140,255,.18);border-color:rgba(80,140,255,.55)}"
        % (i, i, i, i)
        for i in range(len(tabs))
    )
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<title>Pandora 控制台</title><style>%s</style></head><body>"
        "<h1>Pandora 控制台</h1>%s<nav>%s</nav>%s</body></html>" % (css, radios, labels, sections)
    )


@router.get("/console")
def console() -> dict:
    """The Pandora console as one self-contained HTML document (sandboxed iframe page)."""
    ctx = context()
    led = ledger(days=30, limit=50)
    tl = timeline()
    insp = []
    for s in (ctx.get("sessions") or [])[:3]:
        sid = s.get("session_id") or ""
        if sid:
            insp.append(inspector(session_id=sid, limit=80))
    gen = genui(limit=20)
    try:
        return {"ok": True, "html": _console_html(ctx, led, tl, insp, gen)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
