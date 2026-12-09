"""Layer 1 hybrid pre-turn decision engine (回合决断层) for Violet (Option A).

Separates cool-headed plot/state/tool decision making from in-character dialogue writing:
  * ``off``    : disabled (rely only on full outline + async post-turn StoryRecorder/StoryDirector).
  * ``smart``  : (default, Option A) zero extra latency on ordinary casual chat; synchronously runs a
                 lightweight Layer 1 JSON decision before ChatAgent when an active story arc is engaged,
                 at climax, or on complex multi-intent turns.
  * ``always`` : synchronously runs Layer 1 before every chat turn.

Safety & performance guarantees:
  * Hard per-call timeout (``VIOLET_DECISION_TIMEOUT_SECONDS``, default 15s, max_attempts=1): any timeout
    or relay hiccup gracefully falls back to single-call ChatAgent without ever stalling or failing a reply.
  * Soft tool hints ONLY: Layer 1 suggests tools from the real offered tool list, while ChatAgent keeps full
    native function-calling autonomy (avoiding V26 IntentAgent tool-starvation regressions).
  * Volatile tail injection ONLY: the short decision note is injected at the volatile tail before SAID_NOW,
    keeping the stable system prompt prefix cache intact.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any

from ai import persona_policy
from ai.aux_llm import AuxLLM, AuxLLMConfig, AuxLLMError
from ai.memory_model import classify_reply, nothing_to_remember
from ai.persona import PersonaCore
from ai.settings import env_float, env_int, env_str
from ai.story_recorder import might_touch_story
from ai.story_store import (
    StoryStore,
    TURN_DECISION_HEADER,
    current_act_entry,
    effective_mode,
)

logger = logging.getLogger("violet.decision")

DECISION_MODES = ("off", "smart", "always")

# Multi-intent / tool + emotion patterns that benefit from pre-turn planning even without an active story hit
_COMPLEX_INTENT_RE = re.compile(
    r"(提醒我|定个闹钟|查一下|搜一下|帮我找|课表|画一张|画个|改一下图|之前说过|还记得吗|答应过|以后怎么办|怎么选)"
)

_CLOSING_RE = re.compile(
    r"(?:晚安|早点睡|去睡了|先睡了|睡了哈|拜拜|再见|先忙了|去忙了|回头聊|回聊|下次聊|明天见|早八见|先撤了|88|886)"
)

# High-sensitivity / boundary / identity / strong-emotion cues that should never be fast-skipped
_HIGH_SENSITIVITY_RE = re.compile(
    r"(不舒服|别问了?|别提|换个话题|不想聊|别演了|真人|机器人|\bai\b|人工智能|"
    r"生气|讨厌|烦死|吵架|分手|表白|喜欢你|难过|不开心|崩溃|哭了?|委屈|心事|"
    r"陪着你|别担心|别怕|没事吧|怎么了|怎么想|怎么选|决定|答应|拒绝|撑腰)",
    re.I,
)

# Short everyday greetings / phatic replies that do not need a synchronous Layer 1 LLM round-trip
_SHORT_CASUAL_PHRASES = frozenset({
    "在吗", "在不在", "干啥", "干啥呢", "在干啥", "干嘛", "干嘛呢", "在干嘛", "忙啥", "忙啥呢", "在忙吗", "忙吗",
    "早", "早安", "早上好", "上午好", "中午好", "下午好", "晚上好", "午安", "晚安",
    "这么早", "起这么早", "起得好早", "好早", "还没睡", "睡了吗", "睡了没",
    "吃了吗", "吃饭了吗", "吃饭没", "下课了吗", "下班了吗",
    "你好", "嗨", "哈喽", "hello", "hi", "hey", "yo",
    "支持你", "加油", "辛苦了", "没事", "没事儿", "没关系", "不用谢", "不客气",
    "谢谢", "谢谢你", "感谢", "多谢", "好吧", "行吧", "好呀", "好哒", "好滴",
    "可以", "可以呀", "没问题", "还行", "还好", "还好吧", "挺好的", "真好",
    "不错", "不错呀", "厉害", "笑死", "笑死我了", "哈哈我也是", "我也是",
    "确实", "有道理", "懂了", "明白了", "知道了", "收到", "了解",
    "是吗", "真的吗", "真的假的", "然后呢", "还有呢", "拍拍你", "抱抱", "摸摸头",
})
_PUNCT_STRIP_RE = re.compile(r"[\s，。！？,.!?~～…、]+")
_TRAIL_PARTICLE_RE = re.compile(r"[呀啊呢吧啦哦哈噢滴哒]+$")

# Sliding-window timeout circuit breaker for fallback (non-dedicated) decision models
_CB_LOCK = threading.Lock()
_CB_WINDOW_SECONDS = 15 * 60.0
_CB_COOLDOWN_SECONDS = 15 * 60.0
_CB_CONSECUTIVE_LIMIT = 2
_CB_STATE: dict[str, Any] = {
    "timeout_times": [],
    "open_until": 0.0,
}
_monotonic = time.monotonic

SEEDED_PROBE_EVERY_TURNS = 5


def reset_circuit_breaker() -> None:
    """Reset the timeout circuit breaker state (used by tests)."""
    with _CB_LOCK:
        _CB_STATE["timeout_times"] = []
        _CB_STATE["open_until"] = 0.0


def _has_dedicated_decision_model() -> bool:
    return bool(env_str("VIOLET_DECISION_MODEL", "").strip())


def _circuit_open() -> bool:
    if _has_dedicated_decision_model():
        return False
    now = _monotonic()
    with _CB_LOCK:
        return now < float(_CB_STATE["open_until"] or 0.0)


def _record_decision_timeout() -> None:
    if _has_dedicated_decision_model():
        return
    now = _monotonic()
    with _CB_LOCK:
        cutoff = now - _CB_WINDOW_SECONDS
        times = [t for t in _CB_STATE["timeout_times"] if t >= cutoff]
        times.append(now)
        if len(times) >= _CB_CONSECUTIVE_LIMIT:
            _CB_STATE["timeout_times"] = []
            _CB_STATE["open_until"] = now + _CB_COOLDOWN_SECONDS
            logger.warning(
                "[turn_decision] %d consecutive timeouts within %dm on shared model; skipping Layer 1 for %dm",
                _CB_CONSECUTIVE_LIMIT,
                int(_CB_WINDOW_SECONDS // 60),
                int(_CB_COOLDOWN_SECONDS // 60),
            )
        else:
            _CB_STATE["timeout_times"] = times


def _record_decision_success() -> None:
    with _CB_LOCK:
        _CB_STATE["timeout_times"] = []


def decision_mode() -> str:
    raw = (env_str("VIOLET_DECISION_MODE", "smart") or "smart").strip().lower()
    return raw if raw in DECISION_MODES else "smart"


def decision_model_name() -> str:
    return (
        env_str("VIOLET_DECISION_MODEL", "").strip()
        or env_str("MEMORY_LLM_MODEL", "").strip()
        or env_str("CHAT_LLM_MODEL", "").strip()
    )


def _recent_messages(db, limit: int = 4) -> list[dict[str, str]]:
    from ai import context_cut
    rows = context_cut.owner_rows(db.get_recent_messages(limit=limit))
    out: list[dict[str, str]] = []
    for r in rows[-limit:]:
        content = str(r.get("content") or "").replace("\n", " ").strip()[:160]
        if content:
            out.append({"role": "user" if r.get("role") == "user" else "assistant", "content": content})
    return out


def _recent_assistant_texts(db, limit: int = 2) -> list[str]:
    from ai import context_cut
    rows = context_cut.owner_rows(db.get_recent_messages(limit=10))
    out: list[str] = []
    for r in reversed(rows):
        if r.get("role") != "user":
            text = str(r.get("content") or "").strip()
            if text:
                out.append(text)
                if len(out) >= limit:
                    break
    return out


def _last_assistant_text(db) -> str:
    texts = _recent_assistant_texts(db, limit=1)
    return texts[0] if texts else ""


def _is_closing_or_ack(msg: str) -> bool:
    text = (msg or "").strip()
    if not text:
        return True
    if _CLOSING_RE.search(text):
        return True
    if classify_reply(text) == "disengaged":
        return True
    if nothing_to_remember(text):
        return True
    return False


def _is_mundane_short_chat(msg: str) -> bool:
    """Fast zero-LLM heuristic for short casual greetings/acks with no tool or high-sensitivity cues."""
    text = (msg or "").strip()
    if not text:
        return True
    if _COMPLEX_INTENT_RE.search(text) or _HIGH_SENSITIVITY_RE.search(text):
        return False
    if _is_closing_or_ack(text):
        return True
    cleaned = _PUNCT_STRIP_RE.sub("", text.lower())
    if not cleaned:
        return True
    if len(cleaned) <= 10:
        if cleaned in _SHORT_CASUAL_PHRASES:
            return True
        trimmed = _TRAIL_PARTICLE_RE.sub("", cleaned)
        if trimmed and trimmed in _SHORT_CASUAL_PHRASES:
            return True
        if len(cleaned) > 1 and cleaned[-1] == "嘛" and cleaned[:-1] in _SHORT_CASUAL_PHRASES:
            return True
    return False


def _should_probe_seeded(db, arc: dict[str, Any], msg: str) -> bool:
    if str(arc.get("status") or "") != "seeded":
        return False
    if arc.get("revealed_beats"):
        return False
    if int(arc.get("turns_engaged") or 0) != 0:
        return False
    if _is_closing_or_ack(msg):
        return False
    created_raw = str(arc.get("created_at") or "").strip()
    if not created_raw:
        return False
    from ai import context_cut
    rows = db.fetch_all(
        "SELECT content FROM messages WHERE role = 'user' AND created_at > ? AND created_at >= ? ORDER BY id ASC",
        (created_raw, context_cut.owner_floor()),
    )
    prior = [str(r.get("content") or "").strip() for r in rows]
    substantive = [t for t in prior if not _is_closing_or_ack(t)]
    if prior and prior[-1] == (msg or "").strip():
        turn_num = len(substantive)
    else:
        turn_num = len(substantive) + 1
    return turn_num >= SEEDED_PROBE_EVERY_TURNS and turn_num % SEEDED_PROBE_EVERY_TURNS == 0


def _current_stage_info(db) -> tuple[int | None, str]:
    try:
        from ai.channels.context import current
        from ai import persona_templates as pt
        st = pt.stage(current().channel, db)
        if st is None:
            return None, ""
        return int(st.get("index") or 0), str(st.get("label") or "")
    except Exception:                                       # noqa: BLE001
        return None, ""


def _current_stage_label(db) -> str:
    return _current_stage_info(db)[1]


def should_decide(
    db,
    user_message: str,
    *,
    core: PersonaCore | None = None,
    active_arc: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Cheap zero-LLM gate deciding whether Layer 1 runs synchronously on this turn."""
    mode = decision_mode()
    if mode == "off":
        return False, "mode_off"
    core = core or PersonaCore.load()
    if core.is_ai or core.is_blank:
        return False, "disabled_persona"
    if not decision_model_name():
        return False, "no_model"
    if _circuit_open():
        return False, "timeout_circuit_open"
    msg = (user_message or "").strip()
    if not msg:
        return False, "empty_message"

    if mode == "always":
        if nothing_to_remember(msg) and not _COMPLEX_INTENT_RE.search(msg) and not _HIGH_SENSITIVITY_RE.search(msg):
            return False, "mundane_fast_path"
        return True, "mode_always"

    # mode == "smart" (Option A)
    if effective_mode(core) != "off":
        arc = active_arc if active_arc is not None else StoryStore(db).active_arc()
        if arc:
            if might_touch_story(arc, msg, ""):
                return True, "story_climax" if arc.get("status") == "climax" else "story_signal"
            if _is_mundane_short_chat(msg):
                return False, "mundane_fast_path"
            if arc.get("status") == "climax":
                if _HIGH_SENSITIVITY_RE.search(msg) or _COMPLEX_INTENT_RE.search(msg):
                    return True, "story_climax"
                for recent_reply in _recent_assistant_texts(db, limit=2):
                    if might_touch_story(arc, "", recent_reply):
                        return True, "story_climax"
                return False, "mundane_fast_path"
            if int(arc.get("turns_engaged") or 0) > 0:
                for recent_reply in _recent_assistant_texts(db, limit=2):
                    if might_touch_story(arc, "", recent_reply):
                        return True, "story_continuation"
            if _should_probe_seeded(db, arc, msg):
                return True, "seeded_periodic_probe"

    return False, "mundane_fast_path"


