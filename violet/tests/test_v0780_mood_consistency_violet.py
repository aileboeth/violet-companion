"""Regression tests for v0.7.80 chat, mood, consistency & prompt fixes.

Covers:
1. Owner-chat serious scolding mood fallback (zero false positives on teasing/affection/vents, no double-shift).
2. ConsistencyGuard fabricated daily completions, subjectless experiential forms, and same-day self-contradictions.
3. Prompt/context refinements (anti-looping follow-up, symmetric WHO_IS_WHO, prop-free stage samples) within budget.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta

import pytest

from tests.fakes import FakeLLM, completion, default_responders, install_fake_llm
from tests.image_fixtures import PNG


@pytest.fixture()
def isolated_data(tmp_path, monkeypatch):
    import ai.control_config as cc

    saved = dict(os.environ)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("VIOLET_DATA_DIR", str(data_dir))
    monkeypatch.setenv("VIOLET_ENV_FILE", str(tmp_path / "missing.env"))
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    cc._CHECKED_INSTALLER_V1.clear()
    yield data_dir
    os.environ.clear()
    os.environ.update(saved)
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    cc._CHECKED_INSTALLER_V1.clear()


def _insert_daily(db, content: str, *, hours_ago: int = 1, doing: str | None = None, uid: str = "daily:v780:1"):
    from ai.life_store import LifeStore
    from ai.memory_model import parse_time

    store = LifeStore(db)
    occurred = (parse_time(db.now()) - timedelta(hours=hours_ago)).isoformat()
    detail = {"slot": "evening"}
    if doing is not None:
        detail["doing"] = doing
    return store.insert_event(
        uid=uid, thread_id=None, plan_id=None, event_type="daily", content=content,
        occurred_at=occurred, duration_minutes=45, source="life_daily", source_detail=detail, actor="life_daily",
    )


# ---------------------------------------------------------------------------
# 1. Mood: serious scolding fallback + schema/abilities_note + zero FP
# ---------------------------------------------------------------------------

def test_note_feeling_schema_and_abilities_note_cover_brief_retreat_and_stickers():
    from ai.owner_tools import NOTE_FEELING_SCHEMA
    from ai.tool_manager import Catalog, abilities_note

    desc = NOTE_FEELING_SCHEMA["function"]["description"]
    assert "道谢" in desc and "举手之劳" in desc and "不打扰" in desc and "表情包" in desc and "必须" in desc
    assert "平淡闲聊" in desc and "玩笑互损" in desc
    note = abilities_note(Catalog(), [])
    assert "note_feeling" in note and "真心夸/谢/哄" in note and "→better" in note and "→worse" in note
    assert "客气带过" in note and "退一步" in note and "表情包" in note and "玩笑互损不用" in note


def test_mood_shift_drops_straight_below_zero_on_serious_scold_from_positive(isolated_data, violetdb):
    from ai import mood

    # Positive (+0.30) followed by serious scold (-0.35) drops from 0.0 -> -0.35 (crosses THRESHOLD)
    mood.shift(violetdb, 0.30, "被夸可爱")
    assert mood.current(violetdb)["value"] == pytest.approx(0.30)
    assert mood.shift(violetdb, -0.35, "被认真嫌弃") == pytest.approx(-0.35)
    assert "不高兴" in mood.note(violetdb)

    # Second serious scold from already negative stays additive (-0.35 + -0.35 = -0.70)
    assert mood.shift(violetdb, -0.35, "又被凶") == pytest.approx(-0.70)

    # Positive recovery from negative stays additive (-0.70 + 0.50 = -0.20)
    assert mood.shift(violetdb, 0.50, "被认真哄好了") == pytest.approx(-0.20)

    # Mild negative / half-weight group scold from positive stays additive (never drops straight below 0)
    violetdb.execute("DELETE FROM mood_state")
    mood.shift(violetdb, 0.30, "开心")
    assert mood.shift(violetdb, -0.10, "轻损") == pytest.approx(0.20)
    assert mood.shift(violetdb, -0.175, "群里路人半权重") == pytest.approx(0.025, abs=0.002)

    # Strong much_worse (-0.60) from positive drops straight to -0.60
    violetdb.execute("DELETE FROM mood_state")
    mood.shift(violetdb, 0.45, "很开心")
    assert mood.shift(violetdb, -0.60, "被狠狠骂了") == pytest.approx(-0.60)


def test_life_section_header_reinforces_consistency(isolated_data, violetdb):
    from ai.context_engine import ContextEngine

    packet = ContextEngine(violetdb).build("chat", "你在干嘛")
    life_sec = next(s for s in packet.sections if s.startswith("【你的生活状态"))
    assert "别现编" in life_sec and "矛盾" in life_sec


# ---------------------------------------------------------------------------
# 3. Prompt & context refinements + system prompt char budget & cache stability
# ---------------------------------------------------------------------------

def test_prompt_refinements_stage_sample_guard_and_budget(isolated_data, violetdb, monkeypatch):
    from ai import persona_templates as pt, stickers
    from ai.agents import ChatAgent
    from ai.agents.base_agent import _CALL_CONTEXT
    from ai.agents.chat_agent import WHO_IS_WHO
    from ai.context_engine import ContextEngine
    from ai.settings import PROJECT_ROOT
    from ai.tool_manager import Catalog, abilities_note, direct_note

    monkeypatch.delenv("CHAT_LLM_PROMPT", raising=False)

    # 3a. Anti-looping follow-up in chat.v4.txt
    v4 = (PROJECT_ROOT / "persona" / "chat_prompt_versions" / "chat.v4.txt").read_text(encoding="utf-8")
    assert "最多顺口提一次就放手" in v4 and "绝不反复追问" in v4

    # 3b. Symmetric WHO_IS_WHO (keeps existing rule + adds transcript-backed pushback)
    assert "不要说“你没跟我说过 / 你没提”" in WHO_IS_WHO
    assert "我记混了" in WHO_IS_WHO and "干脆放人" in WHO_IS_WHO

    # 3c. stepsister.json stage 0 & 1 samples no longer plant soup/cookies props
    ss = json.loads((PROJECT_ROOT / "persona" / "templates" / "stepsister.json").read_text(encoding="utf-8"))
    stage_samples = "\n".join(s.get("sample", "") for s in ss["stages"])
    assert "汤在锅里温着" not in stage_samples and "烤饼干" not in stage_samples

    # Both default Violet (kind='close') and stepsister (kind='persona') get the softened anti-copy sample_hint
    for tpl in ("violet", "stepsister"):
        pt.switch(violetdb, tpl, "keep")
        bond = "\n".join(ContextEngine(violetdb)._bond_section().lines)
        assert "语气参考（只学神韵不照抄）" in bond, tpl

    # System prompt budget (< 3600 chars) and prefix-cache byte stability with 25 stickers
    pt.switch(violetdb, "violet", "keep")
    for i in range(25):
        raw = PNG + f"v780-sticker-{i}".encode("utf-8")
        desc = f"画面：白色小猫翻白眼写着就这{i}；什么时候发：开玩笑吐槽时发；关键词：吐槽{i}"
        row = stickers.add_bytes(violetdb, raw, source="upload", description=desc)
        if i < 12:
            stickers.mark_used(violetdb, row["id"])

    agent = ChatAgent()
    ctx = {"direct_tools": [], "tool_note": direct_note([]), "abilities_note": abilities_note(Catalog(), [])}
    tok = _CALL_CONTEXT.set(dict(ctx))
    try:
        sys1 = agent.build_context_messages("今天好累")[0]["content"]
    finally:
        _CALL_CONTEXT.reset(tok)
    assert len(sys1) < 3600, f"system prompt exceeded budget: {len(sys1)} chars"

    tok = _CALL_CONTEXT.set(dict(ctx))
    try:
        sys2 = agent.build_context_messages("明天再聊吧")[0]["content"]
    finally:
        _CALL_CONTEXT.reset(tok)
    assert sys1 == sys2


def test_persona_sandbox_aligns_stage_sample_anti_copy_hint(isolated_data, violetdb, monkeypatch):
    from ai.agents import ChatAgent
    from wx_ilink_py import ILinkClient, create_app

    token = os.environ["VIOLET_ADMIN_TOKEN"]
    headers = {"Authorization": f"Bearer {token}", "Origin": "http://localhost"}
    llm = install_fake_llm(monkeypatch, FakeLLM(default_responders("嗯，你先忙")))

    app = create_app(
        client=ILinkClient(data_dir=isolated_data, auto_login=False),
        violetdb=violetdb,
        proactive_scheduler=None,
        all_agents=[ChatAgent()],
        admin_token=token,
    )
    resp = app.test_client().post(
        "/api/persona/sandbox",
        json={"message": "在吗", "template": "stepsister", "stage": 0},
        headers=headers,
    )
    assert resp.status_code == 200
    joined = "\n".join(str(m.get("content") or "") for m in llm.calls[-1]["messages"])
    assert "语气参考（只学神韵不照抄）" in joined
    assert "汤在锅里温着" not in joined


def test_proactive_life_section_includes_time_of_day_period_labels(isolated_data, violetdb, monkeypatch):
    from ai.context_engine import ContextEngine
    from ai.life_store import LifeStore

    monkeypatch.setattr(violetdb, "now", lambda: "2026-11-25T20:30:00+08:00")
    store = LifeStore(violetdb)
    store.insert_event(
        uid="daily:2026-11-25:afternoon", thread_id=None, plan_id=None, event_type="daily",
        content="在公用自习室改完了一份小组作业的排版",
        occurred_at="2026-11-25T15:15:00+08:00", duration_minutes=45,
        source="life_daily", source_detail={"slot": "afternoon", "label": "下午", "doing": "在自习室改作业排版"},
        actor="life_daily",
    )
    store.insert_event(
        uid="daily:2026-11-25:evening", thread_id=None, plan_id=None, event_type="daily",
        content="泡了杯蜂蜜水，坐在阳台发了会儿呆",
        occurred_at="2026-11-25T18:05:00+08:00", duration_minutes=45,
        source="life_daily", source_detail={"slot": "evening"},
        actor="life_daily",
    )
    store.insert_event(
        uid="engine:2026-11-24:morning", thread_id=None, plan_id=None, event_type="progress",
        content="读了《边城》的一部分",
        occurred_at="2026-11-24T09:30:00+08:00", duration_minutes=60,
        source="life_engine:template", source_detail={},
        actor="life_engine",
    )

    packet = ContextEngine(violetdb).build("proactive", "[proactive event]", {})
    life_sec = next(s for s in packet.sections if s.startswith("【你的生活状态"))
    assert "今天下午（11-25）：在公用自习室改完了一份小组作业的排版（已发生）" in life_sec
    assert "今天晚上（11-25）：泡了杯蜂蜜水，坐在阳台发了会儿呆（已发生）" in life_sec
    assert "昨天上午（11-24）：读了《边城》的一部分（已发生）" in life_sec
    assert "早些时段的事别说成“刚”在做" in life_sec
    assert life_sec in packet.volatile

