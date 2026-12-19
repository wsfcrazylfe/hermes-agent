"""Pandora UI plugin — Python half.

Registers the ``genui_emit`` tool: the agent emits a structured UI spec (A2UI-style
subset), appended to ``$HERMES_HOME/genui/specs.jsonl``. The Pandora console page
(desktop/plugin.js, backed by dashboard/plugin_api.py) fetches the latest specs and
renders them as interactive blocks (table / bars / cards / text) inside the chat UI.

Spec shape (``spec`` argument):
    {"type": "table", "title": "...", "columns": ["a", "b"], "rows": [["1", "2"], ...]}
    {"type": "bars",  "title": "...", "items": [{"label": "...", "value": 3}, ...]}
    {"type": "cards", "title": "...", "cards": [{"title": "...", "value": "...", "hint": "..."}]}
    {"type": "text",  "title": "...", "body": "..."}
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOCK = threading.Lock()
_MAX_RECORDS = 500
_SPEC_TYPES = ("table", "bars", "cards", "text")


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        return Path(get_hermes_home())
    except Exception:
        pass
    raw = os.environ.get("HERMES_HOME")
    return Path(raw) if raw else (Path.home() / ".hermes")


def _specs_path() -> Path:
    return _hermes_home() / "genui" / "specs.jsonl"


def _validate(spec: Any) -> str | None:
    if not isinstance(spec, dict):
        return "spec must be a JSON object"
    kind = str(spec.get("type") or "").strip().lower()
    if kind not in _SPEC_TYPES:
        return f"spec.type must be one of {', '.join(_SPEC_TYPES)}"
    if kind == "table":
        columns = spec.get("columns")
        rows = spec.get("rows")
        if not isinstance(columns, list) or not columns:
            return "table spec needs a non-empty columns array"
        if not isinstance(rows, list):
            return "table spec needs a rows array"
    if kind == "bars" and not isinstance(spec.get("items"), list):
        return "bars spec needs an items array"
    if kind == "cards" and not isinstance(spec.get("cards"), list):
        return "cards spec needs a cards array"
    if kind == "text" and not isinstance(spec.get("body"), str):
        return "text spec needs a body string"
    return None


def genui_emit(args: dict, **kwargs: Any) -> str:
    """Append one genui spec and return its record id."""
    args = args or {}
    spec = args.get("spec")
    if spec is None and args.get("type"):
        spec = {k: v for k, v in args.items() if k not in ("session_id",)}
    problem = _validate(spec)
    if problem:
        return json.dumps({"error": problem, "code": "GENUI_INVALID_SPEC"}, ensure_ascii=False)
    record = {
        "id": f"genui-{int(time.time() * 1000)}-{os.getpid()}",
        "ts": datetime.now(timezone.utc).isoformat(),
        "session_id": str(kwargs.get("session_id") or args.get("session_id") or ""),
        "spec": spec,
    }
    path = _specs_path()
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            lines = path.read_bytes().splitlines() if path.exists() else []
            if len(lines) >= _MAX_RECORDS:
                keep = lines[-(_MAX_RECORDS - 1):]
                path.write_bytes(b"\n".join(keep) + b"\n")
        except OSError:
            pass
        with open(path, "ab") as handle:
            handle.write(line)
    return json.dumps({"ok": True, "id": record["id"], "type": spec.get("type"), "title": spec.get("title", ""),
                       "rendered": "inline"}, ensure_ascii=False)


SCHEMA = {
    "name": "genui_emit",
    "description": (
        "Emit a structured UI block rendered as a real widget: type=table (title, columns[], rows[][]), "
        "type=bars (title, items[{label,value,ask?}]), type=cards (title, cards[{title,value,hint?,ask?}]) "
        "or type=text (title, body). Optional ask = a short follow-up question the user can send with one "
        "click on that item. Use it when a comparison table, ranked numbers or a small dashboard says more "
        "than prose. After a successful call, put the returned directive paragraph on its own line in "
        "your reply so the widget renders inline in the chat."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "spec": {
                "type": "object",
                "description": "The UI spec: {type, title, ...} — see the tool description for each type's fields.",
            }
        },
        "required": ["spec"],
    },
}

GENUI_POLICY = (
    "genui_emit is available (pandora_ui toolset): emit a structured UI block "
    "(table/bars/cards/text) when numbers or comparisons deserve a widget. The widget renders "
    "inline in the chat at the tool call itself — do not repeat it in prose or emit any marker. "
    "Skip it for simple answers (plain text is faster); use it only when a table, ranking or "
    "small dashboard beats prose. Give cards or bar items an optional ask (a short follow-up "
    "question); clicking it sends that question as a user turn, like dsh's A2UI answer loop."
)


def register(ctx) -> None:
    ctx.register_tool(name="genui_emit", toolset="pandora_ui", schema=SCHEMA, handler=genui_emit)
    try:
        ctx.register_system_prompt_section("pandora-ui.policy", GENUI_POLICY)
    except Exception:
        pass
