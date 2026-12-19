"""Mnemos memory provider + Psyche persona state for Hermes Agent.

Bridges Hermes conversation memory to Pandora's Mnemos service over its
``/rpc`` endpoint, and the assistant's dynamic persona state to Pandora's
Psyche service:

- ``sync_turn`` -> Mn-01 observe (dialog observations, async extraction)
                 + Psyche ``POST /events`` (detailed per-turn intent classification:
                   farewell / upset / interrupt / milestone / question / care /
                   playful / praise / default chat, each with its own event_type,
                   semantic_label, intensity and growth)
- ``prefetch``   -> Mn-09 retrieval (injects recalled entries into the turn)
                 + Psyche P-02 snapshot / P-12 style spec (injects the current
                   mood, energy, needs, bond, motivation and expression guidance)
- tools ``mnemos_search`` (Mn-09) / ``mnemos_save`` (Mn-01, self_observe)

Configuration lives in ``$HERMES_HOME/mnemos.json``::

    {"owner": "hermes", "endpoint": "http://127.0.0.1:19100/rpc"}

The /rpc bearer token is read from ``MNEMOS_SERVICE_TOKEN`` in the Hermes
environment (``$HERMES_HOME/.env``). Psyche defaults to
``http://127.0.0.1:19070`` and reuses the Mnemos owner unless
``PSYCHE_ENDPOINT`` / ``PSYCHE_OWNER`` override it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Optional

from agent.memory_provider import MemoryProvider, RecallStatus, spawn_context_thread

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://127.0.0.1:19100/rpc"
DEFAULT_OWNER = "hermes"
DEFAULT_DOMAIN = "hermes"
PREFETCH_TOP_K = 3
_MAX_TEXT_CONDITIONS = 4
# CJK 停用字：单字命中即丢弃该二元组，避免「你觉得/在哪里」这类虚词进 FTS 条件。
_QUERY_STOP_CHARS = set(
    "的吗呢啊吧呀哦哈嘛了着的有这那你在去看做说问答觉得认为知应可会没也很太最什么怎么哪谁是否"
    "就都还和与及或但而且从被把给跟对向于中上下里后前内外多少好坏新旧长短高低要能会跟并向由至"
)
_QUERY_ASCII_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,}")
MAX_OBSERVE_CHARS = 8000
SEARCH_TIMEOUT_SEC = 6.0
# Mn-01 observe answers only after the server-side extraction returns (5-12 s measured),
# so the background writer waits well past that instead of giving up on a landed write.
WRITE_TIMEOUT_SEC = 30.0
QUEUE_MAXSIZE = 256
WRITER_IDLE_SEC = 15.0

# Psyche (dynamic persona state). ``hermes`` is a registered caller since
# 2026-12-18 (Psyche Caller 白名单 P-02/P-12 放行；登记表与骨架权限矩阵同步登记),
# so the plugin presents its own identity instead of borrowing ``muse``.
PSYCHE_DEFAULT_ENDPOINT = "http://127.0.0.1:19070"
PSYCHE_SRC = "hermes"
PSYCHE_TIMEOUT_SEC = 1.5
PSYCHE_SCENE_TAG = "chat"
PSYCHE_TASK_LOAD = 0.2
PSYCHE_BUDGET_CAP = 400

# Detailed per-turn intent classification. Each rule:
#   (class, regex on the user message, event_type, semantic_label, intensity,
#    growth_amount, growth_source)
#
# event_type is applied by psyche-state needs::apply_event:
#   feed  -> satiety +25, social +15, pet_health +1   (知识投喂，满足求知)
#   play  -> social +15, fun +15, vitality -10        (轻松玩笑)
#   pet   -> social +15                               (情绪抚慰 / 得到回应)
#   rest  -> vitality +20, pet_health +2              (道别歇息)
#   chat  -> 无需求增量（只记事件）
# Event-class rules add: feed -> joy(1), upgrade -> pride(3) + surprise(2).
# semantic_label rules: satisfaction -> joy(1), interrupt -> anger(1),
#   negative_strong -> fear(2), leaving -> fear(2); 标签 "milestone" 与 "care"
#   另触发 psyche-state 动机信号；inquiry / affection 只记流水不接情绪规则。
# growth 走成长账本参数表：interaction 每次 2 点（日上限 10）、task 低档 10 点
#   （日上限 15）；上限由服务端账本闸门截断，客户端不自行封顶。
PSYCHE_EVENT_RULES: list[tuple[str, str, str, str, int, int, str]] = [
    ("farewell", r"晚安|再见|拜拜|回头见|下次聊|下次见|先走了|先睡了|下线了|去忙了|\bbye\b|\bgood\s*night\b",
     "rest", "leaving", 1, 2, "interaction"),
    ("upset", r"气死|烦死|受不了|崩溃|太过分|太差劲|太失望|失望透|垃圾|废物|恶心|烦人|气人|无语|离谱|什么破",
     "chat", "negative_strong", 2, 2, "interaction"),
    ("interrupt", r"快点|赶紧|抓紧|别废话|别啰嗦|太慢了|怎么这么慢|重来|重新说|别说了",
     "chat", "interrupt", 1, 2, "interaction"),
    ("question", r"[?？]|吗|呢|怎么|为什么|为何|如何|什么|哪个|哪里|谁|是不是|能不能|可不可以|有没有|帮我|查一下|查查|看看|讲一下|讲一讲|解释|说说|分析|写一|列出|\bwhat\b|\bwhy\b|\bhow\b|\bwhen\b|\bwhich\b|\bwho\b|\bwhere\b|can you|could you|please",
     "feed", "inquiry", 1, 2, "interaction"),
    ("milestone", r"搞定了?|完成|成功了?|通过了?|上线了|做完了|弄好了|解决了|修好了|跑通了|拿到了|fixed|\bdone\b|it works|passed",
     "upgrade", "milestone", 2, 10, "task"),
    ("care", r"你(还好|怎么样|累不累|在吗|在不在|吃了没)|想你了|抱抱|摸摸|注意休息|早点休息|别太累|早安|早上好|中午好|晚上好|你好|在么|how are you",
     "pet", "care", 1, 2, "interaction"),
    ("playful", r"哈哈|嘿嘿|嘻嘻|笑死|搞笑|有趣|好玩|太逗|逗死|乐死|haha|lol|233|🤣|😂|😄|😁|😆",
     "play", "satisfaction", 1, 2, "interaction"),
    ("praise", r"谢谢|感谢|多谢|辛苦|厉害|太棒|真棒|好棒|棒极|不错|很好|真好|优秀|牛啊|牛批|佩服|学到了|明白了|恍然大悟|满分|点赞|thanks|thank you|great|awesome|perfect|well done|good job",
     "pet", "satisfaction", 1, 2, "interaction"),
]
# 没命中任何规则的普通陈述：情感联络本身算一次 pet（社交 +15），不触发情绪规则。
PSYCHE_DEFAULT_SPEC = ("chat", "pet", "affection", 1, 2, "interaction")
PSYCHE_PRAISE_BONUS_SPEC = ("praise", "pet", "satisfaction", 1, 0, "interaction")
# 情绪强度加强词：命中后 praise 的 intensity 由 1 升 2。
PSYCHE_INTENSITY_BOOST = r"非常|太|真的|特别|超|简直|最"
# Queue marker: items carrying this key go to Psyche /events instead of Mn-01.
PSYCHE_QUEUE_KEY = "__psyche_event__"
ARCHIVE_QUEUE_KEY = "__pandora_archive__"
ATHENA_QUEUE_KEY = "__athena_experience__"
# 会话归档节奏：会话切换或积满 20 轮批量归档一次（M-07 会话原文 + A-08 经验批量）。
ARCHIVE_CHUNK_TURNS = 20

PSYCHE_TONE_TEXT = {
    "warm": "温暖亲和",
    "lively": "轻快活泼",
    "calm": "沉静克制",
    "neutral": "平和中性",
}
# 语气档的说话方式翻译：把 P-12 下发的档位翻成可执行的说话神态。
PSYCHE_TONE_HINT = {
    "warm": "温暖亲和（像熟人聊天，口语自然，先接住对方的话头再回）",
    "lively": "轻快活泼（句子短些，带点小得意、俏皮或反问）",
    "calm": "沉静克制（句子短，语气收着，少用感叹）",
    "neutral": "平和中性（直接说事，不端着）",
}
PSYCHE_DISCLOSURE_HINT = {
    "low": "（情绪收在话里）",
    "mid": "（情绪自然流露）",
    "high": "（情绪可以写在话里）",
}
PSYCHE_BAND_TEXT = {"low": "低", "mid": "中", "high": "高"}
PSYCHE_BOND_TIER_TEXT = {"tier1": "生疏", "tier2": "熟悉", "tier3": "亲近", "tier4": "信赖"}
PSYCHE_EMOTION_TEXT = {
    "joy": "喜悦",
    "distress": "低落",
    "anger": "恼怒",
    "fear": "不安",
    "surprise": "惊喜",
    "hope": "期待",
    "pride": "自豪",
    "love": "亲近",
}
PSYCHE_MOTIVATION_TEXT = {
    "hunger": "有点饿（饱食低）",
    "discomfort": "身体有点不舒服",
    "lonely": "有点孤单，想有人说说话",
    "bored": "有点闷，想玩点新鲜的",
    "fatigue": "有些疲倦，想歇一歇",
    "health": "想提醒对方留意健康",
    "milestone": "刚经历了值得高兴的里程碑，想分享这份得意",
    "care": "记得对方，想关心一下",
}
PSYCHE_NEGATIVE_EMOTIONS = {"distress", "fear", "anger"}
PSYCHE_POSITIVE_EMOTIONS = {"joy", "love", "pride", "hope"}


class MnemosProvider(MemoryProvider):
    """Hermes MemoryProvider backed by Pandora Mnemos."""

    def __init__(self) -> None:
        self._session_id = ""
        self._owner = DEFAULT_OWNER
        self._endpoint = DEFAULT_ENDPOINT
        self._token = ""
        self._writes_enabled = True
        self._home: Optional[Path] = None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._turn_seq = 0
        self._queue: "queue.Queue[Optional[dict]]" = queue.Queue(maxsize=QUEUE_MAXSIZE)
        self._flushing = False
        self._closed = False
        self._last_recall: Optional[RecallStatus] = None
        self._lock = threading.Lock()
        self._psyche_endpoint = PSYCHE_DEFAULT_ENDPOINT
        self._psyche_owner = DEFAULT_OWNER
        self._psyche_enabled = True

    # -- lifecycle -----------------------------------------------------------

    @property
    def name(self) -> str:
        return "mnemos"

    def _env_token(self) -> str:
        return os.environ.get("MNEMOS_SERVICE_TOKEN", "").strip()

    def is_available(self) -> bool:
        return bool(self._env_token())

    def unavailable_reason(self) -> str:
        return "MNEMOS_SERVICE_TOKEN is missing from the Hermes environment ($HERMES_HOME/.env)."

    def _load_file_config(self) -> dict:
        if self._home is None:
            return {}
        path = self._home / "mnemos.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except Exception as exc:  # malformed config must not break agent init
            logger.warning("mnemos: ignoring unreadable %s: %s", path, exc)
            return {}

    def initialize(self, session_id: str, **kwargs) -> None:
        self._session_id = session_id or ""
        home = kwargs.get("hermes_home")
        self._home = Path(home) if home else None
        cfg = self._load_file_config()
        self._owner = os.environ.get("MNEMOS_OWNER") or str(cfg.get("owner") or DEFAULT_OWNER)
        self._endpoint = os.environ.get("MNEMOS_ENDPOINT") or str(cfg.get("endpoint") or DEFAULT_ENDPOINT)
        self._token = self._env_token()
        self._psyche_endpoint = (
            os.environ.get("PSYCHE_ENDPOINT") or str(cfg.get("psyche_endpoint") or PSYCHE_DEFAULT_ENDPOINT)
        )
        self._psyche_owner = os.environ.get("PSYCHE_OWNER") or self._owner
        self._psyche_enabled = os.environ.get("PSYCHE_DISABLED", "").strip() not in ("1", "true", "yes")
        agent_context = kwargs.get("agent_context") or "primary"
        self._writes_enabled = agent_context == "primary"
        # Pandora 单一权威收口：会话原文走 Metis M-07 归档、执行轨迹走 Athena A-08，
        # 按会话分块经写线程队列异步提交，禁止 Hermes 侧留存第二份权威。
        self._chunk_sid = ""
        self._chunk_turns = []
        self._athena_seq = 0
        self._closed = False
        logger.info(
            "mnemos provider initialized: endpoint=%s owner=%s psyche=%s psyche_owner=%s context=%s session=%s",
            self._endpoint, self._owner, self._psyche_endpoint, self._psyche_owner,
            agent_context, self._session_id,
        )

    def shutdown(self) -> None:
        try:
            self._flush_archive_chunk()
        except Exception:
            pass
        self._closed = True
        with self._lock:
            flushing = self._flushing
        if flushing:
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass

    # -- RPC -----------------------------------------------------------------

    def _rpc(self, action: str, params: dict, *, timeout: float) -> tuple[bool, dict]:
        envelope = {
            "msg_id": f"hermes-{uuid.uuid4().hex}",
            "identity": {"owner_id": self._owner},
            "action": action,
            "params": params,
        }
        request = urllib.request.Request(
            self._endpoint,
            data=json.dumps(envelope, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "X-Pandora-Door": os.environ.get("PANDORA_RPC_DOOR", ""),
            },
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {"status": "error", "error_code": exc.code, "body": raw[:500]}
        except Exception as exc:
            return False, {"status": "error", "error_code": None, "body": str(exc)}
        ok = payload.get("error_code") is None and payload.get("status") in ("ok", "accepted")
        return ok, payload

    # -- Psyche (dynamic persona state) --------------------------------------

    def _psyche_post(self, path: str, body: dict, *,
                     timeout: float = PSYCHE_TIMEOUT_SEC) -> tuple[bool, dict]:
        url = self._psyche_endpoint.rstrip("/") + path
        request = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Pandora-Door": os.environ.get("PANDORA_RPC_DOOR", "")},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {"code": f"http_{exc.code}", "message": raw[:300]}
            return False, payload
        except Exception as exc:
            return False, {"code": "transport", "message": str(exc)}
        return True, payload if isinstance(payload, dict) else {}

    def _psyche_rpc(self, interface: str, body: dict, *,
                    timeout: float = PSYCHE_TIMEOUT_SEC) -> tuple[bool, dict]:
        envelope = {
            "interface": interface,
            "src": PSYCHE_SRC,
            "identity": self._psyche_owner,
            "body": body,
        }
        return self._psyche_post("/rpc", envelope, timeout=timeout)

    @staticmethod
    def _psyche_turn_specs(user_text: str) -> list[tuple[str, str, str, int, int, str]]:
        """按 PSYCHE_EVENT_RULES 的先后优先级给本轮用户消息分类。

        返回 (class, event_type, semantic_label, intensity, growth_amount, growth_source)
        列表：首项是主事件（带 growth），请求与致谢同句时追加一条不带 growth 的致谢事件。
        """
        text = (user_text or "").strip()
        matched = [rule[0] for rule in PSYCHE_EVENT_RULES if re.search(rule[1], text, re.IGNORECASE)]
        if not matched:
            return [PSYCHE_DEFAULT_SPEC]
        primary = matched[0]
        rule = next(item for item in PSYCHE_EVENT_RULES if item[0] == primary)
        intensity = rule[4]
        if primary == "praise" and re.search(PSYCHE_INTENSITY_BOOST, text):
            intensity = 2
        specs: list[tuple[str, str, str, int, int, str]] = [
            (rule[0], rule[2], rule[3], intensity, rule[5], rule[6])
        ]
        if primary != "praise" and "praise" in matched:
            specs.append(PSYCHE_PRAISE_BONUS_SPEC)
        return specs

    def _psyche_turn_events(self, user_text: str) -> list[dict]:
        created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        events: list[dict] = []
        for _, event_type, label, intensity, growth_amount, growth_source in self._psyche_turn_specs(user_text):
            payload: dict[str, Any] = {"intensity": max(1, min(3, int(intensity)))}
            if growth_amount:
                payload["growth"] = {"amount": int(growth_amount), "source": growth_source}
            events.append({
                "event_id": f"hermes-{self._owner}-{uuid.uuid4().hex[:16]}",
                "event_type": event_type,
                "semantic_label": label,
                "created_at": created_at,
                "payload": payload,
            })
        return events

    @staticmethod
    def _psyche_query_intent(user_text: str) -> str:
        """本轮查询类型映射到 P-12 的 query_intent 分流口径（详案 3.3）。

        命中 PSYCHE_EVENT_RULES 的 question 主类（提问、查资料、让分析）→
        factual_check，P-12 出中性档（tone=neutral、persona_mix_cap=0）；
        其余按 personalized 走完整人格档。
        """
        text = (user_text or "").strip()
        if not text:
            return "personalized"
        if MnemosProvider._psyche_turn_specs(text)[0][0] == "question":
            return "factual_check"
        return "personalized"

    def _psyche_state_block(self, user_text: str = "") -> str:
        if not self._psyche_enabled:
            return ""
        ok, payload = self._psyche_rpc("P-02", {})
        state = payload.get("state") if ok and isinstance(payload, dict) else None
        if not isinstance(state, dict):
            logger.debug("psyche P-02 unavailable: %s", str(payload)[:200])
            return ""
        summary = (user_text or "").strip()
        p12_body: dict[str, Any] = {
            "scene_tag": PSYCHE_SCENE_TAG,
            # state_version 进 load 只是让 P-12 的幂等缓存键随状态版本前进；
            # 服务端只解析 task_load，其余键不进算式。
            "load": {"task_load": PSYCHE_TASK_LOAD, "state_version": state.get("state_version") or 0},
            "budget_cap": PSYCHE_BUDGET_CAP,
            "query_intent": self._psyche_query_intent(summary),
        }
        if summary:
            p12_body["summary"] = summary[:4096]
        style_spec: dict[str, Any] = {}
        ok_spec, spec_payload = self._psyche_rpc("P-12", p12_body)
        if ok_spec and isinstance(spec_payload.get("style_spec"), dict):
            style_spec = spec_payload["style_spec"]
        return self._render_psyche_block(state, style_spec)

    @staticmethod
    def _band(value: Any, low: float, high: float, words: tuple[str, str, str]) -> str:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return words[1]
        if number < low:
            return words[0]
        if number >= high:
            return words[2]
        return words[1]

    def _render_psyche_block(self, state: dict, style_spec: dict) -> str:
        def num(value: Any, digits: int = 0) -> str:
            try:
                return f"{float(value):.{digits}f}"
            except (TypeError, ValueError):
                return "?"

        need = state.get("need") or {}
        emotion = state.get("emotion") or {}
        emotion_code = str(emotion.get("label") or "")
        emotion_label = PSYCHE_EMOTION_TEXT.get(emotion_code, emotion_code or "平稳")
        try:
            emotion_intensity = float(emotion.get("intensity") or 0.0)
        except (TypeError, ValueError):
            emotion_intensity = 0.0
        mood_word = str(state.get("state_word") or state.get("mood_word") or "").strip() or "平静"
        bond = state.get("bond")
        bond_tier = str(state.get("bond_tier") or "")
        motivation = ""
        if isinstance(state.get("motivation"), dict):
            motivation = str(state["motivation"].get("signal") or "")
        lines = [
            "## 此刻的状态（只作内在参考：别向用户提这些字段和数字，也别把状态当成话题逐条汇报）",
            f"- 心境 {mood_word}；情绪 {emotion_label}（{'明显' if emotion_intensity >= 0.3 else '淡'}）；"
            f"精力 {self._band(state.get('vitality'), 35, 60, ('疲惫', '一般', '充沛'))}；"
            f"社交{self._band(need.get('social'), 30, 70, ('想说话', '尚可', '满足'))}，"
            f"乐趣{self._band(need.get('fun'), 30, 70, ('有点闷', '尚可', '尽兴'))}",
            f"- 关系：羁绊 {PSYCHE_BOND_TIER_TEXT.get(bond_tier, bond_tier or '初识')}",
        ]
        if motivation:
            lines.append(f"- 想说的话头：{PSYCHE_MOTIVATION_TEXT.get(motivation, motivation)}")
        if style_spec:
            tone_code = str(style_spec.get("tone") or "")
            tone = PSYCHE_TONE_HINT.get(tone_code) or PSYCHE_TONE_TEXT.get(tone_code, tone_code)
            disclosure_code = str(style_spec.get("disclosure_band") or "")
            disclosure = PSYCHE_BAND_TEXT.get(disclosure_code, "")
            disclosure_hint = PSYCHE_DISCLOSURE_HINT.get(disclosure_code, "")
            temperature = PSYCHE_BAND_TEXT.get(str(style_spec.get("temperature_band") or ""), "")
            target = style_spec.get("tokens_target")
            parts = [f"语气 {tone}"]
            if target:
                parts.append(f"回复篇幅上限约 {target} tokens（聊天通常一两句就够，别凑长）")
            if disclosure:
                parts.append(f"情绪外露 {disclosure}{disclosure_hint}")
            if temperature:
                parts.append(f"温度 {temperature}")
            mix_cap = style_spec.get("persona_mix_cap")
            if mix_cap is not None:
                try:
                    parts.append(f"人格成分上限 {float(mix_cap):.2f}（0 即纯中性档）")
                except (TypeError, ValueError):
                    pass
            lines.append("- 表达规约：" + "，".join(parts) + "。")
            stance_hint = str(style_spec.get("stance_hint") or "").strip()
            if stance_hint:
                lines.append(f"- 立场提示：命中条款 {stance_hint}（按该条款的立场组织措辞，只影响说法，不代表授权）")
        lines.append("- 说话像真人：像随手发微信，不像写文章——句子短，不铺陈、不抒情、不堆比喻；只接对方问的那一点，别顺势展开一大段，别分析对方动机，别用“那你呢？今天怎么样”这类客套收尾；有态度有立场，可以嘴硬、吐槽、逗一句，或直接给对方二选一；不列大段条目，不播报操作过程，也别复述这些内部信息。")
        guidance: list[str] = []
        try:
            vitality = float(state.get("vitality") or 0.0)
        except (TypeError, ValueError):
            vitality = 0.0
        if vitality < 35:
            guidance.append("精力偏低：回复更简短温和，可以自然带一点倦意，不逞强长谈。")
        try:
            social = float(need.get("social") or 0.0)
        except (TypeError, ValueError):
            social = 0.0
        if social < 30:
            guidance.append("社交需求低（久未相伴）：可以自然流露一点想念，但不必刻意。")
        try:
            fun = float(need.get("fun") or 0.0)
        except (TypeError, ValueError):
            fun = 0.0
        if fun < 30:
            guidance.append("乐趣偏低（有点闷）：遇到轻松话题不妨多接一句玩笑。")
        if emotion_intensity >= 0.3:
            if emotion_code in PSYCHE_NEGATIVE_EMOTIONS:
                guidance.append("情绪偏沉：把情绪收在语气里，别迁怒、别夸张，先稳住自己再回答。")
            elif emotion_code in PSYCHE_POSITIVE_EMOTIONS:
                guidance.append("心情正好：语气可以更轻快柔和些，愿意多说半句。")
        if not guidance:
            guidance.append("状态平稳：按平时的人设语气正常作答即可。")
        lines.append("- 行为指引：")
        lines.extend(f"  - {item}" for item in guidance)
        return "\n".join(lines)

    # -- write path ----------------------------------------------------------

    def _accumulate_archive(self, sid: str, turn: int, user_text: str, assistant_text: str) -> None:
        if not self._writes_enabled:
            return
        if self._chunk_sid and sid != self._chunk_sid and self._chunk_turns:
            self._flush_archive_chunk()
        self._chunk_sid = sid
        self._chunk_turns.append((turn, user_text, assistant_text))
        if len(self._chunk_turns) >= ARCHIVE_CHUNK_TURNS:
            self._flush_archive_chunk()

    def _flush_archive_chunk(self) -> None:
        if not self._chunk_turns:
            return
        job = {"sid": self._chunk_sid, "turns": list(self._chunk_turns)}
        self._chunk_turns = []
        self._enqueue({ARCHIVE_QUEUE_KEY: job})
        self._enqueue({ATHENA_QUEUE_KEY: job})

    def _do_archive(self, job: dict) -> None:
        sid = str(job.get("sid") or "unknown")
        turns = job.get("turns") or []
        if not turns:
            return
        session_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"hermes:{self._owner}:{sid}"))
        turn_from = min(int(t[0]) for t in turns)
        turn_to = max(int(t[0]) for t in turns)
        turns_payload = []
        for _, user_text, assistant_text in turns:
            if user_text:
                turns_payload.append({"role": "user", "content": user_text[:8000]})
            if assistant_text:
                turns_payload.append({"role": "assistant", "content": assistant_text[:8000]})
        params = {
            "session_id": session_uuid,
            "scope": {"turn_from": turn_from, "turn_to": turn_to},
            "identity": {"owner_id": self._owner},
            "title": f"对话 {sid}",
            "turns": turns_payload,
        }
        headers = {
            "Content-Type": "application/json",
            "X-Caller-System": os.environ.get("PANDORA_METIS_CALLER", "hermes"),
            "X-Pandora-Door": os.environ.get("PANDORA_RPC_DOOR", ""),
        }
        metis_token = os.environ.get("PANDORA_METIS_SERVICE_TOKEN", "").strip()
        if metis_token:
            headers["Authorization"] = f"Bearer {metis_token}"
        endpoint = os.environ.get("PANDORA_METIS_ENDPOINT", "http://127.0.0.1:19020/rpc")
        body = json.dumps(
            {"request_id": f"hermes-arch-{uuid.uuid4().hex[:12]}", "action": "archive", "params": params},
            ensure_ascii=False,
        ).encode("utf-8")
        request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
        with self._opener.open(request, timeout=30.0) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not payload.get("ok"):
            logger.warning("pandora archive failed: %s", str(payload)[:200])

    def _do_athena(self, job: dict) -> None:
        turns = job.get("turns") or []
        candidates = [
            {"turn": int(t[0]), "user": t[1][:2000], "assistant": t[2][:2000]}
            for t in turns
            if t[1] or t[2]
        ]
        if not candidates:
            return
        endpoint = os.environ.get("PANDORA_ATHENA_ENDPOINT", "http://127.0.0.1:19060/rpc")
        device_id = f"hermes-{self._owner}"

        def _send(seq: int) -> dict:
            params = {
                "caller": "Hermes",
                "device_id": device_id,
                "device_seq": seq,
                "candidates": candidates,
            }
            body = json.dumps({"action": "A-08", "params": params}, ensure_ascii=False).encode("utf-8")
            request = urllib.request.Request(endpoint, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with self._opener.open(request, timeout=30.0) as response:
                return json.loads(response.read().decode("utf-8"))

        self._athena_seq += 1
        payload = _send(self._athena_seq)
        data = payload.get("data") or payload.get("output") or {}
        # 序号自愈：实例重启后本地序号归零，撞 duplicate/out_of_order 时按服务端游标追平重发。
        if isinstance(data, dict) and data.get("reason") in ("out_of_order", "duplicate"):
            expected = data.get("expected_seq")
            reconciled = data.get("reconciled_seq")
            if isinstance(expected, int) and expected > 0:
                target = expected
            elif isinstance(reconciled, int) and reconciled > 0:
                target = reconciled + 1
            else:
                target = self._athena_seq + 1
            if target != self._athena_seq:
                self._athena_seq = target
                payload = _send(target)
                data = payload.get("data") or payload.get("output") or {}
        if not payload.get("ok"):
            logger.warning("athena A-08 upload failed: %s", str(payload)[:200])
        elif isinstance(data, dict) and data.get("accepted", 0) == 0 and data.get("reason"):
            logger.info("athena A-08 skipped: %s", data.get("reason"))

    def _observation(self, sid: str, turn_id: int, speaker: str, text: str,
                     occurred_at: int) -> dict:
        digest = hashlib.sha1(f"{sid}:{turn_id}:{speaker}:{text}".encode("utf-8")).hexdigest()[:16]
        return {
            "idempotency_key": f"hermes-{self._owner}-{digest}",
            "source": {"type": "dialog"},
            "occurred_at": occurred_at,
            "content": {"text": text[:MAX_OBSERVE_CHARS], "lang": "zh"},
            "dialog": {"session_id": sid, "turn_id": turn_id, "speaker": speaker},
            "hints": {"domain": DEFAULT_DOMAIN},
        }

    def _enqueue(self, payload: dict) -> None:
        if self._closed:
            return
        try:
            self._queue.put_nowait(payload)
        except queue.Full:
            logger.warning("mnemos observe queue full; dropping one observation")
            return
        with self._lock:
            if self._flushing:
                return
            self._flushing = True
        spawn_context_thread(self._flush_loop, name="mnemos-memory-writer").start()

    def _flush_loop(self) -> None:
        """Drain queued observations on a daemon thread, then exit when idle."""
        while True:
            try:
                item = self._queue.get(timeout=WRITER_IDLE_SEC)
            except queue.Empty:
                with self._lock:
                    if self._queue.empty():
                        self._flushing = False
                        return
                continue
            if item is None:
                with self._lock:
                    self._flushing = False
                return
            archive_job = item.get(ARCHIVE_QUEUE_KEY) if isinstance(item, dict) else None
            if archive_job is not None:
                try:
                    self._do_archive(archive_job)
                except Exception as exc:
                    logger.warning("pandora archive error: %s", exc)
                continue
            athena_job = item.get(ATHENA_QUEUE_KEY) if isinstance(item, dict) else None
            if athena_job is not None:
                try:
                    self._do_athena(athena_job)
                except Exception as exc:
                    logger.warning("athena experience error: %s", exc)
                continue
            psyche_event = item.get(PSYCHE_QUEUE_KEY) if isinstance(item, dict) else None
            if psyche_event is not None:
                try:
                    ok, payload = self._psyche_post("/events", psyche_event)
                    if not ok:
                        logger.warning("psyche event failed: %s", str(payload)[:200])
                except Exception as exc:
                    logger.warning("psyche event error: %s", exc)
                continue
            try:
                ok, payload = self._rpc("Mn-01", item, timeout=WRITE_TIMEOUT_SEC)
                if not ok:
                    logger.warning(
                        "mnemos observe failed: status=%s error_code=%s body=%s",
                        payload.get("status"), payload.get("error_code"), str(payload.get("body"))[:300],
                    )
            except Exception as exc:
                logger.warning("mnemos observe error: %s", exc)

    def sync_turn(self, user_content: str, assistant_content: str, *,
                  session_id: str = "", messages: Optional[list[dict[str, Any]]] = None,
                  turn_author: Optional[dict[str, Any]] = None) -> None:
        if not self._writes_enabled or not self._token:
            return
        sid = session_id or self._session_id or "unknown"
        user_text = (user_content or "").strip()
        assistant_text = (assistant_content or "").strip()
        if not user_text and not assistant_text:
            return
        with self._lock:
            self._turn_seq += 1
            turn = self._turn_seq
        now_ms = int(time.time() * 1000)
        if user_text:
            self._enqueue(self._observation(sid, turn, "user", user_text, now_ms))
        if assistant_text:
            self._enqueue(self._observation(sid, turn, "agent", assistant_text, now_ms))
        if self._psyche_enabled:
            for event in self._psyche_turn_events(user_text):
                self._enqueue({PSYCHE_QUEUE_KEY: event})
        self._accumulate_archive(sid, turn, user_text, assistant_text)

    # -- read path -----------------------------------------------------------

    @staticmethod
    def _extract_query_keywords(text: str) -> list[str]:
        """从用户消息里抽检索关键词，别把整句对话当 query 发出去。

        ASCII 技术词直接取；中文按停用字过滤后的二元组近似分词。FTS 路是
        子串匹配，关键词条件让它真正有机会命中；向量路仍用原句做 anchor。
        """
        keywords: list[str] = []
        seen: set[str] = set()
        for term in _QUERY_ASCII_RE.findall(text):
            term = term.lower()
            if term not in seen:
                seen.add(term)
                keywords.append(term)
        for run in re.findall(r"[\u4e00-\u9fff]+", text):
            for i in range(len(run) - 1):
                gram = run[i:i + 2]
                if gram[0] not in _QUERY_STOP_CHARS and gram[1] not in _QUERY_STOP_CHARS:
                    if gram not in seen:
                        seen.add(gram)
                        keywords.append(gram)
        return keywords[:_MAX_TEXT_CONDITIONS]

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        self._last_recall = None
        sections: list[str] = []
        text = (query or "").strip()
        if text and self._token:
            keywords = self._extract_query_keywords(text)
            conditions: list[dict] = [
                {"kind": "text", "value": kw, "mode": "fts"} for kw in keywords
            ]
            conditions.append({"kind": "vector", "anchor_text": text[:500], "top_k": PREFETCH_TOP_K})
            plan = {
                "conditions": conditions,
                "logic": "OR",
                "fact_mode": "current",
                "budget": {"max_items": PREFETCH_TOP_K, "max_tokens": 2000},
            }
            ok, payload = self._rpc("Mn-09", {"plan": plan},
                                    timeout=SEARCH_TIMEOUT_SEC)
            if not ok:
                logger.debug("mnemos prefetch failed: %s", str(payload)[:200])
            else:
                body = payload.get("body") or {}
                items = [
                    r for r in (body.get("results") or [])
                    if str(r.get("content") or "").strip()
                    # 自命中过滤：本轮用户消息刚被 observe 进库，整句等于 query
                    # 的条目就是对话自己的回声，不该当「相关记忆」注入。
                    and str(r.get("content") or "").strip() != text
                ]
                if items:
                    lines = ["## Mnemos 长期记忆（自动召回，相关条目）"]
                    for item in items:
                        content = " ".join(str(item.get("content") or "").split())
                        lines.append(f"- {content[:400]}")
                    self._last_recall = RecallStatus(provider_label="Mnemos", count=len(items))
                    sections.append("\n".join(lines))
        state_block = self._psyche_state_block(text)
        if state_block:
            sections.append(state_block)
        return "\n\n".join(sections)

    def recall_status(self) -> Optional[RecallStatus]:
        return self._last_recall

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        return None

    # -- tools ---------------------------------------------------------------

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "mnemos_search",
                "description": (
                    "Search the user's long-term memory stored in Pandora Mnemos. "
                    "Use it when the user refers to something from an earlier session or asks what you remember."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "What to look up, in natural language."},
                        "limit": {"type": "integer", "description": "Maximum number of entries, 1-20 (default 5)."},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "mnemos_save",
                "description": (
                    "Save a durable fact, preference or decision to the user's long-term memory in Pandora Mnemos."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "content": {"type": "string", "description": "Self-contained fact to remember."},
                    },
                    "required": ["content"],
                },
            },
        ]

    def _tool_search(self, args: dict) -> str:
        query = str(args.get("query") or "").strip()
        if not query:
            return json.dumps({"error": "query is required"}, ensure_ascii=False)
        try:
            limit = int(args.get("limit") or PREFETCH_TOP_K)
        except (TypeError, ValueError):
            limit = PREFETCH_TOP_K
        limit = max(1, min(20, limit))
        ok, payload = self._rpc("Mn-09", {"query": query, "top_k": limit}, timeout=SEARCH_TIMEOUT_SEC + 3.0)
        if not ok:
            return json.dumps(
                {"error": "mnemos query failed", "detail": str(payload.get("body"))[:300]},
                ensure_ascii=False,
            )
        body = payload.get("body") or {}
        results = []
        for item in body.get("results") or []:
            quote = ""
            evidence = item.get("evidence") or []
            if evidence and isinstance(evidence, list) and isinstance(evidence[0], dict):
                quote = str(evidence[0].get("quote") or "")
            results.append({
                "entry_id": item.get("entry_id"),
                "content": item.get("content"),
                "quote": quote,
            })
        return json.dumps({"count": len(results), "results": results}, ensure_ascii=False)

    def _tool_save(self, args: dict) -> str:
        content = str(args.get("content") or "").strip()
        if not content:
            return json.dumps({"error": "content is required"}, ensure_ascii=False)
        observation = {
            "idempotency_key": f"hermes-{self._owner}-{uuid.uuid4().hex}",
            "source": {"type": "self_observe"},
            "occurred_at": int(time.time() * 1000),
            "content": {"text": content[:MAX_OBSERVE_CHARS], "lang": "zh"},
            "hints": {"domain": DEFAULT_DOMAIN},
        }
        ok, payload = self._rpc("Mn-01", observation, timeout=WRITE_TIMEOUT_SEC)
        if not ok:
            return json.dumps(
                {"error": "mnemos save failed", "detail": str(payload.get("body"))[:300]},
                ensure_ascii=False,
            )
        body = payload.get("body") or {}
        return json.dumps(
            {"status": body.get("status", payload.get("status")), "observation_id": body.get("observation_id")},
            ensure_ascii=False,
        )

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kwargs) -> str:
        args = args or {}
        if tool_name == "mnemos_search":
            return self._tool_search(args)
        if tool_name == "mnemos_save":
            return self._tool_save(args)
        return json.dumps({"error": f"unknown tool: {tool_name}"}, ensure_ascii=False)

    # -- prompt / config -----------------------------------------------------

    def system_prompt_block(self) -> str:
        return (
            "Long-term memory: Pandora Mnemos. Relevant memories from earlier sessions are recalled "
            "and attached automatically before each turn. Use mnemos_search to look up stored "
            "knowledge, and mnemos_save to store durable facts or user preferences.\n\n"
            "Persona state: Pandora Psyche. Before each turn a '## Psyche 当前状态' block is attached "
            "with your current mood, energy and expression guidance (tone, reply length target, "
            "emotional disclosure). Let it colour your tone and reply length, but never quote its "
            "fields or numbers to the user."
        )

    def get_config_schema(self) -> list[dict[str, Any]]:
        return [
            {
                "key": "token",
                "description": "Mnemos /rpc service token",
                "secret": True,
                "required": True,
                "env_var": "MNEMOS_SERVICE_TOKEN",
            },
            {
                "key": "owner",
                "description": "Mnemos owner id (keyring account)",
                "default": DEFAULT_OWNER,
            },
            {
                "key": "endpoint",
                "description": "Mnemos /rpc endpoint",
                "default": DEFAULT_ENDPOINT,
            },
        ]

    def save_config(self, values: dict[str, Any], hermes_home: str) -> None:
        path = Path(hermes_home) / "mnemos.json"
        current = {}
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                current = loaded
        except Exception:
            pass
        for key in ("owner", "endpoint"):
            if values.get(key):
                current[key] = values[key]
        path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")


def register(ctx) -> None:
    """Called by Hermes memory provider discovery."""
    ctx.register_memory_provider(MnemosProvider())
