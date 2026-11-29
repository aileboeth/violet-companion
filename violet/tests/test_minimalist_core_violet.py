"""Regression tests for the Phase 3 minimalist memory, guard, and model-driven mood architecture."""

from __future__ import annotations


def test_mood_is_purely_model_driven_with_decay(violetdb):
    from ai import mood

    # Keyword-guess regex helpers are gone
    assert not hasattr(mood, "feel")
    assert not hasattr(mood, "scold_strength")
    assert not hasattr(mood, "owner_scold_fallback")

    assert mood.current(violetdb)["value"] == 0.0
    assert mood.note(violetdb) == ""

    # Model calls shift() via note_feeling
    mood.shift(violetdb, 0.5, "被夸了")
    assert mood.current(violetdb)["value"] == 0.5
    assert "心情不错" in mood.note(violetdb)
    assert "被夸了" in mood.note(violetdb)
    assert "被夸了" not in mood.note(violetdb, include_cause=False)

    # Serious negative shift drops straight below zero from positive mood
    mood.shift(violetdb, -0.45, "被认真凶了")
    assert mood.current(violetdb)["value"] <= -0.45
    assert "有点不高兴" in mood.note(violetdb)


def test_minimalist_consistency_guard_enforces_hard_technical_guards_only(violetdb, monkeypatch):
    from ai import persona_templates as pt
    from ai.consistency import CHECK_SPECS, ConsistencyGuard

    assert set(CHECK_SPECS) == {
        "leaked_draft",
        "unbacked_media_send",
        "promised_later_lookup",
        "forbidden_backstory",
        "identity_conflict",
        "camera_claim",
    }

    pt.switch(violetdb, "violet", "keep")
    guard = ConsistencyGuard(violetdb)

    # Ordinary conversational replies pass freely without brittle Chinese past-verb regexes
    for natural in (
        "我昨天去了海边冲浪",
        "我刚喝了一杯珍珠奶茶",
        "午饭端桌上了趁热吃",
        "今天有点冷记得多穿点",
    ):
        assert guard.check_reply(natural) == [], natural

    # 1. Leaked English drafting notes are caught
    assert [v.check for v in guard.check_reply("maybe don't use mechanical lines draft reply")] == ["leaked_draft"]

    # 2. Unbacked media send is caught when turn_sent_media=False, allowed when True
    assert [v.check for v in guard.check_reply("照片发给你啦", turn_sent_media=False)] == ["unbacked_media_send"]
    assert guard.check_reply("照片发给你啦", turn_sent_media=True) == []

    # 3. Promised later lookup is caught
    assert [v.check for v in guard.check_reply("我晚点帮你查一下天气")] == ["promised_later_lookup"]

    # 4. Forbidden backstory is caught
    assert [v.check for v in guard.check_reply("我妈妈昨天让我早点睡")] == ["forbidden_backstory"]

    # 5. Policy-gated identity_conflict & camera_claim respect VIOLET_IDENTITY_POLICY
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "immersive")
    assert guard.check_reply("我当然是真人啦") == []
    assert guard.check_reply("这是我刚拍的自拍") == []

    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "transparent")
    assert "identity_conflict" in [v.check for v in guard.check_reply("我当然是真人啦")]
    assert "camera_claim" in [v.check for v in guard.check_reply("这是我刚拍的自拍")]


def test_memory_agent_prompt_is_slimmed_and_onboarding_is_removed():
    from ai.agents.memory_agent import MEMORY_RULES, PROFILE_RULES, MemoryAgent

    assert len(MEMORY_RULES) + len(PROFILE_RULES) < 1200
    agent = MemoryAgent()
    tool_names = {t["function"]["name"] for t in agent._tools}
    assert "decline_profile_question" not in tool_names
    assert {"save_memory", "remember_profile_fact", "set_situation", "set_interaction_preference"} <= tool_names
