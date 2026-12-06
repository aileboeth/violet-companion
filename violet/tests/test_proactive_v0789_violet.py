"""Regression tests for Violet v0.7.89 proactive deadlock, skip backoff, and drama daily_life fixes.

Offline only: uses isolated temp DB/data dir, fake clock/LLM, zero network calls.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from tests.fakes import FakeLLM, default_responders, far_quiet_hours, install_fake_llm

TZ = timezone(timedelta(hours=8))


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


def _make_scheduler(violetdb, tmp_path, chat_agent=None, send_fn=None, **cfg_overrides):
    from ai.proactive_scheduler import ProactiveScheduler

    cfg_path = tmp_path / "proactive.json"
    base = {
        "enabled": True,
        "quiet_hours": far_quiet_hours(),
        "daily_message_limit": 3,
        "min_minutes_after_user_message": 90,
        "min_minutes_between_proactive_messages": 180,
        "random_delay_minutes": {
            k: [60, 60] for k in ("morning", "noon", "afternoon", "evening", "night", "other")
        },
        "skip_backoff_minutes": [120, 240, 360],
    }
    base.update(cfg_overrides)
    cfg_path.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    sent: list[list[dict]] = []

    def _default_send(messages, event_id=None):
        sent.append(messages)
        return None

    sched = ProactiveScheduler(
        chat_agent=chat_agent,
        send_messages=send_fn or _default_send,
        config_path=cfg_path,
    )
    return sched, sent


# ---------------------------------------------------------------------------
# 1. context_engine._life_section neutral empty state (no [NO_REPLY] deadlock)
# ---------------------------------------------------------------------------

def test_context_engine_life_section_empty_is_neutral_without_no_reply(isolated_data, violetdb):
    from ai import persona_templates as pt
    from ai.context_engine import ContextEngine
    from ai.life_store import LifeStore

    pt.switch(violetdb, "quiet", "keep")
    store = LifeStore(violetdb)
    today = violetdb.now()[:10]
    store.insert_event(
        uid="daily:v0789:chore",
        thread_id=None,
        plan_id=None,
        event_type="daily",
        content="上午把玄关的鞋子摆齐了",
        occurred_at=f"{today}T09:00:00+08:00",
        duration_minutes=30,
        source="life_daily",
        source_detail={"slot": "morning", "shareable": False},
        actor="life_daily",
    )
    ev_share = store.insert_event(
        uid="daily:v0789:share",
        thread_id=None,
        plan_id=None,
        event_type="daily",
        content="在书店角落翻到一本旧诗集",
        occurred_at=f"{today}T14:00:00+08:00",
        duration_minutes=45,
        source="life_daily",
        source_detail={"slot": "afternoon", "shareable": True},
        actor="life_daily",
    )

    # Empty allowed_life_events -> neutral factual note, NO [NO_REPLY] push, honesty contract preserved
    pkt_empty = ContextEngine(violetdb).build(
        "proactive",
        "[proactive event]",
        {"event_context": {"conversation_state": {"allowed_life_events": []}}},
    )
    life_empty = next(s for s in pkt_empty.sections if s.startswith("【你的生活状态"))
    assert "[NO_REPLY]" not in life_empty
    assert "值得主动分享" not in life_empty
    assert "此刻没有额外要专门分享的生活日常事件" in life_empty
    assert "别现编已发生过的经历" in life_empty
    assert "严禁照抄原句或报流水账" in life_empty
    assert "玄关的鞋子" not in life_empty
    assert "旧诗集" not in life_empty

    # offered_story_beat still suppresses violet_life completely
    pkt_story = ContextEngine(violetdb).build(
        "proactive",
        "[proactive event]",
        {"event_context": {"conversation_state": {
            "offered_story_beat": {"id": 1, "title": "老宅来电"},
            "allowed_life_events": [],
        }}},
    )
    assert not any(s.startswith("【你的生活状态") for s in pkt_story.sections)

    # Populated allowed_life_events renders ONLY allowed items
    pkt_allow = ContextEngine(violetdb).build(
        "proactive",
        "[proactive event]",
        {"event_context": {"conversation_state": {"allowed_life_events": [
            {"id": ev_share, "content": "在书店角落翻到一本旧诗集", "occurred_at": f"{today}T14:00:00+08:00"},
        ]}}},
    )
    life_allow = next(s for s in pkt_allow.sections if s.startswith("【你的生活状态"))
    assert "旧诗集" in life_allow and "玄关的鞋子" not in life_allow


# ---------------------------------------------------------------------------
# 2. _compose_proactive_note long_quiet_first across level >= 1 & opening ban
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("level,expected_topic", [
    (0, "initial"),
    (1, "warming"),
    (2, "warm_active"),
    (3, "warm_deep"),
])
@pytest.mark.parametrize("rel_kind,rel_label,stage", [
    ("persona", "同班同学", {"label": "细心"}),
    ("close", "亲近（默认）", None),
])
def test_compose_proactive_note_long_quiet_first_covers_all_levels_and_bans_time_announcements(
    isolated_data, violetdb, tmp_path, level, expected_topic, rel_kind, rel_label, stage
):
    from ai.relationship import RelationshipView

    sched, _ = _make_scheduler(violetdb, tmp_path)
    note, topic = sched._compose_proactive_note(
        view=RelationshipView(stage="warming" if level >= 1 else "new", chat_days=5),
        level=level,
        since_user=360.0,
        sent_today=0,
        daily_limit=3,
        unanswered=[],
        life_events=[],
        upcoming=[],
        schedule_moments=[],
        recent=[],
        habit_note=None,
        class_ok=True,
        rel_kind=rel_kind,
        rel_label=rel_label,
        persona_stage=stage,
    )
    assert topic == expected_topic
    assert "今天还没和对方说过话" in note
    assert "仅在对方正在睡觉或明确正忙时才输出 [NO_REPLY]" in note
    assert "没有合适话头就直接输出 [NO_REPLY]" not in note
    assert "顺着此刻时段" not in note
    # Explicit anti-time-announcement opening ban
    assert "开头禁令" in note
    assert "早上了" in note and "晚上了" in note and "几点了" in note


def test_compose_proactive_note_long_quiet_first_respects_boundaries_and_life_events(
    isolated_data, violetdb, tmp_path
):
    from ai.relationship import RelationshipView

    sched, _ = _make_scheduler(violetdb, tmp_path)

    # distance strictly respected even after long silence
    note_dist, topic_dist = sched._compose_proactive_note(
        view=RelationshipView(stage="distance", chat_days=10),
        level=0,
        since_user=600.0,
        sent_today=0,
        daily_limit=1,
        unanswered=[],
        life_events=[],
        upcoming=[],
        schedule_moments=[],
        recent=[],
        habit_note=None,
        class_ok=True,
        rel_kind="persona",
        rel_label="同班同学",
    )
    assert topic_dist == "distance"
    assert "保持轻松友好的距离" in note_dist
    assert "今天还没和对方说过话" not in note_dist
    assert "开头禁令" in note_dist

    # less_proactive strictly respected even at level >= 1 after long silence
    note_less, topic_less = sched._compose_proactive_note(
        view=RelationshipView(stage="close", chat_days=10),
        level=2,
        since_user=600.0,
        sent_today=0,
        daily_limit=1,
        unanswered=[],
        life_events=[],
        upcoming=[],
        schedule_moments=[],
        recent=[],
        habit_note=None,
        class_ok=True,
        less_proactive=True,
        rel_kind="persona",
        rel_label="同班同学",
    )
    assert topic_less == "less_proactive"
    assert "少主动发消息" in note_less
    assert "今天还没和对方说过话" not in note_less

    # unanswered / sent_today >= 1 / short gap do NOT trigger long_quiet_first
    for kwargs in (
        {"unanswered": [{"at": "10:00", "hours": 2.0, "elapsed_hours": 2.0}], "sent_today": 0, "since_user": 600.0},
        {"unanswered": [], "sent_today": 1, "since_user": 600.0},
        {"unanswered": [], "sent_today": 0, "since_user": 180.0},
    ):
        note, _ = sched._compose_proactive_note(
            view=RelationshipView(stage="warming", chat_days=5),
            level=1,
            daily_limit=3,
            life_events=[],
            upcoming=[],
            schedule_moments=[],
            recent=[],
            habit_note=None,
            class_ok=True,
            rel_kind="persona",
            rel_label="同班同学",
            persona_stage={"label": "细心"},
            **kwargs,
        )
        assert "今天还没和对方说过话" not in note, kwargs

    # life_events note does NOT inject conflicting [NO_REPLY] push during long_quiet_first
    note_life, _ = sched._compose_proactive_note(
        view=RelationshipView(stage="warming", chat_days=5),
        level=1,
        since_user=420.0,
        sent_today=0,
        daily_limit=3,
        unanswered=[],
        life_events=[{"id": 1, "content": "下午在图书馆看了一会儿旧书", "type": "violet_daily_event"}],
        upcoming=[],
        schedule_moments=[],
        recent=[],
        habit_note=None,
        class_ok=True,
        rel_kind="persona",
        rel_label="同班同学",
        persona_stage={"label": "细心"},
    )
    assert "严禁照抄原句" in note_life
    assert "没合适话头直接输出 [NO_REPLY]" not in note_life


# ---------------------------------------------------------------------------
# 3. Skip backoff on [NO_REPLY] / failure & immediate reset on user message
# ---------------------------------------------------------------------------

def test_skip_backoff_steps_up_and_resets_immediately_on_user_message(
    isolated_data, violetdb, tmp_path, monkeypatch
):
    import ai.proactive_scheduler as ps
    from ai.agents import ChatAgent

    llm = install_fake_llm(monkeypatch, FakeLLM(default_responders("[NO_REPLY]")))
    llm.responders["fake-chat"] = lambda kw: "[NO_REPLY]"

    clock = [datetime(2026, 12, 6, 10, 0, tzinfo=TZ)]
    monkeypatch.setattr(ps, "now_china", lambda: clock[0])
    monkeypatch.setattr(violetdb, "now", lambda: clock[0].isoformat())

    sched, sent = _make_scheduler(violetdb, tmp_path, chat_agent=ChatAgent())
    violetdb.add_user_message("text", "早", created_at=(clock[0] - timedelta(hours=3)).isoformat())

    expected_steps = [120, 240, 360, 360]
    for step_idx, expected_minutes in enumerate(expected_steps, start=1):
        sched._set_next_proactive_at(clock[0] - timedelta(minutes=1))
        sched.tick()
        assert sent == []
        assert sched.consecutive_skip_count(clock[0]) == step_idx
        nxt = sched._get_next_proactive_at()
        assert nxt is not None
        gap = (nxt - clock[0]).total_seconds() / 60
        assert abs(gap - expected_minutes) < 1.0, (step_idx, gap, expected_minutes)
        assert sched.status_snapshot()["consecutive_skip_count"] == step_idx
        # Advance clock past the backed-off time for next iteration
        clock[0] = nxt + timedelta(minutes=1)

    # User sends a message -> both consecutive_skip_count and next_proactive_at reset cleanly
    violetdb.add_user_message("text", "刚忙完", created_at=clock[0].isoformat())
    assert sched.consecutive_skip_count(clock[0]) == 0
    sched.on_user_message()
    assert sched.consecutive_skip_count(clock[0]) == 0
    reset_gap = (sched._get_next_proactive_at() - clock[0]).total_seconds() / 60
    assert 58 <= reset_gap <= 61

    # Next skip starts fresh from 2h (120m) again, not 6h
    clock[0] = clock[0] + timedelta(hours=2)
    sched._set_next_proactive_at(clock[0] - timedelta(minutes=1))
    sched.tick()
    assert sched.consecutive_skip_count(clock[0]) == 1
    fresh_gap = (sched._get_next_proactive_at() - clock[0]).total_seconds() / 60
    assert abs(fresh_gap - 120) < 1.0

    # Calling on_user_message() alone (even without a new messages row) resets skip count via reset_event_id
    sched.on_user_message()
    assert sched.consecutive_skip_count(clock[0]) == 0


def test_skip_backoff_combines_unanswered_preserves_longer_delay_and_ignores_final_check_or_manual(
    isolated_data, violetdb, tmp_path, monkeypatch
):
    from ai import persona_templates as pt
    from ai import phone_state
    import ai.proactive_scheduler as ps
    from ai.agents import ChatAgent

    llm = install_fake_llm(monkeypatch, FakeLLM(default_responders("[NO_REPLY]")))
    llm.responders["fake-chat"] = lambda kw: "[NO_REPLY]"

    clock = [datetime(2026, 12, 6, 14, 0, tzinfo=TZ)]
    monkeypatch.setattr(ps, "now_china", lambda: clock[0])
    monkeypatch.setattr(violetdb, "now", lambda: clock[0].isoformat())

    # Stage 1 (warmth_level=1, daily_limit=3): matches production unanswered=1 skip loop
    pt.switch(violetdb, "quiet", "keep")
    pt.set_stage(None, 1)
    sched, sent = _make_scheduler(violetdb, tmp_path, chat_agent=ChatAgent())
    violetdb.add_user_message("text", "你好", created_at=(clock[0] - timedelta(hours=8)).isoformat())
    # 1 unanswered proactive sent 4 hours ago
    violetdb.execute(
        "INSERT INTO proactive_events (event_type, status, action_type, created_at, updated_at) "
        "VALUES ('scheduled_proactive_check', 'sent', 'chat', ?, ?)",
        ((clock[0] - timedelta(hours=4)).isoformat(), (clock[0] - timedelta(hours=4)).isoformat()),
    )
    assert sched.unanswered_count(clock[0]) == 1

    # With unanswered=1, 1st skip jumps straight to 4h (240m), 2nd skip caps at 6h (360m)
    sched._set_next_proactive_at(clock[0] - timedelta(minutes=1))
    sched.tick()
    assert sched.consecutive_skip_count(clock[0]) == 1
    gap1 = (sched._get_next_proactive_at() - clock[0]).total_seconds() / 60
    assert abs(gap1 - 240) < 1.0

    clock[0] = clock[0] + timedelta(hours=4, minutes=5)
    sched._set_next_proactive_at(clock[0] - timedelta(minutes=1))
    sched.tick()
    assert sched.consecutive_skip_count(clock[0]) == 2
    gap2 = (sched._get_next_proactive_at() - clock[0]).total_seconds() / 60
    assert abs(gap2 - 360) < 1.0

    # Manual force_run(send=True) must NOT mutate skip count or push next_proactive_at
    saved_next = sched._get_next_proactive_at()
    sched.force_run(send=True)
    assert sched.consecutive_skip_count(clock[0]) == 2
    assert sched._get_next_proactive_at() == saved_next

    # Longer existing next_proactive_at (e.g. night bucket 220m) must NOT be shortened by skip #1 (120m)
    violetdb.add_user_message("text", "回来啦", created_at=clock[0].isoformat())
    sched.on_user_message()
    clock[0] = clock[0] + timedelta(hours=3)
    long_target = clock[0] + timedelta(minutes=220)
    sched._set_next_proactive_at(long_target)
    chosen = sched._apply_skip_backoff(clock[0])
    assert chosen == long_target

    # final check (sleeping) keeps its 30-60m postpone and does NOT increment consecutive_skip_count
    monkeypatch.setenv("VIOLET_PHONE_CONTEXT", "1")
    monkeypatch.setattr(
        phone_state,
        "sleep_check",
        lambda now=None, *, sleep_in_hint=False: (True, "user likely sleeping"),
    )
    sched._set_next_proactive_at(clock[0] - timedelta(minutes=1))
    ev_id = violetdb.add_proactive_event("scheduled_proactive_check", status="planned", action_type="chat")
    sched._handle_pipeline_result(
        {"event_id": ev_id, "should_send": True, "chat": {"content": "醒了吗"}},
        event_context={},
        kind="scheduled",
    )
    assert sent == []
    assert sched.consecutive_skip_count(clock[0]) == 0
    sleep_gap = (sched._get_next_proactive_at() - clock[0]).total_seconds() / 60
    assert 30 <= sleep_gap <= 60


def test_send_failure_during_scheduled_proactive_applies_skip_backoff(
    isolated_data, violetdb, tmp_path, monkeypatch
):
    import ai.proactive_scheduler as ps

    clock = [datetime(2026, 12, 6, 15, 0, tzinfo=TZ)]
    monkeypatch.setattr(ps, "now_china", lambda: clock[0])
    monkeypatch.setattr(violetdb, "now", lambda: clock[0].isoformat())

    def failing_send(_messages, _event_id=None):
        raise RuntimeError("channel down")

    sched, _ = _make_scheduler(violetdb, tmp_path, send_fn=failing_send)
    violetdb.add_user_message("text", "你好", created_at=(clock[0] - timedelta(hours=3)).isoformat())
    sched._set_next_proactive_at(clock[0] + timedelta(minutes=45))
    ev_id = violetdb.add_proactive_event("scheduled_proactive_check", status="planned", action_type="chat")
    sched._handle_pipeline_result(
        {"event_id": ev_id, "should_send": True, "chat": {"content": "刚想起一件事"}},
        event_context={},
        kind="scheduled",
    )
    assert violetdb.get_proactive_event(ev_id)["status"] == "failed"
    assert sched.consecutive_skip_count(clock[0]) == 1
    gap = (sched._get_next_proactive_at() - clock[0]).total_seconds() / 60
    assert abs(gap - 120) < 1.0


# ---------------------------------------------------------------------------
# 4. daily_life._filter_drama_pool preserves calm shareables during drama arcs
# ---------------------------------------------------------------------------

def test_daily_life_drama_filter_preserves_calm_shareable_and_never_wipes_slot_shareables(
    isolated_data, violetdb, monkeypatch
):
    from ai import persona_templates as pt
    from ai.daily_life import DailyLife

    # Unit check on _filter_drama_pool
    pool_mixed = [
        {"done": "把书桌上的便签按顺序贴齐了", "doing": "在整理便签"},
        {"done": "去夜市逛了一圈买了小吃", "doing": "在夜市逛", "mood": "upbeat", "outing": True},
        {"done": "打游戏终于翻盘赢了一把", "doing": "在打翻盘局", "mood": "upbeat", "shareable": True},
        {"done": "一个人去校门口小面馆吃了碗面", "doing": "在吃面", "outing": True},
        {"done": "在书店最里面的架子前挑了一本冷门旧书", "doing": "在书店翻旧书", "shareable": True, "outing": True},
        {"done": "关着大灯只开台灯看了一部老电影", "doing": "开着台灯看老电影", "shareable": True},
    ]
    filtered = DailyLife._filter_drama_pool(pool_mixed)
    dones = [i["done"] for i in filtered]
    assert "把书桌上的便签按顺序贴齐了" in dones
    assert "在书店最里面的架子前挑了一本冷门旧书" in dones
    assert "关着大灯只开台灯看了一部老电影" in dones
    assert "去夜市逛了一圈买了小吃" not in dones
    assert "打游戏终于翻盘赢了一把" not in dones
    assert "一个人去校门口小面馆吃了碗面" not in dones

    # Fallback guard: when a slot's ONLY non-upbeat shareable item matches _UPBEAT_OUTING_RE, preserve it
    pool_only_boisterous_shareable = [
        {"done": "把玄关的鞋子摆整齐了", "doing": "在收拾玄关"},
        {"done": "路过街角花店时安静站了一会儿", "doing": "在花店门口发呆", "outing": True, "shareable": True},
        {"done": "和朋友去夜市玩得很开心", "doing": "在夜市逛", "outing": True, "mood": "upbeat", "shareable": True},
    ]
    filtered_fb = DailyLife._filter_drama_pool(pool_only_boisterous_shareable)
    fb_dones = [i["done"] for i in filtered_fb]
    assert "路过街角花店时安静站了一会儿" in fb_dones
    assert "和朋友去夜市玩得很开心" not in fb_dones

    # Never re-admit mood="upbeat" shareable even when it's the sole shareable in the slot
    pool_only_upbeat_shareable = [
        {"done": "在宿舍安静看了会儿书", "doing": "在看书"},
        {"done": "打游戏终于翻盘赢了一把，差点拍桌子喊出声", "doing": "在打翻盘局", "mood": "upbeat", "shareable": True},
    ]
    filtered_upbeat = DailyLife._filter_drama_pool(pool_only_upbeat_shareable)
    assert [i["done"] for i in filtered_upbeat] == ["在宿舍安静看了会儿书"]

    # End-to-end: during active drama climax, quiet & violet STILL produce shareable items across dates
    monkeypatch.setenv("VIOLET_DAILY_LIFE", "1")
    now_iso = "2026-12-06T16:00:00+08:00"
    violetdb.execute(
        "INSERT INTO story_arcs (arc_key, title, tone, status, premise, last_advanced_at, created_at, updated_at) "
        "VALUES ('drama-test-1', '老宅打来的陌生号码', 'drama', 'climax', '家里来电施压', ?, ?, ?)",
        (now_iso, now_iso, now_iso),
    )
    for key in ("quiet", "violet", "stepsister", "junior"):
        pt.switch(violetdb, key, "keep")
        dl = DailyLife(violetdb)
        dl.daily = {**dl.daily, "quiet_day_probability": 0.0}
        assert dl._has_active_drama_arc() is True
        shareable_seen = [
            item["done"]
            for offset in range(30)
            for item in dl.plan_for(date(2026, 12, 1) + timedelta(days=offset), TZ)
            if item.get("shareable")
        ]
        assert shareable_seen, f"{key} produced zero shareable daily items during active drama arc"


# ---------------------------------------------------------------------------
# 5. _after_proactive_sent safely calls story_recorder.record_proactive_turn
# ---------------------------------------------------------------------------

def test_after_proactive_sent_invokes_story_record_proactive_turn_and_handles_errors(
    isolated_data, violetdb, tmp_path, monkeypatch
):
    from ai import persona_templates as pt
    from ai import story_recorder
    import ai.proactive_scheduler as ps
    from ai.story_store import StoryStore

    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    pt.switch(violetdb, "quiet", "keep")
    pt.set_stage(None, 1)

    now = datetime(2026, 12, 6, 15, 0, tzinfo=TZ)
    monkeypatch.setattr(ps, "now_china", lambda: now)
    monkeypatch.setattr(violetdb, "now", lambda: now.isoformat())

    store = StoryStore(violetdb)
    arc = store.create_arc(
        arc_key="seed:quiet_old_manor_call",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="家里派助理施压要她转学和联姻",
        he_direction="正面拒绝家族安排，留在普通学校",
        open_hook="手机响起老宅助理的来电，要她转学和联姻",
        status="climax",
        now="2026-12-05T10:00:00+08:00",
    )
    store.append_update(arc["id"], turns_engaged_delta=2, now="2026-12-05T20:00:00+08:00")

    llm = install_fake_llm(monkeypatch, FakeLLM(default_responders("嗯")))
    llm.responders["fake-memory"] = lambda kw: json.dumps(
        {
            "touched": True,
            "new_revealed_beat": "已经发出拒绝，把转学和联姻都回绝了",
            "new_canon_detail": "正式回绝了家族的转学与联姻要求",
            "next_turn_brief": "风波已落地，之后自然聊日常即可",
            "resolved_now": True,
            "resolved_summary": "她在对方陪伴下正面回绝了家族的转学与联姻安排",
        },
        ensure_ascii=False,
    )

    sched, _ = _make_scheduler(violetdb, tmp_path)
    # Even when offered_story_beat is absent from event_context, _after_proactive_sent still passes sent_text to recorder
    sched._after_proactive_sent(
        event_context={"summary_topic": "warming", "conversation_state": {}},
        sent=[{"content": "拒绝发出去了。转学和联姻，我都回绝了。"}],
        event_id=901,
    )
    resolved = violetdb.fetch_one("SELECT status, resolved_summary FROM story_arcs WHERE id = ?", (arc["id"],))
    assert resolved is not None and resolved["status"] == "resolved"
    assert "回绝" in (resolved["resolved_summary"] or "")
    assert sched._get_next_proactive_at() is not None

    # Exception inside record_proactive_turn must NOT crash _after_proactive_sent or skip next_proactive_at update
    violetdb.execute("DELETE FROM proactive_settings WHERE key = 'next_proactive_at'")
    monkeypatch.setattr(
        story_recorder,
        "record_proactive_turn",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("recorder boom")),
    )
    sched._after_proactive_sent(
        event_context={"summary_topic": "warming", "conversation_state": {}},
        sent=[{"content": "今天风挺舒服的"}],
        event_id=902,
    )
    assert sched._get_next_proactive_at() is not None

