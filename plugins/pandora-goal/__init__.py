"""Pandora goal + ralph loop for Hermes — dsh-tool-goal / dsh-tool-ralph ported.

A goal is a durable object for the conversation: title, success criteria, round budget,
status, notes. ``goal_set`` opens one (superseding an older active goal),
``goal_update`` closes or annotates it, ``goal_get`` / ``goal_list`` read it.

``ralph_round`` is the autonomous-iteration primitive: the agent does one round of work,
then calls ``ralph_round`` for the verdict — ``continue`` (round N of M) while budget
remains, or ``stop`` once the budget is spent (the agent must then report what remains
unmet instead of looping forever). The success criteria ride along in every response so
each round re-checks them.

Scheduling and background jobs are already first-class in Hermes (``cronjob_manage`` and
terminal background processes), so this plugin only owns goal + ralph.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_THREAD_LOCK = threading.RLock()
_STATUSES = ("active", "done", "abandoned")
_DEFAULT_MAX_ROUNDS = 8
_MAX_MAX_ROUNDS = 50


class GoalError(Exception):
    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        return Path(get_hermes_home())
    except Exception:
        pass
    raw = os.environ.get("HERMES_HOME")
    return Path(raw) if raw else (Path.home() / ".hermes")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _keys(kwargs: dict) -> list[str]:
    keys: list[str] = []
    for field in ("conversation_id", "session_id"):
        value = str(kwargs.get(field) or "").strip()
        if value and value not in keys:
            keys.append(value)
    return keys or ["default"]


def _state_path(kwargs: dict) -> Path:
    key = _keys(kwargs)[0]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", key)[:64] or "default"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
    return _hermes_home() / "goals" / f"{safe}-{digest}.json"


def _load(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"nextGoalNumber": 1, "goals": []}
    try:
        state = json.loads(raw)
    except ValueError as exc:
        raise GoalError(f"goal state file is corrupt: {exc}", "GOAL_STORAGE_CORRUPT") from exc
    if not isinstance(state, dict):
        raise GoalError("goal state file is corrupt", "GOAL_STORAGE_CORRUPT")
    state.setdefault("nextGoalNumber", 1)
    state.setdefault("goals", [])
    return state


def _save(path: Path, state: dict) -> None:
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


@contextlib.contextmanager
def _txn(path: Path, *, write: bool = True):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    with _THREAD_LOCK:
        with open(lock_path, "a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                state = _load(path)
                yield state
                if write:
                    _save(path, state)
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _err(exc: GoalError) -> str:
    return json.dumps({"error": exc.message, "code": exc.code}, ensure_ascii=False)


def _active_goal(state: dict) -> dict | None:
    for goal in reversed(state["goals"]):
        if goal.get("status") == "active":
            return goal
    return None


def _view(goal: dict) -> dict:
    return {
        "id": goal.get("id"),
        "title": goal.get("title"),
        "success_criteria": goal.get("success_criteria"),
        "status": goal.get("status"),
        "round": goal.get("round", 0),
        "max_rounds": goal.get("max_rounds", _DEFAULT_MAX_ROUNDS),
        "notes": goal.get("notes", []),
        "created_at": goal.get("created_at"),
        "updated_at": goal.get("updated_at"),
    }


def _require_text(value: Any, field: str, max_len: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GoalError(f"{field} is required and must be a non-empty string", "GOAL_INVALID_ARGUMENT")
    text = value.strip()
    if len(text) > max_len:
        raise GoalError(f"{field} must be at most {max_len} characters", "GOAL_INVALID_ARGUMENT")
    return text


# ── tools ───────────────────────────────────────────────────────────────────

def goal_set(args: dict, **kwargs: Any) -> str:
    try:
        title = _require_text(args.get("title"), "title", 200)
        criteria = _require_text(args.get("success_criteria"), "success_criteria", 4000)
        max_rounds = args.get("max_rounds")
        if max_rounds is None:
            max_rounds = _DEFAULT_MAX_ROUNDS
        try:
            max_rounds = int(max_rounds)
        except (TypeError, ValueError) as exc:
            raise GoalError("max_rounds must be an integer", "GOAL_INVALID_ARGUMENT") from exc
        if not (1 <= max_rounds <= _MAX_MAX_ROUNDS):
            raise GoalError(f"max_rounds must be between 1 and {_MAX_MAX_ROUNDS}", "GOAL_INVALID_ARGUMENT")
        path = _state_path(kwargs)
        with _txn(path) as state:
            now = _now()
            for previous in state["goals"]:
                if previous.get("status") == "active":
                    previous["status"] = "abandoned"
                    previous.setdefault("notes", []).append(f"[{now}] superseded by new goal")
                    previous["updated_at"] = now
            goal = {
                "id": f"goal-{state['nextGoalNumber']}",
                "title": title,
                "success_criteria": criteria,
                "status": "active",
                "round": 0,
                "max_rounds": max_rounds,
                "notes": [],
                "created_at": now,
                "updated_at": now,
            }
            state["nextGoalNumber"] += 1
            state["goals"].append(goal)
            return json.dumps(_view(goal), ensure_ascii=False)
    except GoalError as exc:
        return _err(exc)


def goal_get(args: dict | None = None, **kwargs: Any) -> str:
    try:
        with _txn(_state_path(kwargs), write=False) as state:
            goal = _active_goal(state)
            if goal is None:
                return json.dumps({"goal": None, "note": "no active goal for this conversation"}, ensure_ascii=False)
            return json.dumps(_view(goal), ensure_ascii=False)
    except GoalError as exc:
        return _err(exc)


def goal_list(args: dict | None = None, **kwargs: Any) -> str:
    try:
        with _txn(_state_path(kwargs), write=False) as state:
            goals = [_view(g) for g in state["goals"]]
            return json.dumps({"goals": goals, "total": len(goals)}, ensure_ascii=False)
    except GoalError as exc:
        return _err(exc)


def goal_update(args: dict, **kwargs: Any) -> str:
    try:
        status = args.get("status")
        if status is not None:
            status = str(status).strip().lower()
            if status not in _STATUSES:
                raise GoalError(f"status must be one of {', '.join(_STATUSES)}", "GOAL_INVALID_ARGUMENT")
        note = args.get("note")
        if note is not None and not isinstance(note, str):
            raise GoalError("note must be a string", "GOAL_INVALID_ARGUMENT")
        if status is None and note is None:
            raise GoalError("goal_update needs status and/or note", "GOAL_INVALID_ARGUMENT")
        path = _state_path(kwargs)
        with _txn(path) as state:
            goal = _active_goal(state)
            if goal is None:
                raise GoalError("no active goal for this conversation", "GOAL_NOT_FOUND")
            now = _now()
            if status is not None:
                goal["status"] = status
            if note:
                goal.setdefault("notes", []).append(f"[{now}] {note.strip()[:1000]}")
            goal["updated_at"] = now
            return json.dumps(_view(goal), ensure_ascii=False)
    except GoalError as exc:
        return _err(exc)


def ralph_round(args: dict | None = None, **kwargs: Any) -> str:
    """Advance the ralph loop by one round; returns continue or stop."""
    args = args or {}
    try:
        note = args.get("note")
        if note is not None and not isinstance(note, str):
            raise GoalError("note must be a string", "GOAL_INVALID_ARGUMENT")
        path = _state_path(kwargs)
        with _txn(path) as state:
            goal = _active_goal(state)
            if goal is None:
                raise GoalError("no active goal for this conversation; call goal_set first", "GOAL_NOT_FOUND")
            now = _now()
            if note:
                goal.setdefault("notes", []).append(f"[{now}] {note.strip()[:1000]}")
            spent = int(goal.get("round", 0))
            budget = int(goal.get("max_rounds", _DEFAULT_MAX_ROUNDS))
            if spent >= budget:
                goal["updated_at"] = now
                return json.dumps({
                    "action": "stop",
                    "reason": "max_rounds_reached",
                    "round": spent,
                    "max_rounds": budget,
                    "success_criteria": goal.get("success_criteria"),
                    "instruction": (
                        "The round budget is spent. Stop iterating: verify the success criteria one "
                        "last time, summarise what is done and what is still unmet, and call "
                        "goal_update(status='done') only if the criteria are actually met; otherwise "
                        "leave the goal active and report the gap."
                    ),
                }, ensure_ascii=False)
            goal["round"] = spent + 1
            goal["updated_at"] = now
            return json.dumps({
                "action": "continue",
                "round": goal["round"],
                "max_rounds": budget,
                "success_criteria": goal.get("success_criteria"),
                "instruction": (
                    "Do the next round of work toward the success criteria, then call ralph_round "
                    "again (with a one-line note of what this round did). If the criteria are met, "
                    "call goal_update(status='done') instead of another round."
                ),
            }, ensure_ascii=False)
    except GoalError as exc:
        return _err(exc)


SCHEMAS = {
    "goal_set": {
        "name": "goal_set",
        "description": (
            "Open a durable goal for this conversation (title + success criteria + round budget). "
            "Supersedes an older active goal. Pair with ralph_round for autonomous iteration."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short goal title (<= 200 chars)."},
                "success_criteria": {"type": "string", "description": "How the agent knows the goal is done."},
                "max_rounds": {"type": "integer", "description": f"Ralph round budget (1-{_MAX_MAX_ROUNDS}, default {_DEFAULT_MAX_ROUNDS})."},
            },
            "required": ["title", "success_criteria"],
        },
    },
    "goal_get": {
        "name": "goal_get",
        "description": "Read the active goal of this conversation (title, success criteria, round, notes).",
        "parameters": {"type": "object", "properties": {}},
    },
    "goal_list": {
        "name": "goal_list",
        "description": "List every goal recorded for this conversation.",
        "parameters": {"type": "object", "properties": {}},
    },
    "goal_update": {
        "name": "goal_update",
        "description": "Update the active goal: set status (active/done/abandoned) and/or append a note.",
        "parameters": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["active", "done", "abandoned"]},
                "note": {"type": "string", "description": "Progress note appended to the goal."},
            },
        },
    },
    "ralph_round": {
        "name": "ralph_round",
        "description": (
            "Ralph loop: call after each round of work to get the verdict — continue with the next "
            "round (N of M) or stop once the round budget is spent."
        ),
        "parameters": {
            "type": "object",
            "properties": {"note": {"type": "string", "description": "One-line summary of this round."}},
        },
    },
}

HANDLERS = {
    "goal_set": goal_set,
    "goal_get": goal_get,
    "goal_list": goal_list,
    "goal_update": goal_update,
    "ralph_round": ralph_round,
}

GOAL_POLICY = (
    "Goal tools are available (pandora_goal toolset): goal_set opens a durable goal with its "
    "success criteria and round budget, goal_get/goal_list read it, goal_update closes it "
    "(done/abandoned) or appends a note, and ralph_round drives the autonomous iteration loop "
    "(continue round N of M, or stop when the budget is spent). For scheduled or background "
    "work use Hermes' own cronjob_manage and terminal background jobs."
)


def register(ctx) -> None:
    for name, schema in SCHEMAS.items():
        ctx.register_tool(name=name, toolset="pandora_goal", schema=schema, handler=HANDLERS[name])
    try:
        ctx.register_system_prompt_section("pandora-goal.policy", GOAL_POLICY)
    except Exception:
        pass
