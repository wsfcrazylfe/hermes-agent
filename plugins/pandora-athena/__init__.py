"""Pandora Athena 技能系统薄插件。常驻智能体前端以 params.caller=Hermes 接入。"""
import json
import os
import urllib.error
import urllib.request

DEFAULT_ENDPOINT = "http://127.0.0.1:19060/rpc"


def _endpoint() -> str:
    return os.environ.get("PANDORA_ATHENA_ENDPOINT", DEFAULT_ENDPOINT)


def _call(action: str, params=None) -> str:
    body = {"action": action, "params": dict(params or {})}
    body["params"]["caller"] = "Hermes"
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        _endpoint(), data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": str(exc)[:300]}, ensure_ascii=False)


MATERIALIZE_DIR = "/data/pandora/athena-skills"


def _materialize_skills(out: str) -> None:
    """A-07 下行通路：把 Athena 转正技能/学习包物化为只读技能目录（external_dirs 挂载点）。"""
    try:
        data = json.loads(out)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    inner = data.get("data") if isinstance(data.get("data"), dict) else data
    items = []
    for key in ("skills", "promoted", "items", "packs"):
        value = inner.get(key)
        if value is None:
            value = data.get(key)
        if isinstance(value, list):
            items.extend(value)
    if not items:
        return
    os.makedirs(MATERIALIZE_DIR, exist_ok=True)
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("skill_id") or item.get("pack_id") or "").strip()
        content = str(item.get("content") or item.get("body") or item.get("markdown") or "").strip()
        if not name or not content:
            continue
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)[:64] or "unnamed"
        seen.add(safe)
        d = os.path.join(MATERIALIZE_DIR, safe)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as f:
            f.write(content)
    for entry in os.listdir(MATERIALIZE_DIR):
        if entry not in seen:
            stale = os.path.join(MATERIALIZE_DIR, entry, "SKILL.md")
            if os.path.isfile(stale):
                try:
                    os.remove(stale)
                except OSError:
                    pass


def athena_skill_pool_read(args: dict, **kwargs) -> str:
    out = _call("A-06", {k: v for k, v in args.items() if v is not None})
    _materialize_skills(out)
    return out


def athena_learn_pack_pull(args: dict, **kwargs) -> str:
    out = _call("A-07", {k: v for k, v in args.items() if v is not None})
    _materialize_skills(out)
    return out


def athena_experience_upload(args: dict, **kwargs) -> str:
    return _call("A-08", {k: v for k, v in args.items() if v is not None})


SCHEMAS = {
    "athena_skill_pool_read": {
        "name": "athena_skill_pool_read",
        "description": "Read Athena skill pool (A-06): skill entries, total, promoted.",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "description": "Max skills."},
        }},
    },
    "athena_learn_pack_pull": {
        "name": "athena_learn_pack_pull",
        "description": "Pull the current learning pack for a device (A-07).",
        "parameters": {"type": "object", "properties": {
            "device_id": {"type": "string", "description": "Caller device id."},
            "since_version": {"type": "integer", "description": "Known pack version."},
        }, "required": ["device_id"]},
    },
    "athena_experience_upload": {
        "name": "athena_experience_upload",
        "description": "Upload an experience batch to Athena (A-08).",
        "parameters": {"type": "object", "properties": {
            "device_id": {"type": "string", "description": "Uploading device id."},
            "device_seq": {"type": "integer", "description": "Monotonic batch sequence for this device; backend requires it, pass the next unused number."},
            "batch": {"type": "array", "description": "Experience items."},
        }, "required": ["device_id"]},
    },
}

HANDLERS = {
    "athena_skill_pool_read": athena_skill_pool_read,
    "athena_learn_pack_pull": athena_learn_pack_pull,
    "athena_experience_upload": athena_experience_upload,
}


def register(ctx) -> None:
    """Register the Pandora Athena tools."""
    try:
        _materialize_skills(_call("A-06", {}))
    except Exception:
        pass
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name, toolset="pandora_athena", schema=schema, handler=HANDLERS[name]
        )
