"""Async post-turn story recorder (场记层) to lock canonical story facts and prevent self-contradiction.

Runs off the critical reply path (inside MemoryWorker, or after sync run_pipeline), reusing MEMORY_LLM_MODEL.
Ordinary non-story chat turns are filtered out cheaply in pure Python with zero LLM calls and zero contamination of
the user's own event_memories.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import OrderedDict
from typing import Any

from ai import persona_policy
from ai.aux_llm import AuxLLM, AuxLLMConfig, AuxLLMError
from ai.memory_model import _bigrams
from ai.persona import PersonaCore
from ai.settings import env_float, env_str
from ai.story_store import StoryStore, current_act_entry, effective_mode, pace_params, story_lock, story_pace

logger = logging.getLogger("violet.story")

# Universal concern / emotion / tension keywords that may signal a turn touched the active storyline
# (persona-specific plot nouns are intentionally excluded; _content_overlap() matches the active arc itself)
_SIGNAL_RE = re.compile(
    r"(怎么了|不对劲|有心事|发生什么事?|遇到什么事|还好吗|别怕|没事吧|是不是有事|我陪你|站你这边|我帮你|撑腰|别理他们|"
    r"心不在焉|心里[^，。！？\n]{0,5}乱|有啥事|有什么事|走神|小情绪|闷闷|"
    r"家里|电话|短信|秘密|真相|瞒着|不想聊|别提|换个话题|"
    r"委屈|发抖|红了眼|难过|崩溃|硬撑|压力|决定|答应|拒绝|解决|放心|松了?口气)"
)

_DISENGAGE_RE = re.compile(
    r"(别聊这个|不想聊这个|别演了|太狗血|换个话题|别提家里|别提这事|不想听这个)"
)

# Explicit past-tense final action / closure announcements (used for proactive story detection and LLM-failure climax fallback)
_RESOLVED_ACTION_RE = re.compile(
    r"(?:已经|全都?|都|终于|总算|彻底|当面|直接|正式)?"
    r"(?:发出去了|发过去了|回绝了|拒绝了|推掉了|说清楚了|讲清楚了|谈妥了|澄清了|彻底解决了|"
    r"解决了|翻篇了|尘埃落定了|落定了|断干净了|划清界限了|拒绝发出去|都回绝|都推掉|决定留下来了|不再走了)"
)
_UNRESOLVED_PENDING_RE = re.compile(
    r"(还没|还没有|尚未|准备|打算|要不要|能不能|怎么拒绝|怎么回绝|不敢|明天|后天|周六|周日|周末|下周|到时候|等见面|再决定|先拖着)"
)

_PROACTIVE_SEEN_MAX = 256
_PROACTIVE_SEEN: OrderedDict[tuple[Any, ...], bool] = OrderedDict()


def _memory_model_name() -> str:
    return env_str("MEMORY_LLM_MODEL", "").strip() or env_str("CHAT_LLM_MODEL", "").strip()


def _recorder_fallback_model() -> str:
    return (
        env_str("MEMORY_LLM_FALLBACK_MODEL", "").strip()
        or env_str("CHAT_LLM_FALLBACK_MODEL", "").strip()
    )


def _recorder_aux(db) -> AuxLLM | None:
    model = _memory_model_name()
    if not model:
        return None
    pace_cfg = pace_params()
    timeout = max(45.0, min(120.0, env_float("LLM_REQUEST_TIMEOUT_SECONDS", 60.0)))
    fallback = _recorder_fallback_model()
    return AuxLLM(
        db,
        AuxLLMConfig(
            purpose="story_recorder",
            model=model,
            timeout_seconds=timeout,
            max_output_tokens=768,
            temperature=0.2,
            max_attempts=2,
            max_calls_per_day=max(12, int(pace_cfg["max_calls_per_day"]) * 3),
            max_tokens_per_day=30000,
            reasoning_effort="low",
            fallback_model=fallback if fallback != model else "",
        ),
    )


def _proactive_seen_key(db, arc: dict[str, Any], reply: str) -> tuple[Any, ...]:
    try:
        from ai import memory_scope
        scope = memory_scope.current()
    except Exception:                                       # noqa: BLE001
        scope = "main"
    raw_path = str(getattr(db, "db_path", "") or "").strip()
    db_key: Any = id(db) if (not raw_path or raw_path == ":memory:") else raw_path
    digest = hashlib.sha1((reply or "").strip().encode("utf-8")).hexdigest()[:16]
    return (db_key, scope, int(arc.get("id") or 0), str(arc.get("arc_key") or ""), str(arc.get("created_at") or ""), digest)


def _mark_proactive_seen(key: tuple[Any, ...]) -> None:
    _PROACTIVE_SEEN[key] = True
    _PROACTIVE_SEEN.move_to_end(key)
    while len(_PROACTIVE_SEEN) > _PROACTIVE_SEEN_MAX:
        _PROACTIVE_SEEN.popitem(last=False)


# Common character/everyday bigrams that appear in persona premises and must not false-trigger story detection
_GENERIC_PERSONA_BIGRAMS = frozenset({
    "高冷", "女神", "冰山", "冷淡", "冷漠", "疏离", "温柔", "安静", "笔记", "记本",
    "学校", "大学", "同学", "普通", "平时", "日常", "聊天", "消息", "手机", "对方",
})


# Common single CJK function/filler characters excluded from revealed-beat shorthand matching
_STOP_CJK_CHARS = frozenset(
    "的了是我你在他她它这那有和就不也都还没说看想做去来要会能把被让给对到从"
    "一二三两四五六七八九十百千个些只条次点里上中下前后左右大小多少好坏很太挺"
    "早晚刚才真假吧呢呀啊嘛哦吗么嗯哈诶唔啦咯喔可但而因所如果就只还又再更最"
    "别不要啥什么怎么为啥干嘛哪谁怎算估计好像似乎觉得知道其实原来本来已经正在"
)


def _content_chars(text: str) -> set[str]:
    return {ch for ch in (text or "") if "\u4e00" <= ch <= "\u9fff" and ch not in _STOP_CJK_CHARS}


def _content_overlap(arc: dict[str, Any], text: str) -> bool:
    grams = _bigrams(text or "") - _GENERIC_PERSONA_BIGRAMS
    if len(grams) < 2:
        return False
    revealed = arc.get("revealed_beats") or []
    specific_corpus = " ".join(
        [
            str(arc.get("title") or ""),
            str(arc.get("open_hook") or ""),
            str(arc.get("next_turn_brief") or ""),
            " ".join(arc.get("canon_beats") or []),
            " ".join(revealed),
        ]
    )
    specific_grams = _bigrams(specific_corpus) - _GENERIC_PERSONA_BIGRAMS
    if len(grams & specific_grams) >= 2:
        return True
    if revealed:
        # Catch natural Chinese shorthand follow-ups to the latest revealed hook (e.g. "少夹了张纸" -> "啥纸啊/夹书缝")
        last_chars = _content_chars(str(revealed[-1]))
        if len(last_chars & _content_chars(text)) >= 3:
            return True
    premise_grams = _bigrams(str(arc.get("premise") or "")) - _GENERIC_PERSONA_BIGRAMS
    return len(grams & premise_grams) >= 4


def might_touch_story(arc: dict[str, Any], user_message: str, assistant_reply: str) -> bool:
    """Cheap zero-LLM filter: returns True only if this turn plausibly engaged the active storyline."""
    combined = f"{user_message or ''}\n{assistant_reply or ''}"
    if _DISENGAGE_RE.search(user_message or ""):
        return True
    if _content_overlap(arc, combined):
        return True
    if _SIGNAL_RE.search(combined):
        return True
    return False


def _arc_full_corpus(arc: dict[str, Any]) -> str:
    outline = arc.get("outline") or {}
    return " ".join(
        [
            str(arc.get("title") or ""),
            str(arc.get("premise") or ""),
            str(arc.get("he_direction") or ""),
            str(arc.get("open_hook") or ""),
            str(arc.get("next_turn_brief") or ""),
            " ".join(outline.get("premise_cast") or []),
            " ".join(arc.get("canon_beats") or []),
            " ".join(arc.get("revealed_beats") or []),
        ]
    )


def _proactive_touches_story(arc: dict[str, Any], assistant_reply: str) -> bool:
    """Zero-LLM relevance filter for proactive messages against an active/climax story arc."""
    reply = (assistant_reply or "").strip()
    if not reply:
        return False
    if _content_overlap(arc, reply):
        return True
    grams = _bigrams(reply) - _GENERIC_PERSONA_BIGRAMS
    arc_corpus = _arc_full_corpus(arc)
    arc_grams = _bigrams(arc_corpus) - _GENERIC_PERSONA_BIGRAMS
    if len(grams & arc_grams) >= 2:
        return True
    reply_chars = _content_chars(reply)
    for anchor in (arc.get("title"), arc.get("open_hook"), *((arc.get("revealed_beats") or [])[-1:])):
        if anchor and len(reply_chars & _content_chars(str(anchor))) >= 3:
            return True
    if str(arc.get("status") or "") == "climax" and _RESOLVED_ACTION_RE.search(reply) and not _UNRESOLVED_PENDING_RE.search(reply):
        return True
    if _SIGNAL_RE.search(reply) and (len(grams & arc_grams) >= 1 or len(reply_chars & _content_chars(arc_corpus)) >= 2):
        return True
    return False


def _looks_like_resolution(arc: dict[str, Any], assistant_reply: str) -> bool:
    """Conservative deterministic detector for unambiguous climax resolution announcements (LLM-failure fallback)."""
    reply = (assistant_reply or "").strip()
    if not reply or not _RESOLVED_ACTION_RE.search(reply) or _UNRESOLVED_PENDING_RE.search(reply):
        return False
    grams = _bigrams(reply) - _GENERIC_PERSONA_BIGRAMS
    arc_grams = _bigrams(_arc_full_corpus(arc)) - _GENERIC_PERSONA_BIGRAMS
    overlap = len(grams & arc_grams)
    if overlap >= 2:
        return True
    return overlap >= 1 and bool(_SIGNAL_RE.search(reply))


def _fallback_resolve_summary(arc: dict[str, Any]) -> str:
    is_he = persona_policy.story_ending() == "he"
    he_dir = str(arc.get("he_direction") or "").strip()
    if he_dir and len(he_dir) <= 60:
        return he_dir
    title = str(arc.get("title") or "这件事").strip()
    return (
        f"和对方一起温暖渡过了「{title}」"
        if is_he
        else f"和对方一起经历了「{title}」并平稳收尾"
    )


def _recorder_messages(arc: dict[str, Any], core: PersonaCore, user_message: str, assistant_reply: str) -> list[dict[str, str]]:
    name = str((core.data.get("identity") or {}).get("name") or "Violet")
    cur_act = current_act_entry(arc)
    acts = (arc.get("outline") or {}).get("acts") or []
    ending_rule = (
        "5. resolved_now=true 仅在冲突/心结已经在本轮实质化解、走向温暖 Happy Ending 时才设；"
        if persona_policy.story_ending() == "he"
        else "5. resolved_now=true 仅在本条故事线的核心矛盾或悬念已经在本轮尘埃落定、自然收束（无论温暖化解还是留白收尾）时才设；"
    )
    system = (
        f"你是虚拟角色「{name}」的故事场记，负责把这一轮聊天里真正推进或坐实的剧情细节记进档案，防止以后吃书，并为下一轮准备简短导演便签。\n"
        "只输出一个 JSON 对象，不要输出任何额外文字：\n"
        '{"touched": bool, "new_revealed_beat": "她本轮亲口向对方吐露的新线索(无则空，<=48字)", '
        '"new_canon_detail": "仅限本条故事线内她即兴补充的具体情节事实/配角名/时间(无则空，<=48字，绝不记用户称呼/专业/年级等资料)", '
        '"user_stance": "对方对这件事的态度/建议/站队(有变化才写，<=80字)", '
        '"next_turn_brief": "下一轮聊天时她自然衔接当前大纲的简短提醒(无变化则空，<=65字)", '
        '"user_disengaged": bool, "ready_to_advance": bool, '
        '"resolved_now": bool, "resolved_summary": "若本轮故事线已收束，浓缩为1句共同回忆(<=55字，否则空)"}\n'
        "规则：\n"
        "1. 普通闲聊没沾边就输出 {\"touched\": false}；绝不把用户的真实生活记忆、现实人际关系或日常琐事（如对方提过的同学、室友、隔壁院女生、亲友来访等）混入或嫁接到虚构故事线的 open_hook、canon_beats 或 revealed_beats 中。\n"
        "2. new_canon_detail 与 new_revealed_beat 严格只记本条虚构故事线内的情节事实，绝不把用户的姓名/称呼/专业/年级/学校等静态个人资料或无关真实记忆写进 new_canon_detail，也绝不记录实际未发出的照片/截图/文件。\n"
        "3. 只记录本轮聊天原文里确实说出口的内容，不脑补没说过的新转折。\n"
        "4. user_disengaged=true 仅在用户明确表示不想聊这条剧情、反感或叫停时才设。\n"
        f"{ending_rule}"
        "若两人只是约好明天/周末再去处理、事情还没真正落地，不要把 resolved_now 或 ready_to_advance 设为 true；"
        "反之，若当前已处 climax（关键转折阶段）且她已明确说出并执行了最终决定/回绝/澄清/和解、核心矛盾已实质落地，"
        "请果断将 resolved_now 设为 true 并写清 resolved_summary，避免一直卡在 climax。\n"
        "6. 当对方在本轮主动表达关心或追问异常/“怎么了/为什么”时，绝不可在 next_turn_brief 里写压制互动或 0 信息糊弄的指令（如“若对方追问仍先遮掩/继续说没什么/岔开话题”）；应引导下一轮给出具体可接话的表层事实增量（留深层缘由后续展开），自然回应对方关心。\n"
        "7. 禁止原地复读与重演同一抉择：对照已有 canon_beats、revealed_beats 与 user_role，凡是她已经明确做过的表态、下过的决心或发出的拒绝/回应，绝不在 next_turn_brief 里安排她再次犹豫、重复表态或重演同一决定；next_turn_brief 应顺着已落地决定往前推进（交代余波、安心收尾或自然翻篇），与已有节点同义复述的内容也不要重复写入。"
    )
    payload = {
        "arc": {
            "title": arc.get("title"),
            "status": arc.get("status"),
            "current_act": f"{arc.get('current_act', 1)}/{len(acts)}" if acts else str(arc.get("current_act", 1)),
            "current_act_goal": cur_act if cur_act else None,
            "premise": arc.get("premise"),
            "open_hook": arc.get("open_hook"),
            "canon_beats": arc.get("canon_beats", [])[-4:],
            "revealed_beats": arc.get("revealed_beats", [])[-4:],
            "user_role": arc.get("user_role", ""),
        },
        "turn": {
            "user": (user_message or "")[:600],
            "assistant": (assistant_reply or "")[:800],
        },
    }
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _proactive_recorder_messages(arc: dict[str, Any], core: PersonaCore, assistant_reply: str) -> list[dict[str, str]]:
    name = str((core.data.get("identity") or {}).get("name") or "Violet")
    cur_act = current_act_entry(arc)
    acts = (arc.get("outline") or {}).get("acts") or []
    ending_rule = (
        "3. resolved_now=true：若这条主动消息已明确宣布她做出了最终行动或核心冲突已落地化解（例如已发出拒绝/已回绝联姻转学/已当面说清澄清/风波彻底翻篇），必须设 resolved_now=true 并浓缩成1句温暖共同回忆 resolved_summary；若只是试探、担心或约好以后再处理则设 false。"
        if persona_policy.story_ending() == "he"
        else "3. resolved_now=true：若这条主动消息已明确宣布她做出了最终行动或核心矛盾已尘埃落定（例如已发出拒绝/已当面说清/风波彻底翻篇），必须设 resolved_now=true 并写清 resolved_summary；若尚未落地则设 false。"
    )
    system = (
        f"你是虚拟角色「{name}」的故事场记。下面是她刚发给对方的一条【主动消息】（本轮尚无用户回复）。\n"
        "请判断这条主动消息是否推进或收束了当前正在进行的故事线，并只输出一个 JSON 对象，不要输出任何额外文字：\n"
        '{"touched": bool, "new_revealed_beat": "她在这条主动消息里亲口告知对方的新进展/最终行动(无则空，<=48字)", '
        '"new_canon_detail": "仅限本条故事线内坐实的新情节事实(无则空，<=48字)", '
        '"next_turn_brief": "下一轮聊天衔接提醒(无变化则空，<=65字；严禁安排重复演绎她已做过或已宣布的决定)", '
        '"resolved_now": bool, "resolved_summary": "若本条故事线已随此消息收束，浓缩为1句共同回忆(<=55字，否则空)"}\n'
        "规则：\n"
        "1. 普通日常问候、生活小事或未涉及当前故事线的消息一律输出 {\"touched\": false}。\n"
        "2. 只记录原文里确实说出口的内容，不脑补、不记录实际未发出的照片/截图/文件。\n"
        f"{ending_rule}\n"
        "4. 禁止原地复读与重演同一抉择：已宣布做出的表态或决定，next_turn_brief 只能引导顺势承接余波或翻篇，绝不可要求再演一遍同样的决定。"
    )
    payload = {
        "arc": {
            "title": arc.get("title"),
            "status": arc.get("status"),
            "current_act": f"{arc.get('current_act', 1)}/{len(acts)}" if acts else str(arc.get("current_act", 1)),
            "current_act_goal": cur_act if cur_act else None,
            "premise": arc.get("premise"),
            "he_direction": arc.get("he_direction", ""),
            "open_hook": arc.get("open_hook"),
            "canon_beats": arc.get("canon_beats", [])[-4:],
            "revealed_beats": arc.get("revealed_beats", [])[-4:],
            "user_role": arc.get("user_role", ""),
        },
        "proactive_message": (assistant_reply or "")[:800],
    }
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def record_proactive_turn(
    db,
    assistant_reply: str,
    core: PersonaCore | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Safely & idempotently record story progress or resolution announced in an outbound proactive message.

    Designed to be called from ProactiveScheduler._after_proactive_sent (wrapped in try/except).
    Only inspects active / climax arcs (never promotes seeded arcs unilaterally and never bumps turns_engaged).
    """
    with story_lock(db):
        core = core or PersonaCore.load()
        if effective_mode(core) == "off":
            return {"outcome": "off"}
        reply = (assistant_reply or "").strip()
        if not reply:
            return {"outcome": "empty_reply"}

        store = StoryStore(db)
        arc = store.active_arc()
        if not arc:
            return {"outcome": "no_active_arc"}
        if str(arc.get("status") or "") not in ("active", "climax"):
            return {"outcome": "skipped_seeded", "arc_id": arc["id"]}

        seen_key = _proactive_seen_key(db, arc, reply)
        if seen_key in _PROACTIVE_SEEN:
            return {"outcome": "duplicate_proactive", "arc_id": arc["id"]}

        if not _proactive_touches_story(arc, reply):
            return {"outcome": "skipped_unrelated", "arc_id": arc["id"]}

        llm = _recorder_aux(db)
        if llm is None:
            return {"outcome": "no_model", "arc_id": arc["id"]}

        engaged = int(arc.get("turns_engaged") or 0)

        def _try_climax_fallback(reason: str) -> dict[str, Any]:
            if str(arc.get("status") or "") == "climax" and engaged >= 1 and _looks_like_resolution(arc, reply):
                resolved = store.resolve_arc(
                    arc["id"],
                    _fallback_resolve_summary(arc),
                    final_beat=reply[:75],
                    boost_mood=True,
                    now=now,
                )
                _mark_proactive_seen(seen_key)
                return {
                    "outcome": "resolved",
                    "arc_id": arc["id"],
                    "arc": resolved,
                    "used_llm": False,
                    "fallback": reason,
                }
            return {"outcome": reason, "arc_id": arc["id"]}

        if not llm.budget_left():
            return _try_climax_fallback("budget")

        try:
            out = llm.complete_json(_proactive_recorder_messages(arc, core, reply))
        except AuxLLMError as exc:
            logger.debug("[story_recorder:proactive] skipped: %s", exc)
            fb = _try_climax_fallback("llm_error")
            if fb["outcome"] == "llm_error":
                fb["error"] = str(exc)[:120]
            return fb

        if not isinstance(out, dict):
            return {"outcome": "invalid", "arc_id": arc["id"]}

        _mark_proactive_seen(seen_key)

        if out.get("touched") is not True:
            return {"outcome": "not_touched", "arc_id": arc["id"]}

        rev = str(out.get("new_revealed_beat") or "").strip()
        canon = str(out.get("new_canon_detail") or "").strip()
        next_brief = str(out.get("next_turn_brief") or "").strip()
        resolved_summary = str(out.get("resolved_summary") or "").strip()
        # Never silently resolve an arc the user never participated in (turns_engaged == 0).
        resolved_now = bool(out.get("resolved_now")) and engaged >= 1

        if resolved_now:
            final_beat = rev or canon or reply[:75]
            resolved = store.resolve_arc(
                arc["id"],
                resolved_summary or _fallback_resolve_summary(arc),
                final_beat=final_beat,
                boost_mood=True,
                now=now,
            )
            return {"outcome": "resolved", "arc_id": arc["id"], "arc": resolved, "used_llm": True}

        if not (rev or canon or next_brief):
            return {
                "outcome": "not_touched",
                "arc_id": arc["id"],
            }

        updated = store.append_update(
            arc["id"],
            canon_beat=canon or None,
            revealed_beat=rev or None,
            next_turn_brief=next_brief or None,
            now=now,
        )
        return {
            "outcome": "recorded",
            "arc_id": arc["id"],
            "status": (updated or {}).get("status"),
            "arc": updated,
            "used_llm": True,
        }


