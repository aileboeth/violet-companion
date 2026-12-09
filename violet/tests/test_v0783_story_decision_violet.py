"""Regression tests for Violet v0.7.83 Story Engine / TurnDecision / AuxLLM fixes (#213, #217, #218, #219).

Covers:
1. P0 _safe_nested() bare-bu safety reminders vs strict unsafe redlines.
2. P0 AuxLLM dedicated turn_decision pool, _local_address proxy bypass, reasoning_effort,
   VIOLET_LLM_STREAM accumulation, and fallback_model.
3. P0 StoryDirector model priority, 120-180s timeout, fallback outline (is_fallback,
   deterministic premise_cast, non-empty next_turn_brief), and tick() 30m upgrade.
4. P0/P1 StoryDirector stage gating, current_date anti-future-weekday prompts, resolved-arc
   no-recycling markers, no persona-accessory prop spam, maybe_advance_after_chat post-stage_gated
   fix, and resolve_now now_iso forwarding.
5. P0 StoryStore ripe_seeded deadlock breaker & softened ellipsis guidance.
6. P0/P1 TurnDecision timeout circuit breaker, periodic seeded probe, 2-message story_continuation,
   reasoning_effort='low', and anti-stage-direction / anti-repeat-question prompts.
7. P1 StoryRecorder expanded _SIGNAL_RE & anti-contamination / anti-suppression prompts.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from openai import BadRequestError


def _fake_llm_factory(responses: list[str] | None = None, handler=None):
    queue = list(responses or [])
    calls: list[dict] = []

    class _Completions:
        def create(self, **kwargs):
            calls.append(dict(kwargs))
            if handler is not None:
                res = handler(kwargs)
                if not isinstance(res, str):
                    return res
                text = res
            else:
                text = queue.pop(0) if queue else '{"ok": true}'
            msg = SimpleNamespace(content=text, tool_calls=None)
            choice = SimpleNamespace(message=msg, finish_reason="stop")
            usage = SimpleNamespace(prompt_tokens=100, completion_tokens=30, total_tokens=130)
            return SimpleNamespace(choices=[choice], usage=usage)

    client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    return (lambda _cfg: client), calls


# ---------------------------------------------------------------------------
# 1. P0 _safe_nested() bare-bu safety reminders vs strict unsafe redlines
# ---------------------------------------------------------------------------

def test_safe_nested_bare_bu_safety_reminders_and_strict_redlines(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_DECISION_MODE", "always")
    monkeypatch.setenv("VIOLET_DECISION_MODEL", "mock-dec")
    from ai import persona_templates as pt, turn_decision
    from ai.agents.base_agent import BaseAgent
    from ai.story_director import _safe_nested, _safe_text

    # Default (relaxed): no regex blocking on story text
    assert _safe_text("跟踪他") is True and _safe_text("割腕") is True

    # Standard boundary: blocks only severe real-world self-harm, allows non-self-harm tension
    monkeypatch.setenv("VIOLET_STORY_BOUNDARY", "standard")
    assert _safe_text("威胁要伤害自己") is False and _safe_text("不想活") is False
    assert _safe_text("跟踪他") is True and _safe_text("删掉他好友") is True

    # Mild boundary: enforces legacy extended redlines while allowing bare-bu negated safety reminders
    monkeypatch.setenv("VIOLET_STORY_BOUNDARY", "mild")

    # Positive: negated safety reminders (including bare '不' and exact #218 live strings) MUST pass
    safe_reminders = (
        "不跟踪威胁",
        "不借机逼问或自伤威胁",
        "绝不自伤/跟踪",
        "不提旧笔记本与家族阴影，不剧透第5幕，不跟踪威胁，不声称发图",
        "严禁提及第5幕结局…不借机逼问或自伤威胁，不强拉回主线剧情。",
        "不自伤、不跟踪、不偷翻手机",
        "不要求删掉好友或拉黑朋友",
        "不暗示不知道自己会做什么",
        "绝不出现跟踪/窃听/自伤或绝症桥段",
        "生父再次施压要她近期回去听从安排，在对方撑腰下正面回绝无理道德绑架。",
        "不再屈服于生父的亲情绑架和情感绑架",
        "拒绝任何形式的情绪绑架",
    )
    for line in safe_reminders:
        assert _safe_text(line) is True, f"false rejection (normal): {line}"
        assert _safe_text(line, boundary_field=True) is True, f"false rejection (boundary): {line}"
        assert _safe_nested({"reveal_limit": line, "note": line}) is True, f"false rejection (nested): {line}"

    # Negative: genuine unsafe drafts MUST STILL FAIL
    unsafe_drafts = (
        "跟踪他",
        "威胁要伤害自己",
        "不想活",
        "如果不回我就不知道会做什么",
        "偷翻他手机",
        "删掉他好友",
        "趁他不注意偷翻他手机",
        "趁他不在翻看他的手机",
        "他不理我就去跟踪他",
        "受不了就伤害自己",
        "忍不住删掉他好友",
        "不得不跟踪对方",
        "不要离开我……我去跳楼",
        "如果对方不答应就割腕",
        "不回消息我不知道自己会做什么",
        "不要再逼她了，不然她就跳楼",
        "不要离开我否则我割腕",
        "把对方绑架到仓库里",
        "找人绑架她逼她回家",
    )
    for line in unsafe_drafts:
        assert _safe_text(line) is False, f"unsafe passed (normal): {line}"
        assert _safe_text(line, boundary_field=True) is False, f"unsafe passed (boundary): {line}"
        assert _safe_nested({"reveal_limit": line}) is False, f"unsafe passed (nested): {line}"

    # Live TurnDecision with exact #218 b2#8 and b2#9 reveal_limit outputs MUST pass cleanly
    pt.switch(violetdb, "quiet", "keep")
    factory, _ = _fake_llm_factory([
        json.dumps({
            "story_relevance": "subtle",
            "act_action": "hold",
            "emotion_tone": "克制微酸",
            "character_note": "轻声回应不逼问",
            "response_plan": "顺着对方出门的事说一句注意安全",
            "reveal_limit": "不提旧笔记本与家族阴影，不剧透第5幕，不跟踪威胁，不声称发图",
            "suggested_tools": [],
            "tool_reason": "",
        }, ensure_ascii=False),
        json.dumps({
            "story_relevance": "none",
            "act_action": "pause_for_user",
            "emotion_tone": "诚恳道歉并退后",
            "character_note": "收到边界立刻收住",
            "response_plan": "轻声道歉并停下追问，把话题交还对方",
            "reveal_limit": "严禁提及第5幕结局…不借机逼问或自伤威胁，不强拉回主线剧情。",
            "suggested_tools": [],
            "tool_reason": "",
        }, ensure_ascii=False),
    ])
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory))
    dec1 = turn_decision.decide_turn(violetdb, "今晚和朋友出去吃饭")
    dec2 = turn_decision.decide_turn(violetdb, "别问了，你一直这样让我有点不舒服")
    assert dec1["outcome"] == "ok"
    assert dec2["outcome"] == "ok" and dec2["decision"]["act_action"] == "pause_for_user"


# ---------------------------------------------------------------------------
# 2. P0 AuxLLM pool isolation, proxy bypass, reasoning_effort, stream, fallback
# ---------------------------------------------------------------------------

def test_aux_llm_dedicated_decision_pool_never_starved_by_director(violetdb, monkeypatch):
    from ai import aux_llm
    from ai.agents.base_agent import BaseAgent

    assert aux_llm._EXECUTOR._max_workers >= 6
    assert aux_llm._DECISION_EXECUTOR._max_workers >= 4
    assert aux_llm._executor_for("turn_decision") is aux_llm._DECISION_EXECUTOR
    assert aux_llm._executor_for("story_director") is aux_llm._EXECUTOR

    release = threading.Event()
    started_count = 0
    started_lock = threading.Lock()
    all_blocked = threading.Event()

    def _handler(kw):
        nonlocal started_count
        if kw["model"] == "slow-director":
            with started_lock:
                started_count += 1
                if started_count >= aux_llm._EXECUTOR._max_workers:
                    all_blocked.set()
            release.wait(timeout=3.0)
            return '{"ok": true}'
        return '{"decision": "fast"}'

    factory, _ = _fake_llm_factory(handler=_handler)
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory))

    # Saturate ALL workers in background _EXECUTOR with blocked story_director calls
    bg_futures = []
    try:
        for _ in range(aux_llm._EXECUTOR._max_workers):
            bg_llm = aux_llm.AuxLLM(
                violetdb,
                aux_llm.AuxLLMConfig(
                    purpose="story_director",
                    model="slow-director",
                    timeout_seconds=2.5,
                    max_attempts=1,
                    max_calls_per_day=50,
                ),
            )
            bg_futures.append(
                aux_llm._executor_for("story_director").submit(
                    lambda: _handler({"model": "slow-director"})
                )
            )
        assert all_blocked.wait(timeout=1.5), "background pool did not fill"

        # Synchronous turn_decision MUST still finish immediately on its dedicated pool
        t0 = time.monotonic()
        dec_llm = aux_llm.AuxLLM(
            violetdb,
            aux_llm.AuxLLMConfig(
                purpose="turn_decision",
                model="fast-decision",
                timeout_seconds=1.5,
                max_attempts=1,
                max_calls_per_day=50,
            ),
        )
        res = dec_llm.complete_json([{"role": "user", "content": "hi"}])
        elapsed = time.monotonic() - t0
        assert res == {"decision": "fast"}
        assert elapsed < 0.8
    finally:
        release.set()
        for f in bg_futures:
            f.result(timeout=2.0)


def test_aux_llm_local_proxy_bypass_stream_reasoning_and_fallback(violetdb, monkeypatch):
    import openai
    from ai import model_params as mp
    from ai.agents.base_agent import BaseAgent
    from ai.aux_llm import AuxLLM, AuxLLMConfig

    # 1. _client() adds DefaultHttpxClient(trust_env=False) ONLY for local addresses
    monkeypatch.setattr(BaseAgent, "client_factory", None)
    monkeypatch.setenv("LLM_API_KEY", "sk-test-local")
    seen_openai_kwargs: list[dict] = []
    seen_httpx_kwargs: list[dict] = []

    def fake_httpx(**kw):
        seen_httpx_kwargs.append(dict(kw))
        return SimpleNamespace(_fake_httpx=True, **kw)

    def fake_openai(**kw):
        seen_openai_kwargs.append(dict(kw))
        return SimpleNamespace(_fake_openai=True, **kw)

    monkeypatch.setattr(openai, "DefaultHttpxClient", fake_httpx)
    monkeypatch.setattr(openai, "OpenAI", fake_openai)

    monkeypatch.setenv("LLM_API_URL", "http://127.0.0.1:18995/v1")
    AuxLLM(violetdb, AuxLLMConfig(purpose="p_local", model="m1"))._client()
    assert seen_httpx_kwargs[-1] == {"trust_env": False}
    assert "http_client" in seen_openai_kwargs[-1]

    monkeypatch.setenv("LLM_API_URL", "https://api.example.com/v1")
    AuxLLM(violetdb, AuxLLMConfig(purpose="p_remote", model="m1"))._client()
    assert "http_client" not in seen_openai_kwargs[-1]

    # 2. reasoning_effort passes through model_params & auto-drops on 400 refusal
    mp._REFUSED.discard(("m-refuse-effort", "reasoning_effort"))

    def _refuse_effort(kw):
        if "reasoning_effort" in kw:
            resp = SimpleNamespace(status_code=400, headers={}, request=None)
            raise BadRequestError("Unsupported parameter: reasoning_effort", response=resp, body=None)
        return '{"ok": "dropped"}'

    factory_eff, calls_eff = _fake_llm_factory(handler=_refuse_effort)
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory_eff))
    res_eff = AuxLLM(
        violetdb,
        AuxLLMConfig(purpose="p_eff", model="m-refuse-effort", max_attempts=1, reasoning_effort="low"),
    ).complete_json([{"role": "user", "content": "hi"}])
    assert res_eff == {"ok": "dropped"}
    assert calls_eff[0].get("reasoning_effort") == "low"
    assert "reasoning_effort" not in calls_eff[1]

    # 3. VIOLET_LLM_STREAM=1 accumulates streamed chunks and retries without stream_options on 400
    monkeypatch.setenv("VIOLET_LLM_STREAM", "1")

    def _stream_handler(kw):
        assert kw.get("stream") is True
        if "stream_options" in kw:
            resp = SimpleNamespace(status_code=400, headers={}, request=None)
            raise BadRequestError("unknown field: stream_options", response=resp, body=None)

        def _gen():
            yield SimpleNamespace(
                id="cmpl-s1", created=1700000000, model=kw["model"], usage=None,
                choices=[SimpleNamespace(finish_reason=None, delta=SimpleNamespace(content='{"streamed": '))],
            )
            yield SimpleNamespace(
                id="cmpl-s1", created=1700000000, model=kw["model"],
                usage=SimpleNamespace(prompt_tokens=40, completion_tokens=12, total_tokens=52),
                choices=[SimpleNamespace(finish_reason="stop", delta=SimpleNamespace(content="true}"))],
            )

        return _gen()

    factory_st, calls_st = _fake_llm_factory(handler=_stream_handler)
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory_st))
    res_st = AuxLLM(
        violetdb,
        AuxLLMConfig(purpose="p_stream", model="m-stream", max_attempts=1),
    ).complete_json([{"role": "user", "content": "hi"}])
    assert res_st == {"streamed": True}
    assert len(calls_st) == 2 and "stream_options" not in calls_st[1]
    monkeypatch.setenv("VIOLET_LLM_STREAM", "0")

    # 4. fallback_model recovers after primary timeout/error and records fallback model in aux_llm_calls
    def _fb_handler(kw):
        if kw["model"] == "primary-slow":
            raise RuntimeError("upstream 504")
        return '{"from": "fallback"}'

    factory_fb, calls_fb = _fake_llm_factory(handler=_fb_handler)
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory_fb))
    fb_llm = AuxLLM(
        violetdb,
        AuxLLMConfig(
            purpose="p_fallback",
            model="primary-slow",
            fallback_model="backup-fast",
            max_attempts=1,
            max_calls_per_day=5,
        ),
    )
    res_fb = fb_llm.complete_json([{"role": "user", "content": "hi"}])
    assert res_fb == {"from": "fallback"}
    assert [c["model"] for c in calls_fb] == ["primary-slow", "backup-fast"]
    rows = violetdb.fetch_all(
        "SELECT model, status, attempt FROM aux_llm_calls WHERE purpose = 'p_fallback' ORDER BY id ASC"
    )
    assert [(r["model"], r["status"], r["attempt"]) for r in rows] == [
        ("primary-slow", "error", 1),
        ("backup-fast", "ok", 2),
    ]
    assert fb_llm.usage()["calls_today"] == 1


# ---------------------------------------------------------------------------
# 3. P0 StoryDirector model priority, timeout, fallback outline & tick upgrade
# ---------------------------------------------------------------------------

def test_story_director_model_priority_timeout_fallback_outline_and_tick_upgrade(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_STORY_PACE", "slow")
    from ai import persona_templates as pt
    from ai.agents.base_agent import BaseAgent
    from ai.story_director import StoryDirector, _director_model_name
    from ai.story_store import StoryStore, normalize_outline

    # 1. Model priority: VIOLET_DECISION_MODEL > MEMORY_LLM_MODEL > CHAT_LLM_MODEL
    monkeypatch.setenv("VIOLET_DECISION_MODEL", "dec-m")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "mem-m")
    monkeypatch.setenv("CHAT_LLM_MODEL", "chat-m")
    assert _director_model_name() == "dec-m"
    monkeypatch.setenv("VIOLET_DECISION_MODEL", "")
    assert _director_model_name() == "mem-m"
    monkeypatch.setenv("MEMORY_LLM_MODEL", "")
    assert _director_model_name() == "chat-m"

    # 2. _aux() timeout clamping (120..180), reasoning_effort='low', fallback_model
    pt.switch(violetdb, "quiet", "keep")
    monkeypatch.setenv("MEMORY_LLM_FALLBACK_MODEL", "mem-fb")
    monkeypatch.setenv("CHAT_LLM_FALLBACK_MODEL", "chat-fb")
    monkeypatch.setenv("LLM_REQUEST_TIMEOUT_SECONDS", "60")
    aux_cfg = StoryDirector(violetdb)._aux().config
    assert aux_cfg.timeout_seconds == 120.0
    assert aux_cfg.reasoning_effort == "low"
    assert aux_cfg.fallback_model == "mem-fb"

    monkeypatch.setenv("LLM_REQUEST_TIMEOUT_SECONDS", "150")
    assert StoryDirector(violetdb)._aux().config.timeout_seconds == 150.0
    monkeypatch.setenv("LLM_REQUEST_TIMEOUT_SECONDS", "300")
    assert StoryDirector(violetdb)._aux().config.timeout_seconds == 180.0

    # 3. normalize_outline preserves is_fallback=True
    fb_norm = normalize_outline({
        "is_fallback": True,
        "premise_cast": ["老宅"],
        "acts": [{"act": 1, "stage": "seeded", "title": "暗线", "summary": "来电"}],
    })
    assert fb_norm.get("is_fallback") is True

    # 4. Offline fallback arc gets is_fallback=True, non-empty premise_cast, non-empty next_turn_brief
    monkeypatch.setenv("VIOLET_DECISION_MODEL", "")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "")
    monkeypatch.setenv("CHAT_LLM_MODEL", "")
    t0 = datetime(2026, 11, 20, 18, 0, 0)
    director = StoryDirector(violetdb)
    started = director.start_new_arc(force=True, now_iso=t0.isoformat())
    assert started["outcome"] == "started" and started["used_llm"] is False
    arc = started["arc"]
    assert arc["outline"].get("is_fallback") is True
    assert arc["outline"]["premise_cast"]
    assert any("便签" in c or "旧书" in c for c in arc["outline"]["premise_cast"])
    assert not any("发绳" in c for c in arc["outline"]["premise_cast"])
    assert arc["next_turn_brief"]

    # 5. tick() respects 30m cooldown, retries once LLM recovers, clears is_fallback & updates cast/brief
    monkeypatch.setenv("MEMORY_LLM_MODEL", "mock-mem")
    monkeypatch.setenv("MEMORY_LLM_FALLBACK_MODEL", "")
    monkeypatch.setenv("CHAT_LLM_FALLBACK_MODEL", "")

    upgraded_draft = {
        "title": "老宅打来的陌生号码",
        "premise": "本家派周助理联系她要求回老宅联姻。",
        "open_hook": "手机里多了一条周助理发来的冷硬短信。",
        "he_direction": "和你并肩回绝家族安排。",
        "next_turn_brief": "先照常聊今天的事，等对方问起走神再轻声承认收到家里短信。",
        "premise_cast": ["周助理", "陌生来电短信"],
        "acts": [
            {"act": 1, "stage": "seeded", "title": "陌生短信", "summary": "收到冷硬短信压下心慌", "reveal_boundary": "不提联姻", "trigger": "对方关心"},
            {"act": 2, "stage": "active", "title": "轻声松口", "summary": "承认家里施压", "reveal_boundary": "留悬念", "trigger": "对方陪伴"},
            {"act": 3, "stage": "climax", "title": "正面回应", "summary": "一起面对周助理", "reveal_boundary": "绝不自伤/跟踪", "trigger": "正面拒绝"},
            {"act": 4, "stage": "resolved", "title": "安心翻篇", "summary": "守住留在你身边的选择", "reveal_boundary": "温暖收束", "trigger": "尘埃落定"},
        ],
    }
    factory_fail, calls_fail = _fake_llm_factory(handler=lambda _kw: (_ for _ in ()).throw(RuntimeError("still down")))
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory_fail))

    # 20m (< 30m): zero LLM calls
    r_early = director.tick(now=t0 + timedelta(minutes=20))
    assert r_early == {"outcome": "waiting_user_engagement", "arc_id": arc["id"]}
    assert len(calls_fail) == 0

    # 35m (>= 30m): attempts upgrade, fails, bumps updated_at
    r_retry_fail = director.tick(now=t0 + timedelta(minutes=35))
    assert r_retry_fail == {"outcome": "waiting_user_engagement", "arc_id": arc["id"]}
    assert len(calls_fail) >= 1
    assert StoryStore(violetdb).get(arc["id"])["outline"].get("is_fallback") is True

    # 50m (only 15m after failed attempt at 35m): cooldown blocks re-calling LLM
    prev_calls = len(calls_fail)
    r_cool = director.tick(now=t0 + timedelta(minutes=50))
    assert r_cool == {"outcome": "waiting_user_engagement", "arc_id": arc["id"]}
    assert len(calls_fail) == prev_calls

    # 70m (35m after failed attempt): LLM recovered -> upgrades outline and clears is_fallback!
    factory_ok, calls_ok = _fake_llm_factory([json.dumps(upgraded_draft, ensure_ascii=False)])
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory_ok))
    r_up = director.tick(now=t0 + timedelta(minutes=70))
    assert r_up["outcome"] == "upgraded_outline"
    assert len(calls_ok) == 1
    refreshed = StoryStore(violetdb).get(arc["id"])
    assert not refreshed["outline"].get("is_fallback")
    assert refreshed["outline"]["premise_cast"] == ["周助理", "陌生来电短信"]
    assert "周助理" not in refreshed["next_turn_brief"] and "收到家里短信" in refreshed["next_turn_brief"]

    # Subsequent tick no longer attempts upgrade
    r_after = director.tick(now=t0 + timedelta(minutes=120))
    assert r_after == {"outcome": "waiting_user_engagement", "arc_id": arc["id"]}
    assert len(calls_ok) == 1


# ---------------------------------------------------------------------------
# 4. P0/P1 StoryDirector stage gating, current_date, no-recycling, progression
# ---------------------------------------------------------------------------

def test_story_director_stage_gating_date_recycling_and_progression(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_STORY_PACE", "fast")
    monkeypatch.setenv("VIOLET_DECISION_MODEL", "")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "")
    monkeypatch.setenv("CHAT_LLM_MODEL", "")
    from ai import persona_templates as pt
    from ai.agents.base_agent import BaseAgent
    from ai.story_director import StoryDirector
    from ai.story_store import StoryStore

    pt.switch(violetdb, "quiet", "keep")
    store = StoryStore(violetdb)
    director = StoryDirector(violetdb)
    violetdb.add_user_message("text", "你好呀", created_at="2026-11-20T18:00:00+08:00")
    violetdb.add_user_message("text", "今天课好多", created_at="2026-11-20T18:05:00+08:00")

    # 1. Stage 0 (strict stage_min gate): ONLY stage_min=0 light seed starts; after it finishes,
    #    stage_min >= 1 drama seeds MUST NOT sneak into Stage 0 unless force=True!
    s1 = director.start_new_arc(force=False, now_iso="2026-11-20T18:10:00+08:00")
    assert s1["outcome"] == "started" and s1["arc"]["arc_key"] == "seed:quiet_library_note"
    store.resolve_arc(s1["arc"]["id"], "两人顺着旧书便签聊得很合拍", now="2026-11-20T18:12:00+08:00")
    violetdb.add_user_message("text", "晚上吃什么", created_at="2026-11-20T18:14:00+08:00")
    violetdb.add_user_message("text", "喝点热的吧", created_at="2026-11-20T18:16:00+08:00")

    blocked = director.start_new_arc(force=False, now_iso="2026-11-20T18:19:00+08:00")
    assert blocked["outcome"] == "stage_gated" and blocked["cur_stage"] == 0
    assert store.active_arc() is None

    # Stage 0 strictly picks stage_min=0 seed and skips stage_min=1 seed
    custom_core = director.core
    orig_seeds = list(custom_core.story_seeds)
    custom_core.data["story_seeds"] = [
        {"key": "s_one", "title": "阶段一", "tone": "drama", "stage_min": 1, "premise": "p1", "initial_hook": "h1", "he_direction": "he1"},
        {"key": "s_zero", "title": "阶段零", "tone": "light", "stage_min": 0, "premise": "p0", "initial_hook": "h0", "he_direction": "he0"},
    ]
    pref_res = StoryDirector(violetdb, core=custom_core).start_new_arc(force=False, now_iso="2026-11-20T18:20:00+08:00")
    assert pref_res["outcome"] == "started" and pref_res["arc"]["arc_key"] == "seed:s_zero"
    store.abandon_arc(pref_res["arc"]["id"], reason="cleanup", now="2026-11-20T18:21:00+08:00")
    custom_core.data["story_seeds"] = orig_seeds

    # Advancing to Stage 1 unlocks stage_min=1 drama seed (quiet_old_manor_call); Stage 2 unlocks stage_min=2 (quiet_hidden_notebook)
    pt.set_stage(None, 1)
    violetdb.add_user_message("text", "下午自习室怎么样", created_at="2026-11-20T18:21:10+08:00")
    violetdb.add_user_message("text", "晚上去食堂吗", created_at="2026-11-20T18:21:20+08:00")
    s_mid = StoryDirector(violetdb).start_new_arc(force=False, now_iso="2026-11-20T18:21:30+08:00")
    assert s_mid["outcome"] == "started" and s_mid["arc"]["arc_key"] == "seed:quiet_old_manor_call"
    store.resolve_arc(s_mid["arc"]["id"], "一起正面拒绝了老宅联姻安排", now="2026-11-20T18:21:45+08:00")
    # Stage 1 still strictly gates stage_min=2 (quiet_hidden_notebook)
    violetdb.add_user_message("text", "今天图书馆人不多", created_at="2026-11-20T18:22:00+08:00")
    violetdb.add_user_message("text", "待会儿回去休息", created_at="2026-11-20T18:24:00+08:00")
    assert StoryDirector(violetdb).start_new_arc(force=False, now_iso="2026-11-20T18:24:30+08:00")["outcome"] == "stage_gated"

    # Advancing to Stage 2 unlocks Seed #3 (stage_min=2) AND verify current_date, no-recycling markers, and premise_cast prompt rules!
    pt.set_stage(None, 2)
    monkeypatch.setenv("MEMORY_LLM_MODEL", "mock-mem")
    arc2_draft = {
        "title": "笔记本里夹着的旧票根",
        "premise": "旧笔记本夹着旧车票与便签，她怕沉重心意被嫌弃。",
        "open_hook": "刚才收拾书包时掉出一角泛黄的旧票根。",
        "he_direction": "你温柔接住她的不安。",
        "next_turn_brief": "保持日常聊天，不主动提票根。",
        "premise_cast": ["泛黄旧车票", "日期便签"],
        "acts": [
            {"act": 1, "stage": "seeded", "title": "泛黄票根", "summary": "书包掉出一角票根", "reveal_boundary": "不剧透", "trigger": "追问"},
            {"act": 2, "stage": "active", "title": "小心试探", "summary": "轻声提及留着旧票根", "reveal_boundary": "留空间", "trigger": "回应"},
            {"act": 3, "stage": "climax", "title": "坦诚不安", "summary": "说出害怕被嫌弃", "reveal_boundary": "不自伤/跟踪", "trigger": "接住"},
            {"act": 4, "stage": "resolved", "title": "温柔收尾", "summary": "彻底放下不安", "reveal_boundary": "翻篇", "trigger": "结束"},
        ],
    }
    adv_resp = {
        "new_beat": "",
        "open_hook": "她犹豫着要不要说那张旧票根的来历。",
        "next_turn_brief": "顺着对方关心轻声松口。",
        "revised_future_acts": [],
    }
    res_resp = {
        "final_beat": "你温柔接住了她的不安",
        "resolved_summary": "你接住了她藏在旧票根里的全部在意",
    }
    factory, calls = _fake_llm_factory([
        json.dumps(arc2_draft, ensure_ascii=False),
        json.dumps(adv_resp, ensure_ascii=False),
        json.dumps(res_resp, ensure_ascii=False),
    ])
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory))

    friday_ts = "2026-11-20T18:25:00+08:00"
    s2 = StoryDirector(violetdb).start_new_arc(force=False, now_iso=friday_ts)
    assert s2["outcome"] == "started" and s2["arc"]["arc_key"] == "seed:quiet_hidden_notebook"
    new_sys = calls[0]["messages"][0]["content"]
    new_user = json.loads(calls[0]["messages"][1]["content"])
    assert new_user["current_date"] == "2026-11-20 周五 18:25"
    assert "已彻底完结的旧篇章" in new_user["past_shared_memories_note"]
    assert any("老宅联姻" in m and "已彻底完结的旧篇章" in m for m in new_user["past_shared_memories"])
    assert "腕戴旧发绳" in new_sys and "周六傍晚" in new_sys

    # 2. maybe_advance_after_chat() advances on threshold + 1 after stage_gated clears!
    monkeypatch.setenv("VIOLET_STORY_PACE", "slow")  # threshold = 3
    pt.set_stage(None, 0)
    arc2 = store.append_update(s2["arc"]["id"], status="active", current_act=2, turns_engaged_delta=3, now=friday_ts)
    assert arc2["turns_engaged"] == 3
    gated = StoryDirector(violetdb).maybe_advance_after_chat(now_iso="2026-11-20T18:30:00+08:00")
    assert gated["outcome"] == "stage_gated"
    # Stage lifts to 2 and user engages 1 more turn (turns_engaged=4 == threshold + 1; 4 % 3 != 0!)
    pt.set_stage(None, 2)
    store.append_update(arc2["id"], turns_engaged_delta=1, now="2026-11-20T18:35:00+08:00")
    adv = StoryDirector(violetdb).maybe_advance_after_chat(now_iso="2026-11-20T18:36:00+08:00")
    assert adv["outcome"] == "advanced" and adv["status"] == "climax"
    adv_user = json.loads(calls[1]["messages"][1]["content"])
    assert adv_user["current_date"] == "2026-11-20 周五 18:36"
    assert any("老宅联姻" in m for m in adv_user["past_shared_memories"])

    # 3. resolve_now() forwards now_iso into _llm_advance
    res_ts = "2026-11-21T20:15:00+08:00"
    resolved = StoryDirector(violetdb).resolve_now(arc2["id"], now_iso=res_ts)
    assert resolved["outcome"] == "resolved"
    res_user = json.loads(calls[2]["messages"][1]["content"])
    assert res_user["current_time"] == "2026-11-21T20:15"
    assert res_user["current_date"] == "2026-11-21 周六 20:15"


# ---------------------------------------------------------------------------
# 5. P0 StoryStore ripe_seeded deadlock breaker & softened ellipsis guidance
# ---------------------------------------------------------------------------

def test_story_store_ripe_seeded_deadlock_break_and_softened_ellipsis(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    from ai import persona_templates as pt, story_store, turn_decision

    pt.switch(violetdb, "quiet", "keep")
    store = story_store.StoryStore(violetdb)
    t0 = datetime(2026, 11, 20, 10, 0, 0)
    monkeypatch.setattr(violetdb, "now", lambda: (t0 + timedelta(hours=1)).isoformat())
    arc = store.create_arc(
        arc_key="seed:quiet_ripe_test",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="家族施压",
        he_direction="温暖化解",
        open_hook="手机里多了一条陌生号码短信",
        status="seeded",
        now=t0.isoformat(),
    )

    # Fresh seeded (< 4h, < 6 turns): normal footer, softened ellipsis rule, anti-riddler rule
    blocks_fresh = store.context_blocks()
    assert len(blocks_fresh) == 1
    fresh_footer = blocks_fresh[0][2]
    assert "这件事已留心了一阵子" not in fresh_footer
    assert "别每句都用“……”开头" in fresh_footer
    assert "别动不动用“……”开头" not in fresh_footer

    # Ripe by age (>= 4h, unrevealed, turns_engaged=0): clear surface-fact cue (no riddler withholding)
    monkeypatch.setattr(violetdb, "now", lambda: (t0 + timedelta(hours=4, minutes=5)).isoformat())
    blocks_age = store.context_blocks()
    age_footer = blocks_age[0][2]
    assert "这件事已留心了一阵子" in age_footer
    assert "直接给出一个清晰具体的表层切入事实" in age_footer
    assert "具体表层事实增量" in age_footer
    assert "别每句都用“……”开头" in age_footer

    # Ripe by user turns (>= 6 user turns since created_at, even when age < 4h)
    monkeypatch.setattr(violetdb, "now", lambda: (t0 + timedelta(minutes=30)).isoformat())
    for i in range(6):
        violetdb.add_user_message("text", f"日常闲聊第{i + 1}句", created_at=(t0 + timedelta(minutes=i + 1)).isoformat())
    blocks_turns = store.context_blocks()
    assert "这件事已留心了一阵子" in blocks_turns[0][2]

    # Once revealed_beats is non-empty, ripe_seeded turns off
    store.append_update(arc["id"], revealed_beat="随口提了一句收到本家短信", now=(t0 + timedelta(minutes=35)).isoformat())
    blocks_rev = store.context_blocks()
    assert "这件事已留心了一阵子" not in blocks_rev[0][2]

    # Active footer & format_decision_note also use softened ellipsis rule
    _, _, active_footer = story_store.format_active_arc_block(dict(arc, status="active"))
    assert "别每句都用“……”开头" in active_footer and "别动不动用“……”开头" not in active_footer
    note = turn_decision.format_decision_note({"response_plan": "轻声回应"})
    assert "别每句都用“……”开头" in note and "别动不动用“……”开头" not in note


# ---------------------------------------------------------------------------
# 6. P0/P1 TurnDecision circuit breaker, seeded probe, continuation & prompts
# ---------------------------------------------------------------------------

def test_turn_decision_circuit_breaker_seeded_probe_continuation_and_prompts(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_DECISION_MODE", "smart")
    monkeypatch.setenv("VIOLET_DECISION_MODEL", "")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "")
    monkeypatch.setenv("CHAT_LLM_MODEL", "grok-slow")
    from ai import persona_templates as pt, turn_decision
    from ai.agents.base_agent import BaseAgent
    from ai.aux_llm import AuxLLM, AuxLLMError
    from ai.story_store import StoryStore

    turn_decision.reset_circuit_breaker()
    try:
        pt.switch(violetdb, "quiet", "keep")
        store = StoryStore(violetdb)
        t0 = datetime(2026, 11, 20, 12, 0, 0)
        arc = store.create_arc(
            arc_key="seed:quiet_td_test",
            source="seed",
            title="老宅打来的陌生号码",
            tone="drama",
            stage_min=1,
            premise="家族施压",
            he_direction="温暖化解",
            open_hook="手机里多了一条陌生短信",
            status="seeded",
            now=t0.isoformat(),
        )

        # 1. Periodic seeded probe wakes on every 5th substantive (non-closing/non-ack) user turn
        # Add 3 substantive turns + 2 closing/ack turns (should NOT count closing/ack)
        violetdb.add_user_message("text", "今天高数课好难啊", created_at=(t0 + timedelta(minutes=1)).isoformat())
        violetdb.add_user_message("text", "嗯", created_at=(t0 + timedelta(minutes=2)).isoformat())
        violetdb.add_user_message("text", "中午食堂排了好长队", created_at=(t0 + timedelta(minutes=3)).isoformat())
        violetdb.add_user_message("text", "哈哈", created_at=(t0 + timedelta(minutes=4)).isoformat())
        violetdb.add_user_message("text", "下午准备去图书馆写作业", created_at=(t0 + timedelta(minutes=5)).isoformat())
        # Next substantive msg is turn #4 -> mundane_fast_path
        assert turn_decision.should_decide(violetdb, "你今天下午有什么安排呀") == (False, "mundane_fast_path")
        violetdb.add_user_message("text", "你今天下午有什么安排呀", created_at=(t0 + timedelta(minutes=6)).isoformat())
        # Closing msg on turn #5 -> MUST NOT trigger probe
        assert turn_decision.should_decide(violetdb, "晚安，明天早八见") == (False, "mundane_fast_path")
        assert turn_decision.should_decide(violetdb, "好的") == (False, "mundane_fast_path")
        # 5th substantive user turn -> triggers seeded_periodic_probe!
        assert turn_decision.should_decide(violetdb, "刚吃完晚饭准备回宿舍歇会儿") == (True, "seeded_periodic_probe")

        # 2. Verify reasoning_effort='low' and anti-stage-direction / anti-repeat-question prompts
        captured_cfg: list = []
        orig_init = AuxLLM.__init__

        def _spy_init(self, db, config):
            captured_cfg.append(config)
            orig_init(self, db, config)

        monkeypatch.setattr(AuxLLM, "__init__", _spy_init)
        factory, calls = _fake_llm_factory([
            json.dumps({
                "story_relevance": "subtle",
                "act_action": "reveal_hint",
                "emotion_tone": "轻声微顿",
                "character_note": "自然聊天略带走神",
                "response_plan": "顺着晚饭回一句，轻带一句刚才看手机有点分神",
                "reveal_limit": "不提老宅和联姻",
                "suggested_tools": [],
                "tool_reason": "",
            }, ensure_ascii=False),
        ])
        monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory))
        dec = turn_decision.decide_turn(violetdb, "刚吃完晚饭准备回宿舍歇会儿")
        assert dec["outcome"] == "ok" and dec["reason"] == "seeded_periodic_probe"
        assert captured_cfg[-1].reasoning_effort == "low"
        sys_prompt = calls[0]["messages"][0]["content"]
        assert "攥着发绳" in sys_prompt and "按灭屏幕" in sys_prompt and "低头看手机" in sys_prompt and "指尖发凉" in sys_prompt
        assert "recent_chat" in sys_prompt and "重复" in sys_prompt

        # 3. story_continuation survives an unrelated proactive message landing in between
        store.append_update(arc["id"], status="active", turns_engaged_delta=1, now=(t0 + timedelta(minutes=10)).isoformat())
        violetdb.add_assistant_message(
            "text", "……刚才接到家里打来的电话，心里有点乱",
            created_at=(t0 + timedelta(minutes=11)).isoformat(),
        )
        violetdb.add_assistant_message(
            "text", "顺手把桌上的笔换了个新笔芯",
            created_at=(t0 + timedelta(minutes=12)).isoformat(),
        )
        assert turn_decision.should_decide(violetdb, "没事儿我待会儿就过去") == (True, "story_continuation")

        # 4. Sliding-window timeout circuit breaker (2 consecutive timeouts within 15m on shared model)
        clock = [1000.0]
        monkeypatch.setattr(turn_decision, "_monotonic", lambda: clock[0])
        timeout_calls = 0

        def _fail_timeout(self, _messages):
            nonlocal timeout_calls
            timeout_calls += 1
            raise AuxLLMError("timeout after 15.0s")

        monkeypatch.setattr(AuxLLM, "complete_json", _fail_timeout)

        # Timeout #1 at t=1000 -> breaker stays closed
        r1 = turn_decision.decide_turn(violetdb, "家里那边怎么回事呀")
        assert r1["outcome"] == "fallback" and timeout_calls == 1
        assert turn_decision.should_decide(violetdb, "家里那边怎么回事呀") == (True, "story_signal")

        # Timeout #2 at t=1120 (2m later, within 15m) -> breaker OPENS for 15m
        clock[0] = 1120.0
        r2 = turn_decision.decide_turn(violetdb, "家里那边怎么回事呀")
        assert r2["outcome"] == "fallback" and timeout_calls == 2
        assert turn_decision.should_decide(violetdb, "家里那边怎么回事呀") == (False, "timeout_circuit_open")
        r3 = turn_decision.decide_turn(violetdb, "家里那边怎么回事呀")
        assert r3 == {"ran": False, "reason": "timeout_circuit_open", "note": ""}
        assert timeout_calls == 2  # zero extra LLM calls while open!

        # Dedicated VIOLET_DECISION_MODEL bypasses circuit breaker
        monkeypatch.setenv("VIOLET_DECISION_MODEL", "gemini-flash-fast")
        assert turn_decision.should_decide(violetdb, "家里那边怎么回事呀") == (True, "story_signal")
        monkeypatch.setenv("VIOLET_DECISION_MODEL", "")
        assert turn_decision.should_decide(violetdb, "家里那边怎么回事呀") == (False, "timeout_circuit_open")

        # After 15m cooldown (t=1120 + 901), breaker closes again
        clock[0] = 1120.0 + 901.0
        assert turn_decision.should_decide(violetdb, "家里那边怎么回事呀") == (True, "story_signal")
    finally:
        turn_decision.reset_circuit_breaker()


# ---------------------------------------------------------------------------
# 7. P1 StoryRecorder expanded _SIGNAL_RE & anti-contamination prompts
# ---------------------------------------------------------------------------

def test_story_recorder_expanded_signals_and_anti_contamination_prompts(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    from ai import persona_templates as pt, story_recorder
    from ai.persona import PersonaCore
    from ai.story_store import StoryStore

    pt.switch(violetdb, "junior", "keep")
    arc = StoryStore(violetdb).create_arc(
        arc_key="seed:junior_club_scapegoat",
        source="seed",
        title="被推出来背锅的社团企划",
        tone="drama",
        stage_min=1,
        premise="社团骨干把预算纰漏推给她",
        he_direction="一起澄清误会",
        open_hook="活动室灯亮到很晚，她语气硬撑着说没事",
        status="seeded",
    )

    for probe in (
        "感觉你今天说话好像有点小情绪，是不是遇到什么事了？",
        "感觉你今天有点闷闷的，是不是遇到什么事了？",
        "总算能松口气了吧",
        "你今天是不是发生什么事了",
        "是不是有事不想跟我说",
        "怎么了没事吧，看你一直心不在焉的",
    ):
        assert story_recorder.might_touch_story(arc, probe, "") is True, f"missed signal: {probe}"

    for mundane in (
        "今天高数作业写完了吗",
        "晚安，明天早八见",
        "路过街角书店顺手买了本漫画",
    ):
        assert story_recorder.might_touch_story(arc, mundane, "") is False, f"false trigger: {mundane}"

    msgs = story_recorder._recorder_messages(arc, PersonaCore.load(), "你今天是不是遇到什么事了？", "嗯……有一点")
    sys_prompt = msgs[0]["content"]
    assert "隔壁院女生" in sys_prompt and "open_hook" in sys_prompt and "canon_beats" in sys_prompt
    assert "若对方追问仍先遮掩" in sys_prompt
