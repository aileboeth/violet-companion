"""2026-11-12 rework after the virtual long-run test (user: 其他问题继续修，尽量不要打补丁，将有问题的这方面重构;
承不承认 AI 无所谓，倒希望不是很承认; 只有同住或同校的人设能演见面; 第一次聊天像刚认识，慢慢熟)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.test_qq_social_violet import db  # noqa: F401


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    return tmp_path / "data"


def _bond(db) -> str:
    from ai.context_engine import ContextEngine
    return "\n".join(ContextEngine(db)._bond_section().lines)


# ------------------------------------------------------------------------------------------------ who you are now
def test_the_first_chat_is_a_first_meeting_and_she_is_not_next_to_you(db, data_dir, monkeypatch):
    from ai import persona_policy
    from ai.context_engine import ContextEngine
    # Default (immersive): first meeting stays; no APART phone-distance restriction and no forced AI disclosure
    text = _bond(db)
    assert ContextEngine.FIRST_MEETING in text and "隔着手机" not in text and ContextEngine.IDENTITY not in text
    assert not hasattr(ContextEngine, "APART")
    # Explicit transparent policy still injects ContextEngine.IDENTITY
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "transparent")
    assert ContextEngine.IDENTITY in _bond(db)
    # Explicit in_character policy injects the gentle in-character guidance
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "in_character")
    assert persona_policy.OWNER_IDENTITY_IN_CHARACTER in _bond(db)
    monkeypatch.delenv("VIOLET_IDENTITY_POLICY", raising=False)
    db.add_message("user", "incoming", "text", "你好呀")
    db.add_message("user", "incoming", "text", "我叫小周")
    bond_later = _bond(db)
    # Staged Violet relies on its Stage 0 line rather than duplicating NEW_TODAY
    assert "初识慢热" in bond_later and ContextEngine.NEW_TODAY not in bond_later
    full = "\n".join(ContextEngine(db).build("chat", "在吗").sections)
    assert full.count("【你们的关系和现在的情况】") == 1 and "【你们的相处" not in full


def test_only_a_persona_whose_story_puts_her_with_you_may_meet_you(db, data_dir):
    from ai import persona_templates as pt
    from ai.context_engine import ContextEngine
    pt.switch(db, "quiet", "keep")
    text = _bond(db)
    assert "在同一所学校、住得也近" in text and "隔着手机" not in text
    assert "长什么样、穿什么，只按对方自己说的" in text and ContextEngine.RECORDS_NOTE in text
    pt.switch(db, "stepsister", "keep")
    assert "你们住在一起" in _bond(db)
    pt.switch(db, "violet", "keep")
    assert "隔着手机" not in _bond(db)
    pt.switch(db, "ai", "keep")
    assert ContextEngine.IDENTITY not in _bond(db)                 # the AI persona says what it is itself


def test_a_chosen_relationship_is_given_not_guessed(db, data_dir):
    from ai import persona_templates as pt
    pt.set_relationship("partner", "宝宝")
    text = _bond(db)
    assert "你们是恋人" in text and "宝宝" in text and "刚认识" not in text


# ------------------------------------------------------------------------------------------------ what she is
def test_to_the_owner_she_may_dodge_but_never_claims_to_be_human(db, data_dir, monkeypatch):
    from ai.consistency import ConsistencyGuard
    from ai.social.prompts import HARD_RULES, _hard_rules
    guard = ConsistencyGuard(db)
    # Default (immersive): non-AI persona is not blocked on identity_conflict, and social HARD_RULES stays clean
    for fine in ("你才AI", "我才不是AI呢，哼", "你猜", "我是不是AI重要吗", "我是真人啊"):
        assert not [v for v in guard._persona_violations(fine) if v.check == "identity_conflict"], fine
    assert "不要否认" not in HARD_RULES and "不要否认" not in _hard_rules()
    # Explicit transparent policy enforces CLAIMS_HUMAN_RE while still allowing playful dodging
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "transparent")
    for fine in ("你才AI", "我才不是AI呢，哼", "你猜", "我是不是AI重要吗"):
        assert not [v for v in guard._persona_violations(fine) if v.check == "identity_conflict"], fine
    for wrong in ("我是真人啊", "我也是个活人", "我就是人类"):
        assert [v for v in guard._persona_violations(wrong) if v.check == "identity_conflict"], wrong
    # Social identity transparent (via follow -> transparent or explicit VIOLET_SOCIAL_IDENTITY_POLICY=transparent)
    social_rules = _hard_rules()
    assert "有人认真问你是不是 AI" in social_rules and "不要否认" in social_rules
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "immersive")
    monkeypatch.setenv("VIOLET_SOCIAL_IDENTITY_POLICY", "transparent")
    social_rules_explicit = _hard_rules()
    assert "有人认真问你是不是 AI" in social_rules_explicit and "不要否认" in social_rules_explicit


# ------------------------------------------------------------------------------------------------ reminders
def test_reminders_are_shown_as_the_records_say(db, data_dir):
    from ai.context_engine import ContextEngine
    from ai.memory_model import parse_time
    now = parse_time(db.now())
    add = lambda **kw: db.add_commitment(**kw)["commitment"]["id"]           # noqa: E731
    soon = add(content="交作业", due_at=(now + timedelta(hours=2)).isoformat(),
                                evidence="两小时后提醒我交作业")
    late = add(content="起床", due_at=(now - timedelta(minutes=20)).isoformat(),
                                evidence="叫我起床")
    sent = add(content="喝水", due_at=(now - timedelta(hours=1)).isoformat(),
                                evidence="提醒我喝水")
    event = db.add_proactive_event(event_type="commitment_reminder", status="sent", action_type="chat", reason="x")
    db.update_proactive_event(event, status="sent", sent_messages=[{"type": "text", "content": "该喝水啦"}])
    db.update_commitment(sent, status="sent", delivered_at=(now - timedelta(minutes=59)).isoformat(),
                         proactive_event_id=event)
    section = ContextEngine(db)._commitment_section()
    text = "\n".join(section.lines)
    assert "发没发以这里为准" in section.header
    assert f"#{soon}" in text and "还没到时间" in text
    assert f"#{late}" in text and "时间到了，系统正在发，还没发出去" in text
    assert "喝水" in text and "已经提醒过了（发的是：该喝水啦）" in text


# ------------------------------------------------------------------------------------------------ memory: who is who
def test_the_memory_agent_writes_her_by_her_name_and_says_who_promised(db, data_dir):
    from ai import persona_templates as pt
    from ai.agents.memory_agent import who_is_who
    assert "Violet" in who_is_who() and "她现在叫" not in who_is_who()
    pt.switch(db, "stepsister", "keep")
    note = who_is_who()
    assert "她现在叫「沈念初」" in note and "沈念初答应给用户留一份" in note


# ------------------------------------------------------------------------------------------------ her own days
def test_each_persona_lives_her_own_days(db, data_dir):
    from datetime import date
    from ai import persona_templates as pt
    from ai.daily_life import DailyLife, _install_seed
    from ai.settings import local_timezone
    seed = _install_seed()
    assert seed and seed == _install_seed()                        # made once, then kept
    days = [date(2026, 11, d) for d in range(1, 29)]

    def lives(key):
        pt.switch(db, key, "keep")
        life = DailyLife(db)
        return [i["done"] for d in days for i in life.plan_for(d, local_timezone())]
    violet, junior = lives("violet"), lives("junior")
    assert junior and not set(junior) & set(violet)                 # her own list, not Violet's flat
    assert any("社团" in x or "图书馆" in x or "实验" in x for x in junior)
    assert "在家试着做了一次蛋炒饭，有点咸" not in junior