def record_turn(db, user_message: str, assistant_reply: str, *, core: PersonaCore | None = None,
                now: str | None = None) -> dict[str, Any]:
    """Inspect one completed turn and update the active story arc (if any). Returns outcome dict."""
    with story_lock(db):
        core = core or PersonaCore.load()
        if effective_mode(core) == "off":
            return {"outcome": "off"}
        if not (assistant_reply or "").strip():
            return {"outcome": "empty_reply"}

        store = StoryStore(db)
        arc = store.active_arc()
        if not arc:
            return {"outcome": "no_active_arc"}

        # Explicit user rejection short-circuits without spending an LLM call
        if _DISENGAGE_RE.search(user_message or ""):
            store.abandon_arc(arc["id"], reason="用户表示不想继续聊这条剧情", now=now)
            return {"outcome": "abandoned_by_user", "arc_id": arc["id"]}

        if not might_touch_story(arc, user_message, assistant_reply):
            return {"outcome": "skipped_unrelated", "arc_id": arc["id"]}

        llm = _recorder_aux(db)
        if llm is None:
            return {"outcome": "no_model", "arc_id": arc["id"]}

        def _try_climax_fallback(reason: str, err_text: str = "") -> dict[str, Any]:
            if (
                str(arc.get("status") or "") == "climax"
                and int(arc.get("turns_engaged") or 0) >= 1
                and might_touch_story(arc, user_message, "")
                and _looks_like_resolution(arc, assistant_reply)
            ):
                resolved = store.resolve_arc(
                    arc["id"],
                    _fallback_resolve_summary(arc),
                    final_beat=(assistant_reply or "").strip()[:75],
                    boost_mood=True,
                    now=now,
                )
                return {
                    "outcome": "resolved",
                    "arc_id": arc["id"],
                    "arc": resolved,
                    "used_llm": False,
                    "fallback": reason,
                }
            res: dict[str, Any] = {"outcome": reason, "arc_id": arc["id"]}
            if err_text:
                res["error"] = err_text[:120]
            return res

        if not llm.budget_left():
            return _try_climax_fallback("budget")

        try:
            out = llm.complete_json(_recorder_messages(arc, core, user_message, assistant_reply))
        except AuxLLMError as exc:
            logger.debug("[story_recorder] skipped: %s", exc)
            return _try_climax_fallback("llm_error", str(exc))

        if not isinstance(out, dict):
            return {"outcome": "invalid", "arc_id": arc["id"]}

        if out.get("user_disengaged") is True:
            updated = store.append_update(arc["id"], turns_ignored_delta=1, now=now)
            if updated and int(updated.get("turns_ignored") or 0) >= 3:
                store.abandon_arc(arc["id"], reason="连续多次未承接，温和淡出", now=now)
                return {"outcome": "abandoned_ignored", "arc_id": arc["id"]}
            return {"outcome": "disengaged", "arc_id": arc["id"]}

        if out.get("touched") is not True:
            return {"outcome": "not_touched", "arc_id": arc["id"]}

        rev = str(out.get("new_revealed_beat") or "").strip()
        canon = str(out.get("new_canon_detail") or "").strip()
        stance = str(out.get("user_stance") or "").strip()
        next_brief = str(out.get("next_turn_brief") or "").strip()
        resolved_now = bool(out.get("resolved_now")) and arc["status"] in ("active", "climax")
        resolved_summary = str(out.get("resolved_summary") or "").strip()

        if resolved_now:
            final_beat = rev or canon or None
            resolved = store.resolve_arc(
                arc["id"],
                resolved_summary or f"和对方一起温暖渡过了「{arc['title']}」",
                final_beat=final_beat,
                boost_mood=True,
                now=now,
            )
            return {"outcome": "resolved", "arc_id": arc["id"], "arc": resolved}

        # Only count engagement and auto-promote seeded -> active when the user actually engaged AND a beat was revealed
        # (never promote unilaterally on an unprompted assistant hint, and never bypass StoryDirector._stage_allows_advance()
        # via ready_to_advance when rev is empty).
        user_engaged = bool(stance) or might_touch_story(arc, user_message, "")
        next_status = None
        next_act = None
        if arc["status"] == "seeded" and rev and user_engaged:
            next_status = "active"
            acts = (arc.get("outline") or {}).get("acts") or []
            if int(arc.get("current_act") or 1) == 1 and len(acts) >= 2:
                next_act = 2

        updated = store.append_update(
            arc["id"],
            canon_beat=canon or None,
            revealed_beat=rev or None,
            user_role=stance or None,
            status=next_status,
            current_act=next_act,
            next_turn_brief=next_brief or None,
            turns_engaged_delta=1 if user_engaged else 0,
            reset_ignored=user_engaged,
            advanced=bool(next_status),
            now=now,
        )
        return {
            "outcome": "recorded",
            "arc_id": arc["id"],
            "promoted": bool(next_status),
            "user_engaged": user_engaged,
            "ready_to_advance": bool(out.get("ready_to_advance")) and user_engaged,
            "turns_engaged": int((updated or {}).get("turns_engaged") or 0),
            "status": (updated or {}).get("status"),
        }