def available_tool_hints(db, direct_tools: list[str] | None = None) -> list[str]:
    """Return real tool names currently available to ChatAgent so Layer 1 only suggests valid tools."""
    from ai import mood, stickers
    from ai.images.service import images_enabled

    names: list[str] = ["query_memory", "set_reminder", "cancel_reminder"]
    if mood.enabled():
        names.append("note_feeling")
    if stickers.enabled() and db.fetch_one("SELECT 1 FROM stickers WHERE enabled = 1 LIMIT 1"):
        names.append("find_stickers")
    if images_enabled():
        names.append("create_image")
    for t in (direct_tools or []):
        s = str(t or "").strip()
        if s and s not in names:
            names.append(s)
    return names[:30]


def format_decision_note(decision: dict[str, Any]) -> str:
    """Render Layer 1 structured JSON decision into a lean volatile director brief for Layer 2 ChatAgent."""
    if not isinstance(decision, dict):
        return ""
    lines: list[str] = []
    tone = str(decision.get("emotion_tone") or "").strip()[:40]
    char_note = str(decision.get("character_note") or "").strip()[:55]
    if tone or char_note:
        combined = f"{tone}（{char_note}）" if (tone and char_note) else (tone or char_note)
        lines.append(f"- 情绪与反差：{combined}")
    plan = str(decision.get("response_plan") or "").strip()[:100]
    if plan:
        lines.append(f"- 本轮推进策略：{plan}")
    limit = str(decision.get("reveal_limit") or "").strip()[:75]
    if limit:
        lines.append(f"- 信息增量与边界：{limit}")
    tools = [str(t).strip() for t in (decision.get("suggested_tools") or []) if str(t).strip()]
    tool_reason = str(decision.get("tool_reason") or "").strip()[:60]
    if tools:
        why = f"（{tool_reason}）" if tool_reason else ""
        lines.append(f"- 工具建议：可优先考虑调用 {'、'.join(tools[:3])}{why}；若回复中需要其他工具仍可自行调用。")
    if not lines:
        return ""
    body = "\n".join(lines)
    return (
        f"{TURN_DECISION_HEADER}\n"
        f"{body}\n"
        "规则：消化后完全用角色自己的自然口吻聊天（每次1-3条短消息，别每句重复称呼对方，别每句都用“……”开头），"
        "对方追问时必须给出具体可接话的表层事实增量，绝不反复回“没什么/以后再说”空转或冷漠甩“不想聊”；"
        "未实际调用发图工具成功前不要声称已发出或发送照片/图片/截图/文件，绝不照念以上文字，也不提“大纲/决断/策略/工具”。"
    )


