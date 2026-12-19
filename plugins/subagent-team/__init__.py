"""Subagent team control for Hermes Agent: wait_agent + shared team task board.

Ported from dsh-tool-subagent-control (wait_agent) and dsh-tool-agent-team
(team_task_create / team_task_list / team_task_get / team_task_update) onto
Hermes' in-process plugin surface.  Companion to the built-in delegate_task
control actions (list / steer / stop / continue).

Design notes
- The task board is keyed by the caller's compression-stable ``conversation_id``
  (a delegated child reports its parent's, stamped at spawn), so the lead and
  every descendant share one board.  State lives at
  ``$HERMES_HOME/team_tasks/<key>.json`` with a process lock + flock + atomic
  replace.
- Caller identity: a live subagent is named by its ``subagent_id``; the root
  conversation is ``"lead"``.  Only the lead may reassign tasks.
- ``wait_agent`` returns immediately when new input is pending for this
  session: an async-delegation completion event already queued for it, or one
  of its running subagents having finished since the wait started.  Pending
  input is delivered to the model after the current turn finishes (same
  contract as dsh: ``timedOut: false`` means input is pending).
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
from pathlib import Path

DEFAULT_WAIT_TIMEOUT_MS = 30_000
MIN_WAIT_TIMEOUT_MS = 10_000
MAX_WAIT_TIMEOUT_MS = 3_600_000
POLL_INTERVAL_S = 0.25

MAX_TASKS = 200
MAX_SUBJECT_LEN = 200
MAX_DESCRIPTION_LEN = 16_384
TASK_STATUSES = ("pending", "in_progress", "completed", "deleted")
TASK_ACTIONS = ("claim", "release", "edit", "set_dependencies", "complete", "reopen", "reassign", "delete")
LEAD_NAME = "lead"

_THREAD_LOCK = threading.RLock()
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class TeamError(Exception):
    def __init__(self, message: str, code: str = "TEAM_INVALID_ARGUMENT") -> None:
        super().__init__(message)
        self.code = code


def _ok(payload) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _error(message: str, code: str) -> str:
    return json.dumps({"error": str(message)[:2000], "code": code}, ensure_ascii=False)


# ── board storage ───────────────────────────────────────────────────────────
def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        return Path(get_hermes_home())
    except Exception:
        pass
    raw = os.environ.get("HERMES_HOME")
    return Path(raw) if raw else (Path.home() / ".hermes")


def _board_keys(kwargs: dict) -> list[str]:
    keys: list[str] = []
    for field in ("conversation_id", "session_id"):
        value = str(kwargs.get(field) or "").strip()
        if value and value not in keys:
            keys.append(value)
    return keys or ["default"]


def _board_path(kwargs: dict) -> Path:
    # The conversation root is shared by every agent in the tree (children
    # report their parent's conversation_id), so key the board by it.  When
    # the root rotated past compression, the raw session_id still belongs to
    # the same tree, hence the fallback key list.
    key = _board_keys(kwargs)[0]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", key)[:64] or "default"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
    return _hermes_home() / "team_tasks" / f"{safe}-{digest}.json"


def _load_board(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"nextTaskNumber": 1, "tasks": []}
    try:
        state = json.loads(raw)
    except ValueError as exc:
        raise TeamError(f"team task board file is corrupt: {exc}", "TEAM_STORAGE_CORRUPT") from exc
    if not isinstance(state, dict):
        raise TeamError("team task board file is corrupt", "TEAM_STORAGE_CORRUPT")
    state.setdefault("nextTaskNumber", 1)
    state.setdefault("tasks", [])
    return state


def _save_board(path: Path, state: dict) -> None:
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


@contextlib.contextmanager
def _board_txn(path: Path, *, write: bool = True):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    with _THREAD_LOCK:
        with open(lock_path, "a+", encoding="utf-8") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            try:
                state = _load_board(path)
                yield state
                if write:
                    _save_board(path, state)
            finally:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


# ── validation / views (semantics copied from dsh-agent-team) ───────────────
def _required_text(value, field: str, max_len: int) -> str:
    if not isinstance(value, str):
        raise TeamError(f"{field} must be a non-empty string")
    text = value.strip()
    if not text:
        raise TeamError(f"{field} must be non-empty")
    if len(text) > max_len:
        raise TeamError(f"{field} exceeds {max_len} characters")
    return text


def _write_scope(value) -> str:
    if not isinstance(value, str):
        raise TeamError("write scope must be a string", "TEAM_INVALID_WRITE_SCOPE")
    normalized = value.replace("\\", "/")
    if normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.rstrip("/")
    segments = normalized.split("/")
    if (
        not normalized
        or normalized.startswith("/")
        or _DRIVE_RE.match(normalized)
        or any(seg in ("", ".", "..") for seg in segments)
    ):
        raise TeamError(f"invalid workspace-relative write scope {json.dumps(value)}", "TEAM_INVALID_WRITE_SCOPE")
    return normalized


def _write_scopes(values) -> list[str]:
    if values is None:
        return []
    if not isinstance(values, list):
        raise TeamError("write_scopes must be a list of strings")
    return [_write_scope(v) for v in values]


def _dependencies(state: dict, values, self_id: str | None = None) -> list[str]:
    if values is None:
        values = []
    if not isinstance(values, list):
        raise TeamError("blocked_by must be a list of task ids")
    by_id = {t["id"]: t for t in state["tasks"]}
    seen: set[str] = set()
    result: list[str] = []
    for raw in values:
        tid = str(raw)
        if self_id is not None and tid == self_id:
            raise TeamError("a team task cannot block itself", "TEAM_TASK_DEPENDENCY_CYCLE")
        if tid in seen:
            raise TeamError(f'duplicate blocker "{tid}"')
        task = by_id.get(tid)
        if task is None or task.get("status") == "deleted":
            raise TeamError(f'blocker task "{tid}" not found', "TEAM_TASK_NOT_FOUND")
        seen.add(tid)
        result.append(tid)
    return result


def _check_no_cycle(state: dict, task_id: str, blockers: list[str]) -> None:
    """Reject a candidate dependency set that would close a cycle.

    Edges point from a task to the tasks blocking it.  A cycle exists iff some
    blocker (transitively) depends on *task_id*.
    """
    by_id = {t["id"]: t for t in state["tasks"]}
    stack = list(blockers)
    visited: set[str] = set()
    while stack:
        cur = stack.pop()
        if cur == task_id:
            raise TeamError(f'dependency cycle through task "{task_id}"', "TEAM_TASK_DEPENDENCY_CYCLE")
        if cur in visited:
            continue
        visited.add(cur)
        task = by_id.get(cur)
        if task:
            stack.extend(task.get("blockedBy") or [])
    return None


def _task_ready(state: dict, task: dict) -> bool:
    by_id = {t["id"]: t for t in state["tasks"]}
    return all((by_id.get(b) or {}).get("status") == "completed" for b in (task.get("blockedBy") or []))


def _scopes_overlap(left: str, right: str) -> bool:
    return left == right or left.startswith(f"{right}/") or right.startswith(f"{left}/")


def _task_view(state: dict, task: dict) -> dict:
    warnings: set[str] = set()
    if task.get("status") in ("pending", "in_progress"):
        for other in state["tasks"]:
            if other["id"] == task["id"] or other.get("status") != "in_progress":
                continue
            if any(
                _scopes_overlap(left, right)
                for left in (task.get("writeScopes") or [])
                for right in (other.get("writeScopes") or [])
            ):
                warnings.add(f"write scopes overlap with {other['id']}")
    view = {
        "id": task["id"],
        "revision": int(task["revision"]),
        "subject": task["subject"],
        "description": task["description"],
        "status": task["status"],
        "blockedBy": list(task.get("blockedBy") or []),
        "writeScopes": list(task.get("writeScopes") or []),
        "ready": task.get("status") == "pending" and _task_ready(state, task),
        "writeScopeWarnings": sorted(warnings),
    }
    if task.get("owner"):
        view["owner"] = task["owner"]
    return view


# ── caller identity ─────────────────────────────────────────────────────────
def _caller_identity(kwargs: dict) -> tuple[str, bool]:
    """Return ``(caller_name, is_lead)`` for this tool call.

    A live delegated child is matched by its agent's session_id against the
    subagent registry; anything else is the root conversation, named "lead".
    """
    session_id = str(kwargs.get("session_id") or "")
    if session_id:
        try:
            from agent.subagents import registry as sub_reg  # type: ignore

            with sub_reg._active_subagents_lock:  # noqa: SLF001 - in-process plugin
                records = list(sub_reg._active_subagents.values())
            for record in records:
                agent = record.get("agent")
                if agent is not None and getattr(agent, "session_id", None) == session_id:
                    return str(record.get("subagent_id") or "subagent"), False
        except Exception:
            pass
    return LEAD_NAME, True


def _resolve_assignee(value, kwargs: dict) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TeamError("owner must be a non-empty agent name")
    name = value.strip()
    if name == LEAD_NAME:
        return name
    live: set[str] = set()
    try:
        from agent.subagents import registry as sub_reg  # type: ignore

        with sub_reg._active_subagents_lock:  # noqa: SLF001
            live.update(str(k) for k in sub_reg._active_subagents.keys())
        with sub_reg._active_subagents_lock:  # noqa: SLF001
            live.update(str(k) for k in sub_reg._recent_subagents.keys())
    except Exception:
        pass
    if live and name not in live:
        raise TeamError(f'unknown agent name "{name}"')
    return name


# ── tools: shared task board ────────────────────────────────────────────────
def team_task_create(args: dict, **kwargs) -> str:
    try:
        subject = _required_text(args.get("subject"), "subject", MAX_SUBJECT_LEN)
        description = _required_text(args.get("description"), "description", MAX_DESCRIPTION_LEN)
        path = _board_path(kwargs)
        with _board_txn(path) as state:
            blocked_by = _dependencies(state, args.get("blocked_by"))
            write_scopes = _write_scopes(args.get("write_scopes"))
            active = sum(1 for t in state["tasks"] if t.get("status") != "deleted")
            if active >= MAX_TASKS:
                raise TeamError(f"Team task limit {MAX_TASKS} reached", "TEAM_TASK_LIMIT")
            number = int(state.get("nextTaskNumber") or 1)
            task = {
                "id": f"task-{number}",
                "revision": 1,
                "subject": subject,
                "description": description,
                "status": "pending",
                "owner": None,
                "blockedBy": blocked_by,
                "writeScopes": write_scopes,
            }
            state["nextTaskNumber"] = number + 1
            state["tasks"].append(task)
            return _ok(_task_view(state, task))
    except TeamError as exc:
        return _error(str(exc), exc.code)
    except Exception as exc:  # noqa: BLE001
        return _error(f"team_task_create failed: {exc}", "TEAM_INTERNAL")


def team_task_list(args: dict, **kwargs) -> str:
    try:
        status = args.get("status")
        if status is not None and status not in ("pending", "in_progress", "completed"):
            raise TeamError("status must be one of pending, in_progress, completed")
        owner = args.get("owner")
        unowned = args.get("unowned")
        if owner is not None and unowned is not None:
            raise TeamError("owner and unowned filters cannot be combined")
        if owner is not None and not isinstance(owner, str):
            raise TeamError("owner must be a string")
        ready = args.get("ready")
        cursor = args.get("cursor", 0)
        limit = args.get("limit", 50)
        if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0:
            raise TeamError("cursor must be a non-negative integer")
        if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 100):
            raise TeamError("limit must be an integer from 1 through 100")
        path = _board_path(kwargs)
        with _board_txn(path, write=False) as state:
            views = []
            for task in state["tasks"]:
                if task.get("status") == "deleted":
                    continue
                view = _task_view(state, task)
                if status is not None and task.get("status") != status:
                    continue
                if owner is not None and view.get("owner") != owner:
                    continue
                if unowned is not None and (view.get("owner") is None) != bool(unowned):
                    continue
                if ready is not None and bool(view["ready"]) != bool(ready):
                    continue
                views.append(view)
            page = views[cursor : cursor + limit]
            payload: dict = {"tasks": page}
            if cursor + limit < len(views):
                payload["nextCursor"] = cursor + limit
            return _ok(payload)
    except TeamError as exc:
        return _error(str(exc), exc.code)
    except Exception as exc:  # noqa: BLE001
        return _error(f"team_task_list failed: {exc}", "TEAM_INTERNAL")


def team_task_get(args: dict, **kwargs) -> str:
    try:
        task_id = args.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise TeamError("task_id is required")
        path = _board_path(kwargs)
        with _board_txn(path, write=False) as state:
            task = next((t for t in state["tasks"] if t["id"] == task_id), None)
            if task is None:
                raise TeamError(f'team task "{task_id}" not found', "TEAM_TASK_NOT_FOUND")
            return _ok(_task_view(state, task))
    except TeamError as exc:
        return _error(str(exc), exc.code)
    except Exception as exc:  # noqa: BLE001
        return _error(f"team_task_get failed: {exc}", "TEAM_INTERNAL")


def team_task_update(args: dict, **kwargs) -> str:
    try:
        task_id = args.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise TeamError("task_id is required")
        expected = args.get("expected_revision")
        if isinstance(expected, bool) or not isinstance(expected, int):
            raise TeamError("expected_revision is required and must be an integer")
        action = args.get("action")
        if action not in TASK_ACTIONS:
            raise TeamError(f"unsupported task action {action!r}")
        caller, is_lead = _caller_identity(kwargs)
        path = _board_path(kwargs)
        with _board_txn(path) as state:
            task = next((t for t in state["tasks"] if t["id"] == task_id), None)
            if task is None:
                raise TeamError(f'team task "{task_id}" not found', "TEAM_TASK_NOT_FOUND")
            if int(task["revision"]) != expected:
                raise TeamError(
                    f'stale team task "{task_id}" revision {expected}; current revision is {task["revision"]}',
                    "TEAM_TASK_STALE_REVISION",
                )
            if task.get("status") == "deleted":
                raise TeamError(f'team task "{task_id}" is deleted', "TEAM_TASK_DELETED")
            is_owner = task.get("owner") == caller

            def authorize_owner() -> None:
                if not is_lead and not is_owner:
                    raise TeamError("task mutation requires its owner or Team Lead", "TEAM_TASK_UNAUTHORIZED")

            next_task = dict(task)
            next_task["blockedBy"] = list(task.get("blockedBy") or [])
            next_task["writeScopes"] = list(task.get("writeScopes") or [])

            if action == "claim":
                if task.get("owner") not in (None, caller):
                    raise TeamError(f'team task "{task_id}" is owned by another member', "TEAM_TASK_ALREADY_CLAIMED")
                if task.get("status") != "pending":
                    raise TeamError(f'team task "{task_id}" is {task.get("status")}; claim requires pending', "TEAM_TASK_BLOCKED")
                if not _task_ready(state, task):
                    raise TeamError(
                        f'team task "{task_id}" has unfinished dependencies; complete them before claiming',
                        "TEAM_TASK_BLOCKED",
                    )
                next_task["status"] = "in_progress"
                next_task["owner"] = caller
            elif action == "release":
                authorize_owner()
                if task.get("status") != "in_progress":
                    raise TeamError("only an in-progress task can be released", "TEAM_TASK_INVALID_TRANSITION")
                next_task["status"] = "pending"
                next_task["owner"] = None
            elif action == "edit":
                authorize_owner()
                if args.get("subject") is None and args.get("description") is None and args.get("write_scopes") is None:
                    raise TeamError("task edit requires subject, description, or write_scopes")
                if args.get("subject") is not None:
                    next_task["subject"] = _required_text(args["subject"], "subject", MAX_SUBJECT_LEN)
                if args.get("description") is not None:
                    next_task["description"] = _required_text(args["description"], "description", MAX_DESCRIPTION_LEN)
                if args.get("write_scopes") is not None:
                    next_task["writeScopes"] = _write_scopes(args["write_scopes"])
            elif action == "set_dependencies":
                authorize_owner()
                if args.get("blocked_by") is None:
                    raise TeamError("set_dependencies requires blocked_by")
                blockers = _dependencies(state, args["blocked_by"], self_id=task_id)
                _check_no_cycle(state, task_id, blockers)
                next_task["blockedBy"] = blockers
            elif action == "complete":
                authorize_owner()
                if task.get("status") != "in_progress":
                    raise TeamError("only an in-progress task can complete", "TEAM_TASK_INVALID_TRANSITION")
                next_task["status"] = "completed"
            elif action == "reopen":
                authorize_owner()
                if task.get("status") != "completed":
                    raise TeamError("only a completed task can reopen", "TEAM_TASK_INVALID_TRANSITION")
                next_task["status"] = "pending"
                next_task["owner"] = None
            elif action == "reassign":
                if not is_lead:
                    raise TeamError("only the Team Lead can reassign tasks", "TEAM_LEAD_REQUIRED")
                if task.get("status") not in ("pending", "in_progress"):
                    raise TeamError("only a pending or in-progress task can be reassigned", "TEAM_TASK_INVALID_TRANSITION")
                if args.get("owner") is None:
                    next_task["status"] = "pending"
                    next_task["owner"] = None
                else:
                    if not _task_ready(state, task):
                        raise TeamError(f'team task "{task_id}" is blocked', "TEAM_TASK_BLOCKED")
                    next_task["owner"] = _resolve_assignee(args["owner"], kwargs)
                    next_task["status"] = "in_progress"
            elif action == "delete":
                authorize_owner()
                for other in state["tasks"]:
                    if (
                        other["id"] != task_id
                        and other.get("status") != "deleted"
                        and task_id in (other.get("blockedBy") or [])
                    ):
                        raise TeamError(f'team task "{task_id}" still blocks "{other["id"]}"', "TEAM_TASK_HAS_DEPENDENTS")
                next_task["status"] = "deleted"

            next_task["revision"] = int(task["revision"]) + 1
            index = state["tasks"].index(task)
            state["tasks"][index] = next_task
            return _ok(_task_view(state, next_task))
    except TeamError as exc:
        return _error(str(exc), exc.code)
    except Exception as exc:  # noqa: BLE001
        return _error(f"team_task_update failed: {exc}", "TEAM_INTERNAL")


# ── tool: wait_agent ────────────────────────────────────────────────────────
def _owned_active_ids(session_id: str) -> set[str]:
    if not session_id:
        return set()
    try:
        from agent.subagents import registry as sub_reg  # type: ignore

        with sub_reg._active_subagents_lock:  # noqa: SLF001
            records = list(sub_reg._active_subagents.values())
    except Exception:
        return set()
    out: set[str] = set()
    for record in records:
        sid = record.get("subagent_id")
        if not sid:
            continue
        owners = {str(record.get("owner_agent_session_id") or "")}
        owners |= {str(x) for x in (record.get("ancestor_owner_session_ids") or ())}
        owners.discard("")
        if session_id in owners:
            out.add(str(sid))
    return out


def _pending_completion(session_ids: set[str]) -> bool:
    if not session_ids:
        return False
    try:
        from terminal_backends.process_registry import process_registry  # type: ignore

        queue = getattr(process_registry, "completion_queue", None)
        if queue is None:
            return False
        mutex = getattr(queue, "mutex", None)
        items = getattr(queue, "queue", None)
        if mutex is None or items is None:
            return False
        with mutex:
            snapshot = list(items)
    except Exception:
        return False
    for evt in snapshot:
        if not isinstance(evt, dict):
            continue
        owners = {
            str(evt.get(field) or "")
            for field in ("parent_session_id", "session_key", "origin_session_id", "origin_ui_session_id")
        }
        if owners & session_ids:
            return True
    return False


def _interrupted() -> bool:
    try:
        from tools.context import is_interrupted  # type: ignore

        return bool(is_interrupted())
    except Exception:
        return False


def wait_agent(args: dict, **kwargs) -> str:
    timeout_ms = args.get("timeout_ms", DEFAULT_WAIT_TIMEOUT_MS)
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or not (
        MIN_WAIT_TIMEOUT_MS <= timeout_ms <= MAX_WAIT_TIMEOUT_MS
    ):
        return _error("timeout_ms must be an integer from 10000 through 3600000", "WAIT_INVALID_TIMEOUT")
    session_id = str(kwargs.get("session_id") or "")
    conversation_id = str(kwargs.get("conversation_id") or "")
    session_ids = {sid for sid in (session_id, conversation_id) if sid}
    deadline = time.monotonic() + timeout_ms / 1000.0
    baseline = _owned_active_ids(session_id)
    while True:
        if _pending_completion(session_ids):
            return _ok({"timedOut": False, "reason": "pending_input"})
        current = _owned_active_ids(session_id)
        finished = baseline - current
        if finished:
            return _ok({"timedOut": False, "reason": "subagent_finished", "finished": sorted(finished)})
        if _interrupted():
            return _ok({"timedOut": True, "interrupted": True})
        if time.monotonic() >= deadline:
            return _ok({"timedOut": True})
        time.sleep(POLL_INTERVAL_S)


# ── schemas / registration ──────────────────────────────────────────────────
SCHEMAS = {
    "wait_agent": {
        "name": "wait_agent",
        "description": (
            "Wait for new input at your next step: a completion notification already queued for this "
            "conversation, or one of your running subagents (delegate_task children) finishing. "
            "Returns immediately when input is already pending. timedOut=false means new input is "
            "pending; pending input is delivered to the model after this turn finishes."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "timeout_ms": {
                    "type": "integer",
                    "description": "Wait duration in milliseconds, from 10000 through 3600000. Defaults to 30000.",
                },
            },
        },
    },
    "team_task_create": {
        "name": "team_task_create",
        "description": "Create one unowned pending task on the shared Team task board.",
        "parameters": {
            "type": "object",
            "properties": {
                "subject": {"type": "string", "description": "Concise task title."},
                "description": {"type": "string", "description": "Complete task details and acceptance criteria."},
                "blocked_by": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Task ids that must complete first.",
                },
                "write_scopes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Advisory file or directory prefixes relative to the workspace root; no absolute "
                        "paths or '..' segments. Omit or pass [] if no workspace files will be modified."
                    ),
                },
            },
            "required": ["subject", "description"],
        },
    },
    "team_task_list": {
        "name": "team_task_list",
        "description": (
            "List shared tasks, including readiness, owner, revision, blockers, and write-scope warnings."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["pending", "in_progress", "completed"],
                    "description": "Optional exact status filter.",
                },
                "owner": {
                    "type": "string",
                    "description": "Optional owner agent name filter; cannot be combined with unowned.",
                },
                "unowned": {
                    "type": "boolean",
                    "description": "Filter tasks by whether they have no owner; cannot be combined with owner.",
                },
                "ready": {"type": "boolean", "description": "Optional readiness filter."},
                "cursor": {"type": "integer", "description": "Zero-based result offset. Defaults to 0."},
                "limit": {"type": "integer", "description": "Number of rows, 1 through 100. Defaults to 50."},
            },
        },
    },
    "team_task_get": {
        "name": "team_task_get",
        "description": "Read the complete latest value of one shared task before changing or executing it.",
        "parameters": {
            "type": "object",
            "properties": {"task_id": {"type": "string", "description": "Shared task id."}},
            "required": ["task_id"],
        },
    },
    "team_task_update": {
        "name": "team_task_update",
        "description": (
            "Compare-and-set a shared task action using the latest revision from team_task_get or "
            "team_task_list. Actions: claim (pending + ready, becomes yours/in_progress), release "
            "(back to pending), edit (subject/description/write_scopes), set_dependencies "
            "(blocked_by list), complete (in_progress -> completed), reopen (completed -> pending), "
            "reassign (lead only), delete (tombstone; requires no dependents)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Shared task id."},
                "expected_revision": {
                    "type": "integer",
                    "description": "Current task revision used as the CAS precondition.",
                },
                "action": {
                    "type": "string",
                    "enum": list(TASK_ACTIONS),
                    "description": "Task transition to apply.",
                },
                "subject": {"type": "string", "description": "Replacement title for edit."},
                "description": {"type": "string", "description": "Replacement details for edit."},
                "blocked_by": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Complete blocker list for set_dependencies.",
                },
                "write_scopes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Replacement workspace-relative write scopes for edit. [] clears them.",
                },
                "owner": {
                    "type": "string",
                    "description": "Agent name for root-only reassign; omit to unassign.",
                },
            },
            "required": ["task_id", "expected_revision", "action"],
        },
    },
}

HANDLERS = {
    "wait_agent": wait_agent,
    "team_task_create": team_task_create,
    "team_task_list": team_task_list,
    "team_task_get": team_task_get,
    "team_task_update": team_task_update,
}

TEAM_POLICY = (
    "Subagent team tools are available (subagent_team toolset). delegate_task spawns subagents "
    "(action=list/steer/stop/continue manages them). All task bookkeeping goes through the "
    "pandora_tasks toolset — the Pandora Metis task board is the only task authority; never keep "
    "local task lists. The lead must wait for required teammates with wait_agent before giving "
    "the final answer. wait_agent returns when new input is pending (timedOut=false) or the "
    "timeout elapses (timedOut=true)."
)


def register(ctx) -> None:
    """Register the subagent team tools and the usage policy section."""
    # 任务板唯一权威为 Pandora Metis（2026-12-18 收口）：team_task_* 不再注册，
    # 子代理协调只保留 wait_agent，任务记账一律走 pandora_tasks 工具集。
    for name, schema in SCHEMAS.items():
        if name.startswith("team_task"):
            continue
        ctx.register_tool(name=name, toolset="subagent_team", schema=schema, handler=HANDLERS[name])
    try:
        ctx.register_system_prompt_section("subagent-team.policy", TEAM_POLICY)
    except Exception:
        pass