def after_turn(db, user_message: str, assistant_reply: str, *, core: PersonaCore | None = None,
               now: str | None = None) -> dict[str, Any]:
    """Post-reply hook: run story recorder, then let StoryDirector check chat-driven progression."""
    with story_lock(db):
        core = core or PersonaCore.load()
        if effective_mode(core) == "off":
            return {"outcome": "off"}
        rec = record_turn(db, user_message, assistant_reply, core=core, now=now)
        rec_outcome = rec.get("outcome")
        if rec_outcome in ("resolved", "abandoned_by_user", "abandoned_ignored"):
            return {"recorder": rec, "director": {"outcome": "skipped_terminal"}}
        # Never double-advance in a single turn when record_turn already promoted seeded -> active (Act 1 -> Act 2).
        if rec.get("promoted"):
            return {"recorder": rec, "director": {"outcome": "promoted_this_turn"}}
        # Only allow chat-driven progression when checking auto-start (no_active_arc) or this turn engaged the arc.
        if rec_outcome not in ("no_active_arc", "recorded"):
            return {"recorder": rec, "director": {"outcome": "skipped_untouched"}}
        if rec_outcome == "recorded" and not rec.get("user_engaged"):
            return {"recorder": rec, "director": {"outcome": "skipped_unengaged"}}
        try:
            from ai.story_director import StoryDirector
            director = StoryDirector(db, core=core)
            dir_out = director.maybe_advance_after_chat(
                ready_hint=bool(rec.get("ready_to_advance")),
                now_iso=now,
            )
            return {"recorder": rec, "director": dir_out}
        except Exception as exc:                                # noqa: BLE001
            logger.debug("[story] post-turn director skipped: %s", exc)
            return {"recorder": rec, "director": {"outcome": "error", "error": str(exc)[:120]}}