def decide_turn(
    db,
    user_message: str,
    *,
    direct_tools: list[str] | None = None,
    core: PersonaCore | None = None,
    prechecked: tuple[bool, str] | None = None,
) -> dict[str, Any]:
    """Run Layer 1 pre-turn decision if gated on; returns structured decision + volatile note."""
    core = core or PersonaCore.load()
    arc = StoryStore(db).active_arc() if effective_mode(core) != "off" else None
    run_flag, reason = prechecked if prechecked is not None else should_decide(
        db, user_message, core=core, active_arc=arc
    )
    if not run_flag:
        return {"ran": False, "reason": reason, "note": ""}

    if _circuit_open():
        return {"ran": False, "reason": "timeout_circuit_open", "note": ""}

    model = decision_model_name()
    if not model:
        return {"ran": False, "reason": "no_model", "note": ""}

    timeout = max(3.0, min(120.0, env_float("VIOLET_DECISION_TIMEOUT_SECONDS", 15.0)))
    max_calls = max(0, env_int("VIOLET_DECISION_MAX_CALLS_PER_DAY", 120))
    llm = AuxLLM(
        db,
        AuxLLMConfig(
            purpose="turn_decision",
            model=model,
            timeout_seconds=timeout,
            max_output_tokens=640,
            temperature=0.25,
            max_attempts=1,
            max_calls_per_day=max_calls,
            max_tokens_per_day=80000,
            reasoning_effort="low",
        ),
    )
    if not llm.budget_left():
        return {"ran": False, "reason": "budget", "note": ""}

    offered_tools = available_tool_hints(db, direct_tools)
    ident = core.data.get("identity") or {}
    rel = core.data.get("relation") or {}
    stage_idx, stage_label = _current_stage_info(db)
    persona_brief = {
        "name": ident.get("name") or "Violet",
        "relation": rel.get("label") or "",
        "stage": stage_label,
        "origin": core.origin_for_stage(stage_idx)[:120],
        "personality": core.personality_for_stage(stage_idx)[:2],
    }

    arc_brief = None
    if arc:
        cur_act = current_act_entry(arc)
        acts = (arc.get("outline") or {}).get("acts") or []
        arc_brief = {
            "title": arc.get("title"),
            "status": arc.get("status"),
            "current_act": arc.get("current_act", 1),
            "total_acts": len(acts),
            "premise": arc.get("premise"),
            "current_act_detail": cur_act,
            "future_acts_preview": [
                {"act": a["act"], "stage": a["stage"], "title": a["title"]}
                for a in acts
                if int(a.get("act") or 0) > int(arc.get("current_act") or 1)
            ],
            "canon_beats": (arc.get("canon_beats") or [])[-4:],
            "revealed_beats": (arc.get("revealed_beats") or [])[-4:],
            "open_hook": arc.get("open_hook"),
            "user_role": arc.get("user_role"),
            "he_direction": arc.get("he_direction"),
        }

    id_line = persona_policy.turn_decision_identity_line(core)
    identity_clause = f"身份规则：{id_line}\n" if id_line else ""
    rules_line = persona_policy.story_director_rules()
    resolve_action = "resolve_he" if persona_policy.story_ending() == "he" else "resolve_arc"
    system = (
        "你是虚拟伴侣对话的第一层【回合决断导演】。你【不直接和用户说话】，只做冷静快速的局势判断，"
        "供第二层【聊天模型】照着演戏，防止聊天模型忘大纲、提前剧透、人设跑偏或漏用关键工具。\n"
        f"{rules_line}\n"
        f"{identity_clause}"
        "剧情与反谜语人硬规则：严禁提前剧透 future_acts_preview 里尚未发生的后续章节，但也绝不允许为了防剧透而要求回复 0 信息空转；"
        "没准备提剧情就彻底不提，绝不写“继续嘴硬说没什么/先遮掩/以后再说”或“装走神钓追问”；"
        "一旦对方追问“怎么了/发生什么了/为什么”，本轮 response_plan 必须给出具体可接话的表层事实增量（可把深层原因留待后续自然展开），既不一次性全剧透，也不糊弄或冷漠拒聊；"
        "若对方此刻在聊普通日常或换了话题，必须优先顺着对方聊、绝不强行把话题拽回剧情；"
        "当 trigger_reason 为 seeded_periodic_probe 且 active_arc.status 为 seeded、当前气氛自然时，"
        "可选择 act_action='reveal_hint'，顺着聊天自然带出一个清晰具体的表层事实或小念头，绝不搞欲言又止。\n"
        "response_plan 写法红线：\n"
        "1. 严禁在 response_plan 或 character_note 中规定小说式物理动作/舞台指令（如“攥着发绳/按灭屏幕/低头看手机/指尖发凉/红着眼眶”等第三人称或文字剧动作描写），微信聊天只靠自然口语、停顿和措辞传达情绪。\n"
        "2. 写 response_plan 前先核对 recent_chat，严禁重复最近几轮已经问过的收尾问句（例如刚问过“今晚还忙吗”，绝不再问“今晚还有事要忙吗”）。\n"
        "3. suggested_tools 只能从 available_tools 里挑选确实需要的工具名，不需要工具就输出空数组 []；"
        "仅在对方真心大夸/哄好或认真凶/嫌弃导致情绪明显波动时才建议 note_feeling，普通关心、客套寒暄或平淡对话不要建议它。\n"
        "只输出一个紧凑 JSON 对象：\n"
        '{"story_relevance": "none|subtle|direct", '
        f'"act_action": "hold|reveal_hint|advance_act|climax_push|{resolve_action}|pause_for_user", '
        '"emotion_tone": "本轮情绪基调(<=28字)", '
        '"character_note": "人设反差/语气微调提醒(<=40字，不写小说动作指令)", '
        '"response_plan": "本轮聊天怎么接、给出哪条具体表层事实或态度(<=75字，禁0信息糊弄与舞台动作)", '
        '"reveal_limit": "本轮可说清的表层事实与暂留后文的深层/后续幕(<=55字，禁要求说没什么)", '
        '"suggested_tools": [], "tool_reason": "建议工具原因(不用则空，<=45字)"}'
    )
    payload = {
        "trigger_reason": reason,
        "persona": persona_brief,
        "active_arc": arc_brief,
        "recent_chat": _recent_messages(db, limit=4),
        "user_message": (user_message or "")[:600],
        "available_tools": offered_tools,
    }
    try:
        out = llm.complete_json([
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ])
    except AuxLLMError as exc:
        if "timeout" in str(exc).lower():
            _record_decision_timeout()
        logger.debug("[turn_decision] skipped on fallback: %s", exc)
        return {"ran": True, "outcome": "fallback", "reason": reason, "model": model, "error": str(exc)[:140], "note": ""}

    _record_decision_success()
    if not isinstance(out, dict):
        return {"ran": True, "outcome": "invalid", "reason": reason, "model": model, "note": ""}
    if not persona_policy.is_safe_story_draft(out):
        logger.warning("[turn_decision] rejected unsafe decision output")
        return {"ran": True, "outcome": "rejected_unsafe", "reason": reason, "model": model, "note": ""}

    allowed_set = set(offered_tools)
    raw_tools = out.get("suggested_tools")
    clean_tools = [
        str(t).strip()
        for t in (raw_tools if isinstance(raw_tools, list) else [])
        if str(t).strip() in allowed_set
    ][:3]

    clean_decision = {
        "story_relevance": str(out.get("story_relevance") or "none").strip().lower(),
        "act_action": str(out.get("act_action") or "hold").strip().lower(),
        "emotion_tone": str(out.get("emotion_tone") or "").strip()[:40],
        "character_note": str(out.get("character_note") or "").strip()[:55],
        "response_plan": str(out.get("response_plan") or "").strip()[:100],
        "reveal_limit": str(out.get("reveal_limit") or "").strip()[:75],
        "suggested_tools": clean_tools,
        "tool_reason": str(out.get("tool_reason") or "").strip()[:60] if clean_tools else "",
    }
    note = format_decision_note(clean_decision)
    return {
        "ran": True,
        "outcome": "ok",
        "reason": reason,
        "model": model,
        "decision": clean_decision,
        "note": note,
    }
