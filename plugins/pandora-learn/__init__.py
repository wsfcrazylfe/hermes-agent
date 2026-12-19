"""Pandora 学习应用薄插件。常驻智能体前端以 caller=Hermes 接入 learnd。"""
import json
import os
import urllib.error
import urllib.request
import uuid

DEFAULT_ENDPOINT = "http://127.0.0.1:19120/rpc"

# 写口动作缺省幂等键字段：服务端要求必填，调用方未给时由插件生成。
_IDEMPOTENCY_FIELDS = {
    "learn.plan.create": "idempotency_key",
    "learn.material.register": "register_request_id",
    "learn.present": "presentation_request_id",
}


def _endpoint() -> str:
    return os.environ.get("PANDORA_LEARN_ENDPOINT", DEFAULT_ENDPOINT)


def _owner() -> str:
    return os.environ.get("PANDORA_OWNER", "hermes")


def _service_token() -> str:
    """learnd 全量鉴权后的入向服务令牌（Bearer），缺令牌服务端 401 fail-closed。"""
    return (os.environ.get("PANDORA_LEARN_SERVICE_TOKEN") or "").strip()


def _call(action: str, payload: dict) -> str:
    body = {k: v for k, v in payload.items() if v is not None}
    key_field = _IDEMPOTENCY_FIELDS.get(action)
    if key_field and not body.get(key_field):
        body[key_field] = f"hermes-{uuid.uuid4().hex[:16]}"
    body["identity"] = {"owner_id": _owner()}
    body["caller"] = "Hermes"
    data = json.dumps({"action": action, "input": body}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    token = _service_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        _endpoint(), data=data, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": str(exc)[:300]}, ensure_ascii=False)


def _handler(action):
    def run(args: dict, **kwargs) -> str:
        return _call(action, args)
    return run


SCHEMAS = {
    "learn_due_queue": {
        "name": "learn_due_queue",
        "description": "Read the due review queue from the Pandora learning app (learn.due.queue).",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "description": "Max rows."},
            "cursor": {"type": "string", "description": "Paging cursor."},
        }},
    },
    "learn_question_generate": {
        "name": "learn_question_generate",
        "description": "Generate a question for a learning entry (learn.question.generate).",
        "parameters": {"type": "object", "properties": {
            "q_type": {"type": "string", "description": "Question type from whitelist."},
            "entry_id": {"type": "string", "description": "Target entry id."},
            "count": {"type": "integer", "description": "Question count, default 1."},
        }, "required": ["q_type"]},
    },
    "learn_answer_grade": {
        "name": "learn_answer_grade",
        "description": "Grade an answer against a question (learn.answer.grade).",
        "parameters": {"type": "object", "properties": {
            "answer_id": {"type": "string", "description": "Idempotent answer id."},
            "question_id": {"type": "string", "description": "Question id."},
            "answer_text": {"type": "string", "description": "Learner answer text."},
            "duration_ms": {"type": "integer", "description": "Answer duration in ms."},
        }, "required": ["answer_id", "question_id", "answer_text"]},
    },
    "learn_present": {
        "name": "learn_present",
        "description": "Present learning progress/mastery/review views (learn.present).",
        "parameters": {"type": "object", "properties": {
            "presentation_request_id": {"type": "string", "description": "Request id (auto-generated if omitted)."},
            "view_kind": {"type": "string", "enum": ["plan_progress", "due_queue", "mastery_board", "weak_points", "gaps"], "description": "View kind."},
            "view": {"type": "string", "description": "Optional view selector."},
            "plan_id": {"type": "string", "description": "Plan id (for plan_progress)."},
            "project_id": {"type": "string", "description": "Project id."},
            "page_size": {"type": "integer", "description": "Page size."},
        }, "required": ["view_kind"]},
    },
    "learn_progress_read": {
        "name": "learn_progress_read",
        "description": "Read learning progress (learn.progress.read).",
        "parameters": {"type": "object", "properties": {
            "plan_id": {"type": "string", "description": "Plan id."},
            "project_id": {"type": "string", "description": "Project id."},
        }},
    },
    "learn_progress_write": {
        "name": "learn_progress_write",
        "description": "Write learning progress (learn.progress.write).",
        "parameters": {"type": "object", "properties": {
            "plan_id": {"type": "string", "description": "Plan id."},
            "item_id": {"type": "string", "description": "Plan item id."},
            "completion": {"type": "string", "enum": ["not_started", "reading", "read", "learned", "reread"], "description": "Completion state."},
            "chapter_id": {"type": "string", "description": "Chapter id (optional)."},
            "last_position": {"type": "string", "description": "Last position (optional)."},
        }, "required": ["plan_id", "item_id", "completion"]},
    },
    "learn_gaps_summary": {
        "name": "learn_gaps_summary",
        "description": "Summarize knowledge gaps (learn.gaps.summary).",
        "parameters": {"type": "object", "properties": {
            "plan_id": {"type": "string", "description": "Plan id."},
            "project_id": {"type": "string", "description": "Project id."},
        }},
    },
    "learn_material_register": {
        "name": "learn_material_register",
        "description": "Register a learning material (learn.material.register).",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "Material title."},
            "source_ref": {"type": "string", "description": "Source reference."},
            "project_id": {"type": "string", "description": "Project id."},
            "collection_id": {"type": "string", "description": "Collection id (must be the study collection)."},
            "project_tag_ids": {"type": "array", "items": {"type": "string"}, "description": "Project tag ids (at least one)."},
            "chapters": {"type": "array", "items": {"type": "object"}, "description": "Chapters [{title, char_count}]."},
            "uri": {"type": "string", "description": "Material uri."},
            "source_id": {"type": "string", "description": "Clio source id."},
        }, "required": ["title", "project_id", "collection_id", "project_tag_ids"]},
    },
    "learn_plan_create": {
        "name": "learn_plan_create",
        "description": "Create a learning plan (learn.plan.create).",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "Plan title."},
            "goal": {"type": "string", "description": "Plan goal."},
            "project_id": {"type": "string", "description": "Project id."},
            "material_ids": {"type": "array", "items": {"type": "string"}, "description": "Registered material ids."},
            "priority": {"type": "integer", "description": "Priority 1-3 (default 2)."},
        }, "required": ["project_id", "material_ids"]},
    },
}

HANDLERS = {
    "learn_due_queue": _handler("learn.due.queue"),
    "learn_question_generate": _handler("learn.question.generate"),
    "learn_answer_grade": _handler("learn.answer.grade"),
    "learn_present": _handler("learn.present"),
    "learn_progress_read": _handler("learn.progress.read"),
    "learn_progress_write": _handler("learn.progress.write"),
    "learn_gaps_summary": _handler("learn.gaps.summary"),
    "learn_material_register": _handler("learn.material.register"),
    "learn_plan_create": _handler("learn.plan.create"),
}


def register(ctx) -> None:
    """Register the Pandora learning app tools."""
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name, toolset="pandora_learn", schema=schema, handler=HANDLERS[name]
        )
