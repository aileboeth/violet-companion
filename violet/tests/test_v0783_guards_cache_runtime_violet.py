"""Regression tests for Violet v0.7.83 ConsistencyGuard, ChatAgent Prompt Cache & Runtime Turn Ordering fixes.

Covers:
1. ConsistencyGuard: user_subject clause propagation, subjectless second-person commentary exemptions,
   modal capability hedges, trivial micro-hygiene gestures, user_message echo, missed first-person
   fabrications (温好/洗好/买完/past-day weather), check_event same-day chat contradiction,
   REWRITE_REQUEST anti-repetition guidance, and conservative adjacent-line dedup.
2. ChatAgent Prompt Cache & Stage 0 Dedup: _fit() volatile-only trimming, static _bond_section /
   _records_lines / _stage_line, deterministic _legacy_section id order, active persona name in
   _web_section, effective_event_deadline hook in standing_memories, rewrite cache_key isolation,
   stable abilities_note without sticker counts, deterministic MCP tool sorting, Gemini-only
   _strip_empty_tool_parameters, and non-PII warm-cache prefix-divergence tracing.
3. Runtime Turn Ordering & Coalescing: side-effect-only _superseded(), queued-turn coalescing
   without cross-conversation reordering, deferred memory_worker.enqueue() with superseded-text
   folding, monotonic messages.created_at, and ORDER BY id DESC in get_recent_messages().
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.fakes import FakeLLM, completion, default_responders, install_fake_llm
from tests.image_fixtures import PNG


@pytest.fixture()
def isolated_data(tmp_path, monkeypatch):
    import ai.control_config as cc
    from ai import memes

    saved = dict(os.environ)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("VIOLET_DATA_DIR", str(data_dir))
    monkeypatch.setenv("VIOLET_ENV_FILE", str(tmp_path / "missing.env"))
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    cc._CHECKED_INSTALLER_V1.clear()
    memes._INDEX.stamp = None
    yield data_dir
    os.environ.clear()
    os.environ.update(saved)
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    cc._CHECKED_INSTALLER_V1.clear()
    memes._INDEX.stamp = None


# ---------------------------------------------------------------------------
# 1. ConsistencyGuard false positives, fabrications, check_event & dedup
# ---------------------------------------------------------------------------

def test_consistency_second_person_propagation_commentary_hedges_and_hygiene(isolated_data, violetdb):
    from ai.consistency import ConsistencyGuard

    guard = ConsistencyGuard(violetdb)

    harmless = [
        # Comma-clause user_subject propagation
        "你刚醒啊，睡到中午才起来",
        "你刚回来啊，衣服洗完了先歇会儿",
        # Subjectless 睡到 evaluative / reaction tails
        "睡到中午才起来",
        "睡到中午才起来呀",
        "睡到十二点才起",
        "睡到这时候才醒啊",
        "睡到自然醒了",
        "睡到下午两点也挺好",
        "睡到快一点才醒",
        # Subjectless advice / empathic / general-truth / teasing reactions even starting with 刚
        "刚吃完饭先歇会儿",
        "刚吃完饭别马上躺下",
        "刚吃完饭本来就容易犯懒，要是累了一天我肯定也只想摊着发呆",
        "刚吃完就窝着打游戏呀",
        "考完了别想太多",
        "逛了一下午肯定累了",
        # Modal capability hedges
        "正经事我也能做好的",
        "我肯定能做好",
        "我可以做好的",
        "这事我一定能做好",
        # Trivial micro-hygiene gestures
        "真不是那边的事，你别瞎猜了，我刚洗完脸出来",
        "刚洗完手回来",
        "刚刷完牙",
        "我刚擦完手",
        "刚洗了把脸",
        # Existing harmless today weather remark stays allowed
        "今天降温了，记得多穿点",
    ]
    for line in harmless:
        assert guard.check_reply(line) == [], line

    # Genuine first-person fabrications and sentence-boundary / question resets MUST STILL trigger
    fabricated = [
        ("你刚醒啊，我刚去吃了火锅", "unrecorded_experience"),
        ("你刚醒啊。刚去吃了火锅", "unrecorded_experience"),
        ("你呢，刚吃完午饭", "unrecorded_experience"),
        ("你吃了吗，刚吃完午饭", "unrecorded_experience"),
        ("我今天睡到中午才起来", "unrecorded_experience"),
        ("早饭我也顺手温好放桌边了", "unrecorded_experience"),
        ("午饭端桌上了，你先过去吃吧，别等会儿凉了", "unrecorded_experience"),
        ("早饭端上桌了趁热吃", "unrecorded_experience"),
        ("晚饭放桌上了", "unrecorded_experience"),
        ("饭盛好了快吃吧", "unrecorded_experience"),
        ("水果洗好了", "unrecorded_experience"),
        ("刚买完少糖热拿铁", "unrecorded_experience"),
        ("我买完少糖热拿铁", "unrecorded_experience"),
        ("我刚洗完澡", "unrecorded_experience"),
        ("衣服洗完了", "unrecorded_experience"),
        ("刚洗完就清爽多了", "unrecorded_experience"),
        ("我买了本讲人工智能的书", "unrecorded_experience"),
        ("昨天阴天冷飕飕的", "stale_weather"),
    ]
    for line, expected in fabricated:
        checks = [v.check for v in guard.check_reply(line)]
        assert expected in checks, (line, checks)


def test_consistency_user_message_echo_and_weather_backing(isolated_data, violetdb):
    from ai.chat import guard_reply
    from ai.consistency import ConsistencyGuard

    guard = ConsistencyGuard(violetdb)

    # Subjectless echo of user's own message is treated as second-person commentary
    assert guard.check_reply("睡到两点呀", user_message="刚醒") == []
    assert guard.check_reply("睡到中午才起来", user_message="刚醒，你呢？") == []
    assert guard.check_reply("考完高数啦", user_message="刚考完高数") == []

    # Question directed at Violet does NOT excuse subjectless fabrication
    assert "unrecorded_experience" in [
        v.check for v in guard.check_reply("刚吃完午饭", user_message="你刚吃完午饭吗？")
    ]
    # First-person "我" still triggers even when echoing user topic
    assert "unrecorded_experience" in [
        v.check for v in guard.check_reply("我今天睡到中午才起来", user_message="刚醒")
    ]
    # Past-day weather is allowed when user actually mentioned weather
    assert guard.check_reply("昨天阴天冷飕飕的", user_message="昨天阴天好冷啊") == []
    assert guard.check_reply("昨天你们那边阴天吗？") == []

    # guard_reply forwards user_message cleanly (no false rewrite on user echo)
    rewrites: list[str] = []
    out, viols = guard_reply("睡到两点呀", regenerate=lambda note: rewrites.append(note) or "改写", user_message="刚醒")
    assert out == "睡到两点呀" and viols == [] and rewrites == []


def test_consistency_check_event_blocks_same_day_chat_contradiction(isolated_data, violetdb):
    from ai.consistency import ConsistencyGuard
    from ai.memory_model import parse_time

    now = parse_time(violetdb.now())
    day = now.strftime("%Y-%m-%d")
    now_iso = f"{day}T18:00:00+08:00"

    # Case 1: told user she stayed in all day -> DailyLife cannot materialize an outing event today
    violetdb.add_assistant_message("text", "我今天一整天没出门，就窝在屋里", created_at=f"{day}T15:00:00+08:00")
    guard = ConsistencyGuard(violetdb)
    v_outing = guard.check_event(
        {"content": "路过花店时停下来看了一会儿白色的小雏菊", "occurred_at": f"{day}T16:00:00+08:00", "source": "life_daily"},
        now=now_iso,
    )
    assert "same_day_contradiction" in [v.check for v in v_outing]

    # Indoor event on the same day is still allowed
    v_indoor = guard.check_event(
        {"content": "在桌前慢慢整理了一会儿笔记", "occurred_at": f"{day}T16:00:00+08:00", "source": "life_daily"},
        now=now_iso,
    )
    assert "same_day_contradiction" not in [v.check for v in v_indoor]

    # Case 2: vice versa — told user she went out -> cannot materialize stayed-in-all-day event
    violetdb.execute("DELETE FROM messages")
    violetdb.add_assistant_message("text", "下午去了公园散步", created_at=f"{day}T15:00:00+08:00")
    v_home = guard.check_event(
        {"content": "今天一整天没出门", "occurred_at": f"{day}T17:00:00+08:00", "source": "life_daily"},
        now=now_iso,
    )
    assert "same_day_contradiction" in [v.check for v in v_home]


def test_rewrite_request_and_adjacent_line_dedup():
    from ai.agents.chat_agent import REWRITE_REQUEST
    from ai.chat_output import normalize_chat_output

    assert "避免相邻两行意思或结尾词" in REWRITE_REQUEST and "顺手合并" in REWRITE_REQUEST

    # Redundant evaluative echo after partial rewrite collapses cleanly
    r1 = normalize_chat_output("刚醒也好\n倒也挺好的", sticker_for_label=None, sticker_for_description=None)
    assert [m["content"] for m in r1["messages"]] == ["刚醒也好"]

    # Near-identical short lines collapse
    r2 = normalize_chat_output("早点休息吧\n早点休息呀", sticker_for_label=None, sticker_for_description=None)
    assert [m["content"] for m in r2["messages"]] == ["早点休息吧"]

    # Exact duplicate >= 3 chars collapses
    r3 = normalize_chat_output("倒也挺好的\n倒也挺好的", sticker_for_label=None, sticker_for_description=None)
    assert [m["content"] for m in r3["messages"]] == ["倒也挺好的"]

    # Legitimate short 2-line replies remain intact
    for pair in (
        "好呀\n我在听",
        "睡到中午才起来\n倒也挺好的",
        "晚安\n明天见",
        "嗯嗯\n挺好的",
        "今天挺累的\n早点休息",
    ):
        res = normalize_chat_output(pair, sticker_for_label=None, sticker_for_description=None)
        assert [m["content"] for m in res["messages"]] == pair.splitlines(), pair


# ---------------------------------------------------------------------------
# 2. ChatAgent Prompt Cache Stability & Stage 0 Deduplication
# ---------------------------------------------------------------------------

def test_context_fit_only_trims_volatile_sections_protecting_stable_prefix():
    from ai.context_engine import ContextEngine, _Section

    stickers = _Section("stickers", 6, "【你的表情包】", [f"- 编号 {i}：猫猫表情{i}" for i in range(10)])
    legacy = _Section("legacy_core", 3, "【长期记忆】", [f"- 旧习惯 {i}：喜欢简短回复" for i in range(5)])
    profile = _Section("profile", 2, "【你了解的对方】", ["- 称呼：阿明", "- 专业：计算机"])
    recall = _Section("recall", 2, "相关记忆：", [f"- 记忆 {i}：" + "甲" * 120 for i in range(15)])
    life = _Section("violet_life", 4, "【你的生活状态】", [f"- 今天下午：小事 {i} " + "乙" * 80 for i in range(10)])
    sections = [profile, legacy, stickers, recall, life]

    trimmed = ContextEngine._fit(sections, budget=600)
    assert trimmed > 0
    # Stable messages[0] sections MUST remain completely untouched
    assert len(stickers.lines) == 10
    assert len(legacy.lines) == 5
    assert len(profile.lines) == 2
    # Volatile sections absorbed all trimming
    assert len(life.lines) == 0


def test_bond_section_cache_stability_and_stage0_dedup(isolated_data, violetdb, monkeypatch):
    from ai import persona_templates as pt
    from ai.agents.base_agent import _CALL_CONTEXT
    from ai.agents.chat_agent import ChatAgent
    from ai.context_engine import ContextEngine

    monkeypatch.delenv("CHAT_LLM_PROMPT", raising=False)

    # 1. Default Violet (rel.kind == 'close', staged): byte-identical messages[0] across hours 1 -> 25 -> 26
    pt.switch(violetdb, "violet", "keep")
    violetdb.add_user_message("text", "你好", created_at="2026-11-20T10:00:00+08:00")
    violetdb.add_user_message("text", "在干嘛", created_at="2026-11-20T10:05:00+08:00")
    agent = ChatAgent()

    def build_sys(now_iso: str) -> str:
        monkeypatch.setattr(violetdb, "now", lambda: now_iso)
        tok = _CALL_CONTEXT.set({})
        try:
            return agent.build_context_messages("聊聊天")[0]["content"]
        finally:
            _CALL_CONTEXT.reset(tok)

    sys_h1 = build_sys("2026-11-20T11:00:00+08:00")
    sys_h25 = build_sys("2026-11-21T11:00:00+08:00")
    sys_h26 = build_sys("2026-11-21T12:00:00+08:00")
    assert sys_h1 == sys_h25 == sys_h26
    assert "小时前" not in sys_h25 and "分钟前" not in sys_h25
    assert ContextEngine.NEW_TODAY not in sys_h1
    assert "语气参考（只学神韵不照抄）" in sys_h1
    assert "阶段慢慢变，别抢在阶段前面" not in sys_h1

    # 2. Built-in persona (quiet, rel.kind == 'persona'): byte-identical across Turn 0 -> Turn 1 -> Turn 2 -> Hour 25
    violetdb.execute("DELETE FROM messages")
    pt.switch(violetdb, "quiet", "keep")
    agent_q = ChatAgent()

    def build_sys_q(now_iso: str) -> str:
        monkeypatch.setattr(violetdb, "now", lambda: now_iso)
        tok = _CALL_CONTEXT.set({})
        try:
            return agent_q.build_context_messages("嗨")[0]["content"]
        finally:
            _CALL_CONTEXT.reset(tok)

    q_t0 = build_sys_q("2026-11-20T10:00:00+08:00")
    violetdb.add_user_message("text", "你好", created_at="2026-11-20T10:00:00+08:00")
    q_t1 = build_sys_q("2026-11-20T10:05:00+08:00")
    violetdb.add_user_message("text", "在吗", created_at="2026-11-20T10:10:00+08:00")
    q_t2 = build_sys_q("2026-11-20T10:15:00+08:00")
    q_h25 = build_sys_q("2026-11-21T11:30:00+08:00")
    assert q_t0 == q_t1 == q_t2 == q_h25


def test_legacy_sort_web_header_standing_effective_deadline_and_cache_keys(isolated_data, violetdb, monkeypatch):
    from ai import memory_model, persona_templates as pt, stickers
    from ai.agents.base_agent import _CALL_CONTEXT
    from ai.agents.chat_agent import ChatAgent
    from ai.context_engine import ContextEngine
    from ai.tool_manager import Catalog, abilities_note

    # 1. _legacy_section stays deterministically ordered by id ASC even after updated_at bump
    id1 = violetdb.upsert_core_memory("reply_style", "reply_style", "简短自然", priority=5)["memory"]["id"]
    id2 = violetdb.upsert_core_memory("comfort_style", "comfort_style", "先共情", priority=5)["memory"]["id"]
    eng = ContextEngine(violetdb)
    before = eng._legacy_section().render()
    violetdb.execute("UPDATE core_memories SET updated_at = '2099-01-01T00:00:00+08:00' WHERE id = ?", (id2,))
    after = eng._legacy_section().render()
    assert before == after
    assert before.index("简短自然") < before.index("先共情")

    # 2. _web_section uses active persona display name instead of hardcoded "Violet"
    pt.switch(violetdb, "quiet", "keep")
    web_sec = ContextEngine(violetdb)._web_section("你最近看了什么", {})
    assert web_sec.header.startswith("【朝雾唯在网上看到的外部资料")
    assert "Violet" not in web_sec.header

    # 3. standing_memories() calls effective_event_deadline when present on ai.memory_model
    monkeypatch.setattr(violetdb, "now", lambda: "2026-11-28T15:00:00+08:00")
    violetdb.add_event_memory("用户计划 2026-11-28 睡懒觉", kind="event", progress="planned", event_time="2026-11-28")
    violetdb.add_event_memory("用户计划 2026-11-28 晚上看电影", kind="event", progress="planned", event_time="2026-11-28")

    def fake_effective_deadline(event_time: str | None, content: str = ""):
        if event_time == "2026-11-28" and "睡懒觉" in content:
            return datetime.fromisoformat("2026-11-28T13:00:00+08:00")
        return memory_model.event_deadline(event_time)

    monkeypatch.setattr(memory_model, "effective_event_deadline", fake_effective_deadline, raising=False)
    _facts, upcoming = ContextEngine(violetdb).standing_memories("")
    contents = [m["content"] for m in upcoming]
    assert not any("睡懒觉" in c for c in contents)
    assert any("看电影" in c for c in contents)

    # 4. Rewrite cache_key is isolated from normal chat and proactive keys
    chat = ChatAgent()
    assert chat._cache_key() == "violet-ChatAgent"
    tok = _CALL_CONTEXT.set({"rewrite": {"draft": "x", "note": "y"}})
    try:
        assert chat._cache_key() == "violet-ChatAgent-rewrite"
    finally:
        _CALL_CONTEXT.reset(tok)

    # 5. abilities_note() stays byte-identical as stickers are added / described
    note_before = abilities_note(Catalog(), [])
    s = stickers.add_bytes(violetdb, PNG + b"v783-s1", source="upload")
    note_bare = abilities_note(Catalog(), [])
    violetdb.execute("UPDATE stickers SET description = '开心猫猫' WHERE id = ?", (s["id"],))
    note_desc = abilities_note(Catalog(), [])
    assert note_before == note_bare == note_desc
    assert "收藏里有" not in note_desc

    # 6. _natural_life_lines() resolves persona-specific life_interests impressions via merged_interests()
    from ai.life_store import LifeStore
    pt.switch(violetdb, "quiet", "keep")
    store = LifeStore(violetdb)
    store.create_thread("quiet_reading:test", "quiet_reading", "静静翻完一本旧书", "旧书", violetdb.now())
    life_lines = "\n".join(l["text"] for l in ContextEngine(violetdb)._natural_life_lines(store, []))
    assert "现在的感觉：" in life_lines

    # 7. Proactive _life_section honors offered_story_beat suppression, allowed_life_events filter & anti-verbatim header
    today = violetdb.now()[:10]
    ev_chore = store.insert_event(
        uid="daily:v783:chore", thread_id=None, plan_id=None, event_type="daily",
        content="上午把玄关乱放的鞋都摆齐了", occurred_at=f"{today}T09:30:00+08:00",
        duration_minutes=30, source="life_daily", source_detail={"slot": "morning", "shareable": False},
        actor="life_daily",
    )
    ev_share = store.insert_event(
        uid="daily:v783:share", thread_id=None, plan_id=None, event_type="daily",
        content="在图书馆角落翻到一本夹着旧书签的诗集", occurred_at=f"{today}T14:30:00+08:00",
        duration_minutes=45, source="life_daily", source_detail={"slot": "afternoon", "shareable": True},
        actor="life_daily",
    )
    # 7a. offered_story_beat present -> violet_life suppressed completely (zero chore gluing)
    pkt_story = ContextEngine(violetdb).build(
        "proactive", "[proactive event]",
        {"event_context": {"conversation_state": {
            "offered_story_beat": {"id": 1, "title": "旧书店清仓"},
            "allowed_life_events": [],
        }}},
    )
    assert not any(s.startswith("【你的生活状态") for s in pkt_story.sections)

    # 7b. allowed_life_events empty -> zero shareable=false chores leaked; anti-filler [NO_REPLY] note shown
    pkt_empty = ContextEngine(violetdb).build(
        "proactive", "[proactive event]",
        {"event_context": {"conversation_state": {"allowed_life_events": []}}},
    )
    life_empty = next(s for s in pkt_empty.sections if s.startswith("【你的生活状态"))
    assert "玄关乱放的鞋" not in life_empty and "旧书签的诗集" not in life_empty
    assert "严禁照抄原句或报流水账" in life_empty and "[NO_REPLY]" in life_empty

    # 7c. allowed_life_events populated -> ONLY allowed event rendered, never shareable=false chore
    pkt_allow = ContextEngine(violetdb).build(
        "proactive", "[proactive event]",
        {"event_context": {"conversation_state": {"allowed_life_events": [
            {"id": ev_share, "content": "在图书馆角落翻到一本夹着旧书签的诗集", "occurred_at": f"{today}T14:30:00+08:00"},
        ]}}},
    )
    life_allow = next(s for s in pkt_allow.sections if s.startswith("【你的生活状态"))
    assert "旧书签的诗集" in life_allow and "玄关乱放的鞋" not in life_allow and ev_chore != ev_share

    # 7d. run_proactive_pipeline forwards event_context into ChatAgent call_context
    from ai.chat import run_proactive_pipeline
    seen_pro_msgs: list[list[dict]] = []

    class CapturingChat:
        def run(self, msg, call_context=None):
            seen_pro_msgs.append(call_context)
            return {"content": "[NO_REPLY]", "messages": [], "failed": False}

    ev_ctx = {"event_type": "scheduled_check", "conversation_state": {"allowed_life_events": []}}
    run_proactive_pipeline(ev_ctx, CapturingChat())
    assert seen_pro_msgs and seen_pro_msgs[0].get("event_context") is ev_ctx


def test_mcp_tools_sorted_and_model_params_strip_only_for_gemini():
    from ai import model_params as mp
    from ai.mcp import MCPToolBridge

    # 1. MCPToolBridge sorts tools deterministically regardless of server order
    bridge = MCPToolBridge([
        {"name": "srv", "transport": "streamable_http", "url": "https://example.invalid/mcp",
         "tools": {"zeta": "read", "alpha": "read", "mid": "read"}},
    ])
    from ai.mcp import _state_for
    st = _state_for(bridge.servers[0], 0)
    st.tools = [
        {"name": "zeta", "description": "z", "inputSchema": {"type": "object", "properties": {}}},
        {"name": "alpha", "description": "a", "inputSchema": {"type": "object", "properties": {}}},
        {"name": "mid", "description": "m", "inputSchema": {"type": "object", "properties": {}}},
    ]
    st.tools_fetched_at = 1e18
    try:
        asyncio.run(bridge.connect())
        assert [t["function"]["name"] for t in bridge.tools] == ["srv__alpha", "srv__mid", "srv__zeta"]
    finally:
        from ai.mcp import reset_registry
        reset_registry()

    # 2. _strip_empty_tool_parameters applies ONLY to gemini; grok/openai/claude preserve empty object parameters
    zero_tool = {
        "type": "function",
        "function": {"name": "ping", "description": "p", "parameters": {"type": "object", "properties": {}}},
    }
    g = mp.apply({"model": "gemini-2.5-pro", "messages": [{"role": "user", "content": "hi"}], "tools": [zero_tool]})
    assert "parameters" not in g["tools"][0]["function"]

    for non_gemini in ("grok-4.6", "gpt-4o", "claude-sonnet-4"):
        req = mp.apply({"model": non_gemini, "messages": [{"role": "user", "content": "hi"}], "tools": [zero_tool]})
        assert req["tools"][0]["function"]["parameters"] == {"type": "object", "properties": {}}, non_gemini


def test_base_agent_logs_non_pii_prefix_divergence_on_low_warm_cache(monkeypatch, caplog):
    import logging
    from ai import trace
    from ai.agents.base_agent import BaseAgent, _PREFIX_SNAPSHOTS

    _PREFIX_SNAPSHOTS.clear()
    monkeypatch.setenv("CHAT_LLM_MODEL", "grok-4.6")
    monkeypatch.setenv("VIOLET_TRACE", "1")
    steps: list[tuple[str, dict]] = []
    monkeypatch.setattr(trace, "step", lambda title, **fields: steps.append((title, fields)))

    secret_user = "SECRET_USER_PII_98765"
    secret_sys = "SECRET_SYS_CONTENT_43210"

    from openai.types.chat import ChatCompletion

    def make_resp(cached: int):
        return ChatCompletion.model_validate({
            "id": "cmpl-cache-probe",
            "object": "chat.completion",
            "created": 1700000000,
            "model": "grok-4.6",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "好呀"}}],
            "usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 10,
                "total_tokens": 1010,
                "prompt_tokens_details": {"cached_tokens": cached},
            },
        })

    calls_count = [0]

    def responder(kw):
        calls_count[0] += 1
        return make_resp(0 if calls_count[0] == 1 else 100)  # warm call hits only 10% cache

    install_fake_llm(monkeypatch, FakeLLM(default=responder))

    class ProbeAgent(BaseAgent):
        model_env_key = "CHAT_LLM_MODEL"
        sys_body = f"block0\n\n{secret_sys}"

        def build_context_messages(self, user_message: str):
            return [{"role": "system", "content": self.sys_body}, {"role": "user", "content": user_message}]

    agent = ProbeAgent()
    with caplog.at_level(logging.INFO, logger="violet.agent"):
        agent.run(secret_user)
        agent.sys_body = f"block0\n\n{secret_sys}_MUTATED"
        agent.run(secret_user)

    model_steps = [f for title, f in steps if title == "模型调用"]
    assert len(model_steps) == 2
    assert model_steps[0].get("前缀分叉") is None
    div = model_steps[1].get("前缀分叉") or ""
    assert "messages[0].section[1]" in div
    assert model_steps[1].get("缓存") == "100/1000"
    # Verify zero PII leaked in either trace or logs
    joined = div + "\n" + caplog.text
    assert secret_user not in joined and secret_sys not in joined


# ---------------------------------------------------------------------------
# 3. Turn Ordering, Narrowed _superseded(), Queue Coalescing & Monotonic Time
# ---------------------------------------------------------------------------

def test_superseded_allows_readonly_tools_and_blocks_mutating_tools(monkeypatch):
    monkeypatch.setenv("VIOLET_REPLY_RECHECK", "1")
    from violet_runtime import Turn, VioletRuntime

    rt = VioletRuntime.__new__(VioletRuntime)
    rt.buffers, rt.buffer, rt.turn_queue, rt._scope_queues = {}, None, queue.Queue(), {}
    rt._scope_of_channel = lambda _ch: "main"
    conv = ("wechat", "u1")
    rt.turn_queue.put(Turn([2], ["补充一句"], channel="wechat", peer_id="u1"))

    # Read-only tools MUST allow superseding
    for tool_name in (
        "query_memory",
        "note_feeling",
        "find_stickers",
        "web_search",
        "fetch_url",
        "look_up_meme",
        "violet-web__web_search",
        "violet-schedule__get_day_schedule",
        "android-phone__get_screen_state",
    ):
        rt._superseded_once = {}
        pipe = {
            "chat": {
                "messages": [{"role": "tool", "name": tool_name, "content": "{}"}],
                "tools_called": [tool_name],
                "mcp_permissions": {"android-phone__get_screen_state": "read"},
            }
        }
        assert rt._superseded(Turn([1], ["第一句"], channel="wechat", peer_id="u1"), conv, pipe) is True, tool_name

    # Side-effecting tools / actions / images MUST block superseding
    mutating_cases = [
        {"actions": [{"type": "reminder"}], "chat": {"messages": []}},
        {"chat": {"messages": [], "image_asset_ids": [7]}},
        {"chat": {"messages": [{"role": "tool", "name": "set_reminder", "content": "{}"}]}},
        {"chat": {"messages": [{"role": "tool", "name": "cancel_reminder", "content": "{}"}]}},
        {"chat": {"messages": [{"role": "tool", "name": "create_image", "content": "{}"}]}},
        {"chat": {"messages": [{"role": "tool", "name": "edit_image", "content": "{}"}]}},
        {"chat": {"messages": [{"role": "tool", "name": "save_sticker", "content": "{}"}]}},
        {"chat": {"messages": [{"role": "tool", "name": "qq_recall", "content": "{}"}]}},
        {"chat": {"messages": [{"role": "tool", "name": "qq_like", "content": "{}"}]}},
        {"chat": {"messages": [{"role": "tool", "name": "remember_meme", "content": "{}"}]}},
        {
            "chat": {
                "messages": [{"role": "tool", "name": "android-phone__torch_on", "content": "{}"}],
                "mcp_permissions": {"android-phone__torch_on": "write"},
            }
        },
    ]
    for pipe in mutating_cases:
        rt._superseded_once = {}
        assert rt._superseded(Turn([1], ["第一句"], channel="wechat", peer_id="u1"), conv, pipe) is False, pipe


def test_worker_coalesces_same_conversation_without_reordering_others():
    from violet_runtime import Turn, VioletRuntime

    rt = VioletRuntime.__new__(VioletRuntime)
    q: queue.Queue[Turn] = queue.Queue()
    t1 = Turn([1], ["甲1"], received_at="2026-11-28T13:05:31+08:00", channel="qq", peer_id="A")
    t_other1 = Turn([2], ["乙1"], received_at="2026-11-28T13:05:32+08:00", channel="qq", peer_id="B")
    t2 = Turn([3], ["甲2"], received_at="2026-11-28T13:05:39+08:00", channel="qq", peer_id="A")
    t_other2 = Turn([4], ["丙1"], received_at="2026-11-28T13:05:40+08:00", channel="wechat", peer_id="C")
    t3 = Turn([5], ["甲3"], received_at="2026-11-28T13:05:45+08:00", channel="qq", peer_id="A")
    for t in (t1, t_other1, t2, t_other2, t3):
        q.put(t)

    first = q.get_nowait()
    merged = rt._coalesce_queued_turn(q, first)
    q.task_done()

    assert merged.inbound_ids == [1, 3, 5]
    assert merged.texts == ["甲1", "甲2", "甲3"]
    assert merged.received_at == "2026-11-28T13:05:45+08:00"

    # Other conversations stay in exact relative FIFO order, and q.join() completes cleanly
    rem1 = q.get_nowait()
    q.task_done()
    rem2 = q.get_nowait()
    q.task_done()
    assert [rem1.peer_id, rem2.peer_id] == ["B", "C"]
    assert q.empty()
    q.join()


def test_superseded_turn_skips_orphan_memory_job_and_monotonic_causal_order(isolated_data, violetdb, monkeypatch):
    from ai.agents.base_agent import _CALL_CONTEXT
    from ai.agents.chat_agent import ChatAgent
    from violet_runtime import MessageSender, Turn, VioletRuntime

    monkeypatch.setenv("VIOLET_REPLY_RECHECK", "1")
    monkeypatch.setenv("VIOLET_ASYNC_MEMORY", "1")

    class FakeClient:
        def __init__(self):
            self.sent: list[str] = []

        def send_text(self, text, client_id=None):
            self.sent.append(text)
            return {"ret": 0}

    class FakeMemoryWorker:
        def __init__(self):
            self.enqueued: list[tuple[str, str, int | None]] = []
            self.ready: list[tuple[str, str | None]] = []

        def enqueue(self, turn_id, user_message, message_id):
            self.enqueued.append((turn_id, user_message, message_id))
            return turn_id

        def mark_ready(self, turn_id, assistant_reply):
            self.ready.append((turn_id, assistant_reply))

    # --- Part A: Superseded Turn A (read-only tool only) skips orphan memory job; Turn B folds Turn A text ---
    client = FakeClient()
    mem_worker = FakeMemoryWorker()
    sender = MessageSender(client, violetdb, simulate_typing=False, sleep=lambda _: None)

    rt = VioletRuntime.__new__(VioletRuntime)
    rt.db = violetdb
    rt.client = client
    rt.sender = sender
    rt.buffers = {}
    rt.buffer = None
    rt.turn_queue = queue.Queue()
    rt._scope_queues = {}
    rt._workers_started = False
    rt.async_memory = True
    rt.memory_worker = mem_worker
    rt.agents = {"chat": None, "memory": None}
    rt.stats = {}
    rt._stats_lock = __import__("threading").Lock()
    rt.pipeline_lock = __import__("threading").RLock()
    rt._scope_locks = {}
    rt._scope_locks_guard = __import__("threading").Lock()
    rt._scope_of_channel = lambda _ch: "main"
    rt.sender_for = lambda _conv: sender
    rt.channel_context = lambda ch: SimpleNamespace(channel=ch, channel_type="wechat", label="微信")
    rt._before_pipeline = lambda *_a, **_kw: None
    rt._answer_approval = lambda *_a, **_kw: False
    rt.tracker = SimpleNamespace(note_eve_reply=lambda *_a, **_kw: None)

    # Queue Turn B while Turn A is executing so Turn A gets superseded despite calling query_memory
    turn_b = Turn([102], ["对了周三改到下午三点"], received_at="2026-11-28T13:05:39+08:00", channel="wechat", peer_id="")
    turn_a = Turn([101], ["我下周三有个面试"], received_at="2026-11-28T13:05:31+08:00", channel="wechat", peer_id="")
    violetdb.add_inbound_message("m101", "u", 0, 1, "我下周三有个面试", channel="wechat")
    violetdb.add_inbound_message("m102", "u", 0, 1, "对了周三改到下午三点", channel="wechat")

    def runner_a(**kw):
        rt.turn_queue.put(turn_b)
        return {
            "chat": {
                "content": "旧回复",
                "messages": [{"role": "tool", "name": "query_memory", "content": "{}"}],
                "tools_called": ["query_memory"],
                "failed": False,
            },
            "errors": {},
            "chat_failed": False,
        }

    rt.pipeline_runner = runner_a
    rt.process_turn(turn_a)
    assert client.sent == []                                        # Turn A's stale reply dropped!
    assert mem_worker.enqueued == []                                # NO orphan assistant_reply=None memory job!

    def runner_b(**kw):
        return {
            "chat": {"content": "收到，周三下午三点面试加油", "messages": [], "failed": False},
            "errors": {},
            "chat_failed": False,
        }

    rt.pipeline_runner = runner_b
    next_turn = rt.turn_queue.get_nowait()
    rt.process_turn(next_turn)
    assert client.sent == ["收到，周三下午三点面试加油"]
    assert len(mem_worker.enqueued) == 1
    assert "我下周三有个面试" in mem_worker.enqueued[0][1]
    assert "对了周三改到下午三点" in mem_worker.enqueued[0][1]
    assert mem_worker.ready == [(next_turn.turn_id, "收到，周三下午三点面试加油")]

    # --- Part B: Non-superseded Turn A (set_reminder) + earlier-received Turn B preserves strict causal order ---
    violetdb.execute("DELETE FROM messages")
    rt._superseded_once = {}
    rt._superseded_texts = {}
    client.sent.clear()

    # Turn A (received 13:05:31, replied at 13:06:36 after set_reminder -> NOT superseded)
    monkeypatch.setattr(violetdb, "now", lambda: "2026-11-28T13:06:36+08:00")
    t_a2 = Turn([201], ["Msg38"], received_at="2026-11-28T13:05:31+08:00", channel="wechat", peer_id="")
    t_b2 = Turn([202], ["Msg40"], received_at="2026-11-28T13:05:39+08:00", channel="wechat", peer_id="")
    rt.pipeline_runner = lambda **kw: {
        "chat": {
            "content": "Reply39",
            "messages": [{"role": "tool", "name": "set_reminder", "content": "{}"}],
            "tools_called": ["set_reminder"],
            "failed": False,
        },
        "errors": {},
        "chat_failed": False,
    }
    rt.turn_queue.put(t_b2)
    rt.process_turn(t_a2)

    # Turn B runs next with backdated received_at=13:05:39 (< Reply39's 13:06:36!)
    monkeypatch.setattr(violetdb, "now", lambda: "2026-11-28T13:07:10+08:00")
    rt.pipeline_runner = lambda **kw: {
        "chat": {"content": "Reply41", "messages": [], "failed": False},
        "errors": {},
        "chat_failed": False,
    }
    rt.process_turn(rt.turn_queue.get_nowait())

    recent = violetdb.get_recent_messages(limit=10)
    assert [(r["role"], r["content"]) for r in recent] == [
        ("user", "Msg38"),
        ("assistant", "Reply39"),
        ("user", "Msg40"),
        ("assistant", "Reply41"),
    ]
    # Msg40's persisted created_at was monotonically clamped >= Reply39's created_at
    assert recent[2]["created_at"] >= recent[1]["created_at"]

    # ChatAgent history NEVER merges Msg38\nMsg40 before Reply39
    agent = ChatAgent()
    tok = _CALL_CONTEXT.set({})
    try:
        msgs = agent.build_context_messages("Msg42")
    finally:
        _CALL_CONTEXT.reset(tok)
    dialogue = [(m["role"], m["content"]) for m in msgs[1:-1]]
    assert dialogue == [
        ("user", "Msg38"),
        ("assistant", "Reply39"),
        ("user", "Msg40"),
        ("assistant", "Reply41"),
    ]
