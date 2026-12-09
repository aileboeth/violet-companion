"""Regression tests for Violet campus slow-burn chat refactor (violet-campus-chat-and-cli-plan).

Covers:
1. Staged persona secret unlocking: quiet.json Stage 0-1 keeps objective base only (no childhood/marriage/stonewall
   paradox), Stage 2+ unlocks deep backstory & childhood encounter anchor across ContextEngine, Sandbox, TurnDecision,
   and StoryDirector; v1.3.0 hashes registered for lossless migration.
2. Anti-riddler contract: chat.v4.txt, story_store.py, proactive_scheduler.py, turn_decision.py, story_director.py,
   and story_recorder.py abolish fishing/0-info dodging and enforce concrete surface-fact increment + autonomous backbone.
3. Phone sensing participation switch (VIOLET_PHONE_SENSING_MODE): campus templates default to silent_dnd (sleep/DND
   gate still active, zero app/music/battery telemetry injected into chat/proactive prompts), one-click switchable to
   light / full via ControlStore & /api/control/phone-mcp.
4. Option B lightweight campus micro-atmosphere: campus templates allow character-perspective campus micro-atmosphere
   while preserving anti-hallucination guardrails (never fabricate user state, weather, new cast, or major past events).
5. Story ladder & relationship conflict elimination: strict stage_min (no seeded/normal downgrade), Stage 0 light campus
   seeds for all 4 anime campus templates, min_chat_days=4 gate on heavy drama seeds, and relationship.describe() never
   overlays generic "撒娇/想你" onto staged personas.
6. Adversarial fragmented dialogue scenario (2-5 char replies + half-day silence + repeated "怎么了/为啥对我这样"):
   end-to-end offline ChatAgent + TurnDecision prompt inspection verifies clean, non-riddler, stage-faithful context.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from ai.settings import PROJECT_ROOT
from tests.fakes import FakeLLM, default_responders, far_quiet_hours, install_fake_llm

TZ = timezone(timedelta(hours=8))


@pytest.fixture()
def isolated_data(tmp_path, monkeypatch):
    import ai.control_config as cc
    from ai import phone_events, phone_state

    saved = dict(os.environ)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("VIOLET_DATA_DIR", str(data_dir))
    monkeypatch.setenv("VIOLET_ENV_FILE", str(tmp_path / "missing.env"))
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    cc._CHECKED_INSTALLER_V1.clear()
    phone_state.clear_cache()
    phone_events.reset()
    yield data_dir
    os.environ.clear()
    os.environ.update(saved)
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    cc._CHECKED_INSTALLER_V1.clear()
    phone_state.clear_cache()
    phone_events.reset()


def _make_scheduler(violetdb, tmp_path):
    from ai.proactive_scheduler import ProactiveScheduler

    cfg = tmp_path / "proactive.json"
    cfg.write_text(
        json.dumps(
            {
                "enabled": True,
                "quiet_hours": far_quiet_hours(),
                "daily_message_limit": 3,
                "min_minutes_after_user_message": 90,
                "min_minutes_between_proactive_messages": 180,
                "random_delay_minutes": {
                    k: [60, 60] for k in ("morning", "noon", "afternoon", "evening", "night", "other")
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return ProactiveScheduler(chat_agent=None, send_messages=lambda *_a: None, config_path=cfg)


# ---------------------------------------------------------------------------
# 1. Staged secret unlocking & v1.3.0 migration hashes
# ---------------------------------------------------------------------------

def test_quiet_staged_secret_unlocking_in_persona_context_sandbox_and_directors(isolated_data, violetdb, monkeypatch):
    from flask import Flask
    from ai import persona_templates as pt
    from ai.context_engine import ContextEngine
    from ai.persona import PersonaCore
    from ai.story_director import StoryDirector
    from wx_ilink_py.persona_routes import register_persona_routes

    pt.switch(violetdb, "quiet", "keep")
    core = PersonaCore.load()

    # Stage 0 & Stage 1: objective base only; ZERO childhood/marriage/stonewall paradox
    for st in (0, 1):
        pt.set_stage(None, st)
        rendered = core.render(stage_index=st)
        assert "独自在外租住" in rendered and "和家里关系疏离" in rendered
        for leaked in ("显赫家族", "联姻", "小时候", "偷跑", "绝不提前吐露", "坚决嘴硬", "绝不自爆"):
            assert leaked not in rendered, (st, leaked)

        pkt = ContextEngine(violetdb).build("chat", "你为什么对我挺客气又挺上心的？")
        stable_blob = "\n".join(s for s in pkt.sections if s not in set(pkt.volatile))
        assert "同班同学" in stable_blob and "独自在外租住" in stable_blob
        for leaked in ("显赫家族", "小时候", "偷跑", "绝不提前吐露", "坚决嘴硬", "绝不自爆"):
            assert leaked not in stable_blob, (st, leaked)

        brief = StoryDirector(violetdb)._persona_brief()
        assert "独自在外租住" in brief["origin"]
        assert "显赫家族" not in brief["origin"] and "小时候" not in brief["origin"]

    # Stage 2+: deep origin, childhood encounter backstory, and late personality unlock cleanly
    for st in (2, 4):
        pt.set_stage(None, st)
        rendered = core.render(stage_index=st)
        assert "显赫家族" in rendered and "小时候" in rendered and "旧笔记本最前面" in rendered
        pkt = ContextEngine(violetdb).build("chat", "你那个旧本子写了好久吧")
        stable_blob = "\n".join(s for s in pkt.sections if s not in set(pkt.volatile))
        assert "显赫家族" in stable_blob and "小时候" in stable_blob

    # Sandbox preview also respects stage_index (Stage 0 hides deep secrets, Stage 2 unlocks them)
    pt.set_stage(None, None)
    monkeypatch.setenv("CHAT_LLM_MODEL", "mock-chat")
    llm = install_fake_llm(monkeypatch, FakeLLM(default_responders("刚好顺手而已，图书馆靠窗挺安静")))
    app = Flask(__name__)
    register_persona_routes(app, violetdb)
    client = app.test_client()

    r0 = client.post("/api/persona/sandbox", json={"template": "quiet", "stage": 0, "message": "干啥呢"})
    assert r0.status_code == 200
    sys0 = llm.calls[-1]["messages"][0]["content"]
    assert "独自在外租住" in sys0 and "小时候" not in sys0 and "显赫家族" not in sys0

    r2 = client.post("/api/persona/sandbox", json={"template": "quiet", "stage": 2, "message": "干啥呢"})
    assert r2.status_code == 200
    sys2 = llm.calls[-1]["messages"][0]["content"]
    assert "显赫家族" in sys2 and "小时候" in sys2


def test_v130_hashes_registered_for_all_four_campus_templates():
    from ai import persona_templates as pt

    expected_v130 = {
        "quiet": "6695a091c0952338625c5d601257402fb1ad17ec66b7a97966bee3b24d20179b",
        "stepsister": "2a102999a885edad8295e1012094655b08935d62440067938249ad6be4a9990a",
        "childhood": "f111168246d94e869245007929f2bef747fb9d9047808a092315505fad72f049",
        "junior": "d75550b4dc03cc2c06dd13b1d7ad9b78b6b933292e435429d50451ae6c169d4e",
    }
    for key, sha in expected_v130.items():
        assert sha in pt._LEGACY_SHIPPED_FILE_SHA256[key], key


# ---------------------------------------------------------------------------
# 2. Anti-riddler contract & autonomous climax across all layers
# ---------------------------------------------------------------------------

def test_anti_riddler_and_autonomous_backbone_contracts(isolated_data, violetdb):
    from ai import persona_templates as pt, story_director, story_store, turn_decision
    from ai.relationship import RelationshipView

    v4 = (PROJECT_ROOT / "persona" / "chat_prompt_versions" / "chat.v4.txt").read_text(encoding="utf-8")
    assert "禁谜语人" in v4 and "具体表层事实" in v4 and "绝不回“没什么/以后再说”空转" in v4
    assert len(v4) < 720

    # Story fallback outline: anti-riddler Act 1 + autonomous backbone Act 3 (never dump life decision)
    outline = story_director._fallback_outline_from_seed(
        "老宅打来的陌生号码", "家里催回去", "收到助理消息", "按自己心意回绝"
    )
    act1 = outline["acts"][0]
    act3 = outline["acts"][2]
    assert "具体表层事实增量" in act1["reveal_boundary"]
    assert "把追问权留给对方" not in act1["reveal_boundary"]
    assert "底线与主见" in act3["summary"] and "渴望得到对方的撑腰或答案" not in act3["summary"]
    assert "绝不道德绑架或把人生决定甩给对方" in act3["reveal_boundary"]
    assert "把决定权留给两人的真实互动" not in act3["reveal_boundary"]

    # StoryStore seeded/active footers enforce concrete increment and forbid fishing
    sample_arc = {
        "status": "seeded",
        "open_hook": "借到一本冷门参考书夹着勘误便签",
        "premise": "图书馆冷门参考书",
        "outline": outline,
        "current_act": 1,
    }
    _, _, f_fresh = story_store.format_active_arc_block(sample_arc, ripe_seeded=False)
    _, _, f_ripe = story_store.format_active_arc_block(sample_arc, ripe_seeded=True)
    _, _, f_act = story_store.format_active_arc_block({**sample_arc, "status": "active"})
    for f in (f_fresh, f_ripe):
        assert "把追问权留给对方" not in f and "自然露出一丝可察觉的小异常" not in f
        assert "具体" in f and "表层事实" in f
    assert "绝不把人生决定甩给对方" in f_act and "具体事实进展" in f_act

    # TurnDecision formatted note enforces increment over stonewalling
    note = turn_decision.format_decision_note({
        "emotion_tone": "清冷坦率",
        "response_plan": "先说家里发消息催寒假回去有点烦",
        "reveal_limit": "暂不展开深层家族背景",
    })
    assert "信息增量与边界" in note and "具体可接话的表层事实增量" in note

    # Proactive note for seeded & active story beats abolishes fishing
    pt.switch(violetdb, "quiet", "keep")
    sched = _make_scheduler(violetdb, isolated_data)
    p_seeded, _ = sched._compose_proactive_note(
        view=RelationshipView(stage="new", chat_days=1),
        level=0,
        since_user=400.0,
        sent_today=0,
        daily_limit=1,
        unanswered=[],
        life_events=[],
        upcoming=[],
        schedule_moments=[],
        recent=[],
        habit_note=None,
        class_ok=True,
        story_beat={"status": "seeded", "hook": "图书馆借到冷门参考书夹了页勘误便签"},
    )
    assert "不要讲前因后果" not in p_seeded and "把追问权留给对方" not in p_seeded
    assert "清晰具体、可接话的表层事实" in p_seeded

    p_active, _ = sched._compose_proactive_note(
        view=RelationshipView(stage="warming", chat_days=5),
        level=1,
        since_user=200.0,
        sent_today=0,
        daily_limit=3,
        unanswered=[],
        life_events=[],
        upcoming=[],
        schedule_moments=[],
        recent=[],
        habit_note=None,
        class_ok=True,
        story_beat={"status": "active", "hook": "本家助理又催寒假回去"},
    )
    assert "你自有主见" in p_active and "绝不把人生决定甩给对方" in p_active


# ---------------------------------------------------------------------------
# 3. Phone sensing participation switch (VIOLET_PHONE_SENSING_MODE)
# ---------------------------------------------------------------------------

def test_phone_sensing_mode_defaults_silent_dnd_for_campus_and_switchable(isolated_data, violetdb, monkeypatch, tmp_path):
    from flask import Flask
    from ai import control_config as cc, persona_templates as pt, phone_events, phone_state
    from ai.relationship import RelationshipView
    from wx_ilink_py.phone_mcp_routes import register_phone_mcp_routes

    monkeypatch.setenv("VIOLET_PHONE_CONTEXT", "1")
    monkeypatch.setenv("VIOLET_PHONE_EVENTS", "1")
    monkeypatch.delenv("VIOLET_PHONE_SENSING_MODE", raising=False)
    monkeypatch.delenv("VIOLET_PHONE_CONTEXT_CHAT", raising=False)

    sleeping_data = {
        "get_screen_state": {"screenOn": False, "stateDurationSeconds": 6 * 3600},
        "get_foreground_app": {"state": "current", "app": "抖音", "age_seconds": 300},
        "battery": {"percent": 42, "charging": True},
        "step_count": {"stepsToday": 0},
    }
    monkeypatch.setattr(phone_state, "_read", lambda calls=None: sleeping_data)
    now = datetime(2026, 12, 8, 9, 30, tzinfo=TZ)

    # All 4 anime campus templates default to silent_dnd under auto:
    # sleep_check() STILL works, while line("proactive") & line("chat") & phone_moment are suppressed!
    for key in ("quiet", "stepsister", "childhood", "junior"):
        pt.switch(violetdb, key, "keep")
        phone_state.clear_cache()
        assert phone_state.effective_sensing_mode() == "silent_dnd", key
        sleeping, reason = phone_state.sleep_check(now)
        assert sleeping is True and "sleeping" in reason, key
        assert phone_state.line("proactive") == "", key
        assert phone_state.line("chat") == "", key

    # Phone moments & phone timing text suppressed in silent_dnd
    pt.switch(violetdb, "quiet", "keep")
    phone_events._state["moment"] = (now, "主人刚起床：熄屏约 7 小时后，07:12 第一次解锁手机")
    sched = _make_scheduler(violetdb, tmp_path)
    assert sched._phone_moment(now) is None
    note_silent, _ = sched._compose_proactive_note(
        view=RelationshipView(stage="new", chat_days=1), level=0, since_user=200.0,
        sent_today=0, daily_limit=1, unanswered=[], life_events=[], upcoming=[],
        schedule_moments=[], recent=[], habit_note=None, class_ok=True,
    )
    assert "刷视频" not in note_silent and "屏幕连续熄灭" not in note_silent

    # Default violet resolves auto -> light (proactive line on, chat line off by default)
    pt.switch(violetdb, "violet", "keep")
    phone_state.clear_cache()
    assert phone_state.effective_sensing_mode() == "light"
    assert "【主人手机此刻" in phone_state.line("proactive")
    assert phone_state.line("chat") == ""

    # One-click ControlStore switch on quiet: auto -> light -> full -> silent_dnd
    pt.switch(violetdb, "quiet", "keep")
    store = cc.ControlStore()
    store.save({"VIOLET_PHONE_SENSING_MODE": "light"}, "admin", "test-light", apply=store.apply_to_environ)
    phone_state.clear_cache()
    assert phone_state.effective_sensing_mode() == "light"
    assert "【主人手机此刻" in phone_state.line("proactive")
    assert phone_state.line("chat") == ""
    assert sched._phone_moment(now) is not None

    store.save({"VIOLET_PHONE_SENSING_MODE": "full"}, "admin", "test-full", apply=store.apply_to_environ)
    phone_state.clear_cache()
    assert phone_state.effective_sensing_mode() == "full"
    assert "【主人手机此刻" in phone_state.line("chat")

    # /api/control/phone-mcp reports sensing.configured and sensing.effective
    app = Flask(__name__)
    register_phone_mcp_routes(app)
    res = app.test_client().get("/api/control/phone-mcp").get_json()
    assert res["ok"] is True
    assert res["data"]["sensing"] == {"configured": "full", "effective": "full"}


# ---------------------------------------------------------------------------
# 4. Option B lightweight campus micro-atmosphere
# ---------------------------------------------------------------------------

def test_campus_micro_atmosphere_in_life_section_for_school_personas_only(isolated_data, violetdb):
    from ai import persona_templates as pt
    from ai.context_engine import ContextEngine

    pt.switch(violetdb, "quiet", "keep")
    pkt_campus = ContextEngine(violetdb).build("chat", "干啥呢")
    life_campus = next(s for s in pkt_campus.sections if s.startswith("【你的生活状态"))
    assert "轻量校园微氛围" in life_campus
    assert "绝不编对方此刻状态、真实天气或新人物" in life_campus

    pt.switch(violetdb, "violet", "keep")
    pkt_violet = ContextEngine(violetdb).build("chat", "干啥呢")
    life_violet = next(s for s in pkt_violet.sections if s.startswith("【你的生活状态"))
    assert "轻量校园微氛围" not in life_violet


# ---------------------------------------------------------------------------
# 5. Story ladder (strict stage_min + min_chat_days) & relationship conflict fix
# ---------------------------------------------------------------------------

def test_story_director_strict_stage_min_and_min_chat_days_no_downgrade(isolated_data, violetdb, monkeypatch):
    from ai import persona_templates as pt
    from ai.story_director import StoryDirector
    from ai.story_store import StoryStore

    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_STORY_PACE", "normal")
    monkeypatch.setenv("VIOLET_DECISION_MODEL", "")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "")
    monkeypatch.setenv("CHAT_LLM_MODEL", "")

    # All 4 anime campus templates have a Stage 0 light campus seed
    for key in ("quiet", "stepsister", "childhood", "junior"):
        tpl = json.loads((PROJECT_ROOT / "persona" / "templates" / f"{key}.json").read_text(encoding="utf-8"))
        light0 = [s for s in tpl["story_seeds"] if s.get("stage_min") == 0 and s.get("tone") == "light"]
        assert light0, f"{key} missing Stage 0 light campus seed"

    pt.switch(violetdb, "quiet", "keep")
    store = StoryStore(violetdb)
    director = StoryDirector(violetdb)

    # Day 1 (Stage 0): 10 turns over 6 hours -> starts Stage 0 light seed, NEVER quiet_old_manor_call
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=TZ)
    for i in range(10):
        violetdb.add_user_message("text", f"第{i + 1}条聊课业", created_at=(t0 + timedelta(minutes=i * 20)).isoformat())
    r1 = director.start_new_arc(force=False, now_iso=(t0 + timedelta(hours=6)).isoformat())
    assert r1["outcome"] == "started" and r1["arc"]["arc_key"] == "seed:quiet_library_note"
    assert r1["arc"]["stage_min"] == 0
    assert director._stage_allows_advance(r1["arc"]) is True
    store.resolve_arc(r1["arc"]["id"], "一起讨论了参考书便签", now=(t0 + timedelta(hours=8)).isoformat())

    # Still Day 1 (Stage 0): even after cooldown + turns, stage_min=1 drama MUST NOT sneak in (normal pace has NO -1 downgrade!)
    t_day2 = datetime(2026, 12, 2, 12, 0, tzinfo=TZ)
    violetdb.add_user_message("text", "第二天聊", created_at=t_day2.isoformat())
    violetdb.add_user_message("text", "下午有课", created_at=(t_day2 + timedelta(minutes=10)).isoformat())
    assert director.start_new_arc(force=False, now_iso=(t_day2 + timedelta(hours=1)).isoformat())["outcome"] == "stage_gated"

    # Also verify _stage_allows_advance refuses seeded downgrade under slow & normal paces
    manual_stage1 = store.create_arc(
        arc_key="seed:test_gate", source="seed", title="测试门控", tone="drama", stage_min=1,
        premise="p", he_direction="he", open_hook="h", status="seeded",
    )
    assert director._stage_allows_advance(manual_stage1) is False
    monkeypatch.setenv("VIOLET_STORY_PACE", "slow")
    assert director._stage_allows_advance(manual_stage1) is False
    monkeypatch.setenv("VIOLET_STORY_PACE", "normal")
    store.abandon_arc(manual_stage1["id"], reason="cleanup", now=(t_day2 + timedelta(hours=2)).isoformat())

    # Day 3 (chat_days == 3 -> auto Stage 1, but < min_chat_days=4 for quiet_old_manor_call): still gated!
    t_day3 = datetime(2026, 12, 3, 18, 0, tzinfo=TZ)
    violetdb.add_user_message("text", "第三天聊", created_at=t_day3.isoformat())
    violetdb.add_user_message("text", "晚上吃什么", created_at=(t_day3 + timedelta(minutes=10)).isoformat())
    assert director.start_new_arc(force=False, now_iso=(t_day3 + timedelta(hours=1)).isoformat())["outcome"] == "stage_gated"

    # Day 4 (chat_days == 4 -> Stage 1 + >= 4 chat days): quiet_old_manor_call unlocks cleanly!
    t_day4 = datetime(2026, 12, 4, 18, 0, tzinfo=TZ)
    violetdb.add_user_message("text", "第四天了", created_at=t_day4.isoformat())
    violetdb.add_user_message("text", "图书馆人少", created_at=(t_day4 + timedelta(minutes=10)).isoformat())
    r2 = director.start_new_arc(force=False, now_iso=(t_day4 + timedelta(hours=1)).isoformat())
    assert r2["outcome"] == "started" and r2["arc"]["arc_key"] == "seed:quiet_old_manor_call"


def test_relationship_describe_never_overlays_generic_coyness_on_staged_personas(isolated_data, violetdb):
    from ai import persona_templates as pt
    from ai.context_engine import ContextEngine
    from ai.relationship import RelationshipView, describe

    stage1 = {"index": 1, "total": 5, "label": "不动声色"}
    stage2 = {"index": 2, "total": 5, "label": "不安"}

    # Staged persona: no generic "偶尔撒个娇/说一句有点想对方" or "可以明显黏人一点" overlay
    assert describe(RelationshipView(stage="warming", chat_days=4), persona_stage=stage1) == ""
    assert describe(RelationshipView(stage="close", chat_days=12, evidence=["聊过 12 天"]), persona_stage=stage2) == ""
    # Cooled & distance still work for staged personas
    assert "有好一阵子没聊了" in describe(RelationshipView(stage="warming", chat_days=12, cooled=True), persona_stage=stage1)
    assert "保持轻松友好的距离" in describe(RelationshipView(stage="distance", chat_days=4), persona_stage=stage1)

    # Unstaged persona (persona_stage=None) keeps generic progression descriptions
    assert "偶尔撒个娇" in describe(RelationshipView(stage="warming", chat_days=4), persona_stage=None)
    assert "已经很亲近了" in describe(RelationshipView(stage="close", chat_days=12, evidence=["聊过 12 天"]), persona_stage=None)

    # End-to-end ContextEngine for quiet at Day 4 (Stage 1 不动声色): ZERO "偶尔撒个娇/说一句有点想对方"
    pt.switch(violetdb, "quiet", "keep")
    for d in range(1, 5):
        violetdb.add_user_message("text", f"第{d}天你好", created_at=f"2026-12-0{d}T12:00:00+08:00")
    bond = "\n".join(ContextEngine(violetdb)._bond_section().lines)
    assert "不动声色" in bond
    assert "偶尔撒个娇" not in bond and "说一句有点想对方" not in bond


# ---------------------------------------------------------------------------
# 6. Adversarial fragmented dialogue scenario (2-5 chars + silence + repeated "怎么了/为啥对我这样")
# ---------------------------------------------------------------------------

def test_adversarial_fragmented_replies_and_repeated_probing_context_cleanliness(isolated_data, violetdb, monkeypatch):
    from ai import persona_templates as pt, turn_decision
    from ai.agents.base_agent import BaseAgent
    from ai.agents.chat_agent import ChatAgent
    from ai.story_store import StoryStore

    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_DECISION_MODE", "smart")
    monkeypatch.setenv("VIOLET_PHONE_CONTEXT", "1")
    monkeypatch.setenv("CHAT_LLM_MODEL", "mock-chat")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "mock-mem")

    pt.switch(violetdb, "quiet", "keep")
    # Simulate Day 1 fragmented 2-5 char user replies + 7-hour silence gap
    t0 = datetime(2026, 12, 8, 9, 0, tzinfo=TZ)
    violetdb.add_user_message("text", "早", created_at=t0.isoformat())
    violetdb.add_assistant_message("text", "早，刚到教室后排坐下", created_at=(t0 + timedelta(minutes=1)).isoformat())
    violetdb.add_user_message("text", "嗯", created_at=(t0 + timedelta(minutes=3)).isoformat())
    violetdb.add_assistant_message("text", "这节专业课讲义挺厚，你带书了没", created_at=(t0 + timedelta(minutes=4)).isoformat())
    violetdb.add_user_message("text", "带了", created_at=(t0 + timedelta(minutes=6)).isoformat())

    # 7 hours later (half-day silence): user probes "怎么了" / "为啥对我这样"
    t_late = t0 + timedelta(hours=7)
    monkeypatch.setattr(violetdb, "now", lambda: t_late.isoformat())

    # Seed Stage 0 light campus arc
    store = StoryStore(violetdb)
    store.create_arc(
        arc_key="seed:quiet_library_note",
        source="seed",
        title="旧书里夹着的勘误便签",
        tone="light",
        stage_min=0,
        premise="图书馆冷门参考书夹着勘误便签",
        he_direction="聊开课业与偏门书影",
        open_hook="在图书馆借到一本冷门参考书，里面夹了页勘误便签",
        status="seeded",
        now=(t0 + timedelta(hours=1)).isoformat(),
    )

    # Layer 1 TurnDecision fires on probing "怎么了？你为啥对我这样" and receives stage-0-safe origin + anti-riddler rules
    dec_calls: list[dict] = []

    def _dec_handler(kwargs):
        dec_calls.append(kwargs)
        msg = SimpleNamespace(
            content=json.dumps({
                "story_relevance": "subtle",
                "act_action": "reveal_hint",
                "emotion_tone": "清冷坦然",
                "character_note": "不卖关子，给顺理成章的同班理由",
                "response_plan": "说明同班见得多觉得你靠谱，顺口提图书馆旧书里的勘误便签",
                "reveal_limit": "直接给表层事实，不硬扯深层秘密",
                "suggested_tools": [],
                "tool_reason": "",
            }, ensure_ascii=False),
            tool_calls=None,
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg, finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=80, completion_tokens=30, total_tokens=110),
        )

    client_stub = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: _dec_handler(kw))))
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(lambda _cfg: client_stub))

    dec = turn_decision.decide_turn(violetdb, "怎么了？你为啥对我这样")
    assert dec["ran"] is True and dec["outcome"] == "ok"
    dec_sys = dec_calls[0]["messages"][0]["content"]
    dec_payload = json.loads(dec_calls[0]["messages"][1]["content"])
    assert "反谜语人硬规则" in dec_sys
    assert "显赫家族" not in dec_payload["persona"]["origin"]
    assert "小时候" not in dec_payload["persona"]["origin"]

    # Layer 2 ChatAgent receives: time gap mark, anti-riddler rules, campus micro-atmosphere, ZERO childhood/marriage leaks, ZERO phone telemetry
    llm = install_fake_llm(monkeypatch, FakeLLM(default_responders("同班平时见得多，觉得你做事靠谱而已\n刚在图书馆借到本参考书，里面夹了页挺有意思的勘误便签")))
    ChatAgent().run("怎么了？你为啥对我这样", call_context={"decision_note": dec["note"]})
    sent = llm.calls[-1]["messages"]
    sys_msg = sent[0]["content"]
    last_user = sent[-1]["content"]
    assert "禁谜语人" in sys_msg
    assert "显赫家族" not in sys_msg and "小时候" not in sys_msg and "联姻" not in sys_msg
    assert "绝不提前吐露" not in sys_msg and "坚决嘴硬" not in sys_msg
    assert "偶尔撒个娇" not in sys_msg
    assert "【主人手机此刻" not in last_user
    assert "具体可接话的表层事实增量" in last_user
    assert "把追问权留给对方" not in last_user
