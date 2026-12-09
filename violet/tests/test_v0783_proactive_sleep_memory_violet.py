"""Regression suite for v0.7.83 ProactiveScheduler, PhoneSleep, Memory Date/Exclusion, and Pushback fixes.

Offline only: isolated temp DB/data dir, fake LLM/clock, zero network calls.
"""
from __future__ import annotations

import contextlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from tests.fakes import far_quiet_hours

TZ = timezone(timedelta(hours=8))


@contextlib.contextmanager
def memory_turn(user_message: str, turn_id: str = "t1", message_id: int | None = None):
    from ai.agents.base_agent import _CALL_CONTEXT

    token = _CALL_CONTEXT.set({"user_message": user_message, "turn_id": turn_id, "user_message_id": message_id})
    try:
        yield
    finally:
        _CALL_CONTEXT.reset(token)


def _make_scheduler(violetdb, tmp_path, **cfg_overrides):
    from ai.proactive_scheduler import ProactiveScheduler

    cfg_path = tmp_path / "proactive.json"
    base = {
        "enabled": True,
        "quiet_hours": far_quiet_hours(),
        "daily_message_limit": 3,
        "min_minutes_after_user_message": 90,
        "min_minutes_between_proactive_messages": 180,
        "random_delay_minutes": {k: [60, 60] for k in ("morning", "noon", "afternoon", "evening", "night", "other")},
    }
    base.update(cfg_overrides)
    cfg_path.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    sent: list[list[dict]] = []

    def fake_send(messages, event_id=None):
        sent.append(messages)
        return None

    sched = ProactiveScheduler(chat_agent=None, send_messages=fake_send, config_path=cfg_path)
    return sched, sent


# ---------------------------------------------------------------------------
# 1. Life-events filtering (thread_started, life_daily shareable flag, 18h spacing)
# ---------------------------------------------------------------------------

def test_shareable_life_events_filters_thread_started_non_shareable_daily_and_enforces_spacing(
    violetdb, tmp_path, monkeypatch
):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    sched, _ = _make_scheduler(violetdb, tmp_path)
    now = datetime(2026, 11, 28, 16, 0, tzinfo=TZ)

    # Seed: (1) raw thread_started, (2) non-shareable chore daily, (3) explicit shareable=False daily,
    # (4) explicit shareable=True today daily, (5) explicit shareable=True yesterday daily.
    violetdb.execute(
        "INSERT INTO life_events (uid, event_type, source, content, occurred_at, status, share_count, source_detail, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, 'happened', 0, ?, ?, ?)",
        ("le:started", "thread_started", "life_engine:template", "开始记录零碎的想法",
         "2026-11-28T10:00:00+08:00", None, "2026-11-28T10:00:00+08:00", "2026-11-28T10:00:00+08:00"),
    )
    violetdb.execute(
        "INSERT INTO life_events (uid, event_type, source, content, occurred_at, status, share_count, source_detail, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, 'happened', 0, ?, ?, ?)",
        ("daily:chore", "daily", "life_daily", "把桌上的小台灯擦了一遍",
         "2026-11-28T11:00:00+08:00", json.dumps({"slot": "morning"}), "2026-11-28T11:00:00+08:00", "2026-11-28T11:00:00+08:00"),
    )
    violetdb.execute(
        "INSERT INTO life_events (uid, event_type, source, content, occurred_at, status, share_count, source_detail, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, 'happened', 0, ?, ?, ?)",
        ("daily:false", "daily", "life_daily", "把洗完的衣服叠好收进柜子",
         "2026-11-28T12:00:00+08:00", json.dumps({"slot": "morning", "shareable": False}), "2026-11-28T12:00:00+08:00", "2026-11-28T12:00:00+08:00"),
    )
    violetdb.execute(
        "INSERT INTO life_events (uid, event_type, source, content, occurred_at, status, share_count, source_detail, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, 'happened', 0, ?, ?, ?)",
        ("daily:shareable_today", "daily", "life_daily", "翻到一本写满批注的旧诗集",
         "2026-11-28T14:00:00+08:00", json.dumps({"slot": "afternoon", "shareable": True}), "2026-11-28T14:00:00+08:00", "2026-11-28T14:00:00+08:00"),
    )
    violetdb.execute(
        "INSERT INTO life_events (uid, event_type, source, content, occurred_at, status, share_count, source_detail, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, 'happened', 0, ?, ?, ?)",
        ("daily:shareable_yesterday", "daily", "life_daily", "昨天看到的旧唱片店",
         "2026-11-27T14:00:00+08:00", json.dumps({"slot": "afternoon", "shareable": True}), "2026-11-27T14:00:00+08:00", "2026-11-27T14:00:00+08:00"),
    )

    items = sched._shareable_life_events(now)
    assert [it["content"] for it in items] == ["翻到一本写满批注的旧诗集"]

    # Minimum 18h spacing since last shared_with_user_at
    violetdb.execute(
        "INSERT INTO life_events (uid, event_type, source, content, occurred_at, status, share_count, shared_with_user_at, created_at, updated_at) "
        "VALUES (?, 'daily', 'life_daily', '早些时候提过的小事', ?, 'happened', 1, ?, ?, ?)",
        ("daily:prev_shared", "2026-11-28T09:00:00+08:00", "2026-11-28T10:00:00+08:00",
         "2026-11-28T09:00:00+08:00", "2026-11-28T10:00:00+08:00"),
    )
    # 6h since last share (< 18h) -> empty
    assert sched._shareable_life_events(now) == []
    # 19h since last share (>= 18h) -> allowed again (with a fresh event on that day)
    later = datetime(2026, 11, 29, 5, 30, tzinfo=TZ)
    violetdb.execute(
        "INSERT INTO life_events (uid, event_type, source, content, occurred_at, status, share_count, source_detail, created_at, updated_at) "
        "VALUES (?, 'daily', 'life_daily', '新一天值得聊的事', ?, 'happened', 0, ?, ?, ?)",
        ("daily:next_day", "2026-11-29T05:00:00+08:00", json.dumps({"shareable": True}),
         "2026-11-29T05:00:00+08:00", "2026-11-29T05:00:00+08:00"),
    )
    assert [it["content"] for it in sched._shareable_life_events(later)] == ["新一天值得聊的事"]


# ---------------------------------------------------------------------------
# 2. Story proactive hijack fix & spoiler-safe seeded story beat at warmth == 0
# ---------------------------------------------------------------------------

def test_story_beat_suppresses_life_events_and_hijacked_send_does_not_consume_step(
    violetdb, tmp_path, monkeypatch
):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    from ai import persona_templates as pt
    from ai.story_store import StoryStore

    pt.switch(violetdb, "junior", "keep")
    pt.set_stage(None, 1)
    sched, _ = _make_scheduler(violetdb, tmp_path)
    now = datetime(2026, 11, 28, 16, 0, tzinfo=TZ)

    # Seed a shareable daily event AND an engaged active story arc
    violetdb.execute(
        "INSERT INTO life_events (uid, event_type, source, content, occurred_at, status, share_count, source_detail, created_at, updated_at) "
        "VALUES ('daily:pen', 'daily', 'life_daily', '把几支用完的中性笔全都换上新笔芯了', ?, 'happened', 0, ?, ?, ?)",
        ("2026-11-28T13:00:00+08:00", json.dumps({"shareable": True}), "2026-11-28T13:00:00+08:00", "2026-11-28T13:00:00+08:00"),
    )
    store = StoryStore(violetdb)
    arc = store.create_arc(
        arc_key="seed:junior_club_blame",
        source="seed",
        title="社团活动背锅风波",
        tone="drama",
        stage_min=1,
        premise="部长把预算失误全推到她头上",
        he_direction="澄清误会",
        open_hook="社团预算对不上，部长当着所有人把责任推给了她",
        status="active",
        now="2026-11-28T10:00:00+08:00",
    )
    store.append_update(arc["id"], turns_engaged_delta=1)

    ctx = sched._build_event_context(now)
    assert ctx["summary_topic"] == "story_beat"
    assert ctx["conversation_state"]["offered_story_beat"]["id"] == arc["id"]
    # Life events MUST be suppressed when a story beat is offered
    assert ctx["conversation_state"]["allowed_life_events"] == []
    assert "中性笔" not in ctx["proactive_note"]
    assert "社团预算对不上" in ctx["proactive_note"]

    # If ChatAgent somehow ignores the story beat and sends an unrelated chore, do NOT mark proactive_shared_step!
    sched._after_proactive_sent(ctx, [{"content": "把几支用完的中性笔全都换上新笔芯了"}], event_id=101)
    assert store.active_arc()["proactive_shared_step"] is None
    assert sched._shareable_story_beat(now) is not None

    # Once the sent message actually touches the story beat, mark proactive_shared_step
    sched._after_proactive_sent(ctx, [{"content": "学长，社团预算那件事我真的快撑不住了"}], event_id=102)
    assert store.active_arc()["proactive_shared_step"] is not None
    assert sched._shareable_story_beat(now) is None


def test_seeded_story_beat_unblocked_at_warmth_0_when_ripe_and_stage_allowed(
    violetdb, tmp_path, monkeypatch
):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_STORY_PACE", "slow")
    from ai import persona_templates as pt
    from ai.story_store import StoryStore

    pt.switch(violetdb, "quiet", "keep")
    sched, _ = _make_scheduler(violetdb, tmp_path)
    store = StoryStore(violetdb)
    now = datetime(2026, 11, 28, 16, 0, tzinfo=TZ)

    # (a) stage_min=0, age=3h (< 6h) -> still blocked at warmth=0
    arc1 = store.create_arc(
        arc_key="seed:quiet_library_note",
        source="seed",
        title="旧书里夹着的勘误便签",
        tone="light",
        stage_min=0,
        premise="借回冷门参考书夹着勘误便签",
        he_direction="聊开课业与偏门书影",
        open_hook="在图书馆最里排借到一本冷门专业参考书，里头夹着一页勘误便签",
        status="seeded",
        now=(now - timedelta(hours=3)).isoformat(),
    )
    assert sched._shareable_story_beat(now, warmth_level=0) is None

    # (b) age=7h (>= 6h), revealed_beats=[], stage_min=0 -> ALLOWED at warmth=0 with anti-riddler direct fact cue!
    violetdb.execute("UPDATE story_arcs SET created_at = ? WHERE id = ?", ((now - timedelta(hours=7)).isoformat(), arc1["id"]))
    beat = sched._shareable_story_beat(now, warmth_level=0)
    assert beat is not None and beat["status"] == "seeded" and beat["id"] == arc1["id"]

    ctx = sched._build_event_context(now)
    assert "不要讲前因后果" not in ctx["proactive_note"]
    assert "清晰具体、可接话的表层事实" in ctx["proactive_note"]
    sched._after_proactive_sent(ctx, [{"content": "在图书馆借到本冷门参考书，里头夹了页挺有意思的勘误便签"}], event_id=201)
    assert store.active_arc()["proactive_shared_step"] is not None

    # (c) revealed_beats non-empty -> blocked at warmth=0
    violetdb.execute(
        "UPDATE story_arcs SET proactive_shared_step = NULL, revealed_beats = ? WHERE id = ?",
        (json.dumps(["已经露过一条伏笔"]), arc1["id"]),
    )
    assert sched._shareable_story_beat(now, warmth_level=0) is None

    # (d) stage_min >= 1 -> STRICTLY blocked at warmth=0 (no premature drama sneaking into Stage 0)
    violetdb.execute("UPDATE story_arcs SET status = 'resolved' WHERE id = ?", (arc1["id"],))
    store.create_arc(
        arc_key="seed:quiet_old_manor_call",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="家里来电施压",
        he_direction="按自己主见回绝",
        open_hook="收到本家助理发来的消息",
        status="seeded",
        now=(now - timedelta(hours=10)).isoformat(),
    )
    assert sched._shareable_story_beat(now, warmth_level=0) is None
    monkeypatch.setenv("VIOLET_STORY_PACE", "normal")
    assert sched._shareable_story_beat(now, warmth_level=0) is None


# ---------------------------------------------------------------------------
# 3. Relationship-aware proactive_note, anti-parroting, and warmth == 0 daily cap
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("template_key,expected_rel", [
    ("stepsister", "继妹"),
    ("childhood", "青梅竹马"),
    ("quiet", "同班同学"),
    ("junior", "后辈"),
])
def test_compose_proactive_note_preserves_builtin_relationship_and_forbids_parroting(
    violetdb, tmp_path, monkeypatch, template_key, expected_rel
):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    from ai import persona_templates as pt
    from ai.relationship import RelationshipView

    pt.switch(violetdb, template_key, "keep")
    sched, _ = _make_scheduler(violetdb, tmp_path)

    for lvl in (0, 1):
        pt.set_stage(None, lvl)
        note, _ = sched._compose_proactive_note(
            view=RelationshipView(stage="new", chat_days=1),
            level=lvl,
            since_user=180.0,
            sent_today=0,
            daily_limit=1,
            unanswered=[],
            life_events=[{"id": 1, "content": "下午路过旧书店门口", "type": "violet_daily_event"}],
            upcoming=[],
            open_plans=[],
            web_findings=[],
            schedule_moments=[],
            recent=[],
            habit_note=None,
            class_ok=True,
        )
        assert "你们还在互相熟悉" not in note
        assert "你们正在慢慢熟起来" not in note
        assert expected_rel in note
        assert "严禁照抄原句" in note
        assert "选一件自然随口提一句" not in note
        assert "只有深夜" not in note


def test_warmth_zero_caps_daily_limit_for_mundane_vs_priority_topics(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "off")
    from ai import persona_templates as pt

    pt.switch(violetdb, "quiet", "keep")
    sched, _ = _make_scheduler(violetdb, tmp_path, daily_message_limit=3)
    now = datetime(2026, 11, 28, 16, 0, tzinfo=TZ)
    monkeypatch.setattr(violetdb, "now", lambda: now.isoformat())
    violetdb.add_user_message("text", "你好", created_at=(now - timedelta(hours=4)).isoformat())
    sched._set_next_proactive_at(now - timedelta(minutes=5))

    # Before any proactive today -> due, daily_limit capped at 1 for mundane Day 0
    assert sched._effective_daily_limit(now, level=0) == 1
    assert sched._is_due(now) == (True, "due")

    # After 1 mundane proactive today (sent 4h ago so min_between is satisfied) -> blocked by Day 0 cap!
    violetdb.execute(
        "INSERT INTO proactive_events (event_type, status, action_type, created_at, updated_at) "
        "VALUES ('scheduled_proactive_check', 'sent', 'chat', ?, ?)",
        ((now - timedelta(hours=4)).isoformat(), (now - timedelta(hours=4)).isoformat()),
    )
    assert sched._is_due(now) == (False, "daily proactive limit reached")

    # With an upcoming_event, Day 0 cap allows up to 2
    violetdb.save_event_memory(
        "用户2026-11-28晚上参加演出",
        kind="event",
        progress="planned",
        event_time="2026-11-28T20:00:00+08:00",
    )
    assert sched._effective_daily_limit(now, level=0) == 2
    assert sched._is_due(now) == (True, "due")


# ---------------------------------------------------------------------------
# 4. Phone sleep gate, _final_check() without schedule, and morning wakeup window
# ---------------------------------------------------------------------------

def test_phone_likely_sleeping_and_cached_sleep_check(monkeypatch):
    from ai import phone_state

    # (a) 10:58 AM sleep-in (7h35m off, charging, 0 steps) -> sleeping!
    sleeping_data = {
        "get_screen_state": {"screenOn": False, "stateDurationSeconds": 27300},
        "battery": {"percent": 96, "charging": True},
        "step_count": {"stepsToday": 0},
        "get_app_usage_stats": {"totalForegroundMs": 0, "apps": []},
    }
    ok, reason = phone_state.likely_sleeping(sleeping_data, datetime(2026, 11, 28, 10, 58, tzinfo=TZ))
    assert ok is True and "sleeping" in reason

    # (b) 23:10 night 2h10m off -> sleeping!
    night_data = {"get_screen_state": {"screenOn": False, "stateDurationSeconds": 7800}}
    assert phone_state.likely_sleeping(night_data, datetime(2026, 11, 28, 23, 10, tzinfo=TZ))[0] is True
    assert phone_state.likely_sleeping(night_data, datetime(2026, 11, 28, 11, 0, tzinfo=TZ))[0] is False

    # (c) sleep_in_hint at 15:10 with 3h10m off -> sleeping only when hint=True
    hint_data = {"get_screen_state": {"screenOn": False, "stateDurationSeconds": 11400}}
    assert phone_state.likely_sleeping(hint_data, datetime(2026, 11, 28, 15, 10, tzinfo=TZ), sleep_in_hint=False)[0] is False
    assert phone_state.likely_sleeping(hint_data, datetime(2026, 11, 28, 15, 10, tzinfo=TZ), sleep_in_hint=True)[0] is True

    # Fail-open when screen on, missing tool, or empty data
    assert phone_state.likely_sleeping({"get_screen_state": {"screenOn": True, "stateDurationSeconds": 30000}}, datetime(2026, 11, 28, 10, 58, tzinfo=TZ))[0] is False
    assert phone_state.likely_sleeping({}, datetime(2026, 11, 28, 10, 58, tzinfo=TZ))[0] is False
    assert phone_state.likely_sleeping({"battery": {"percent": 90, "charging": True}}, datetime(2026, 11, 28, 10, 58, tzinfo=TZ))[0] is False

    # GUIDE no longer restricts sleep check to "只有深夜"
    assert "只有深夜" not in phone_state.GUIDE
    assert "白天/上午补觉" in phone_state.GUIDE

    # sleep_check reuses 120s cache with line("proactive")
    reads = []
    monkeypatch.setenv("VIOLET_PHONE_CONTEXT", "1")
    monkeypatch.setattr(phone_state, "_read", lambda calls=None: (reads.append(1), sleeping_data)[1])
    phone_state.clear_cache()
    try:
        assert phone_state.sleep_check(datetime(2026, 11, 28, 10, 58, tzinfo=TZ))[0] is True
        assert phone_state.line("proactive").startswith("【主人手机此刻")
        assert len(reads) == 1
    finally:
        phone_state.clear_cache()


def test_scheduler_sleep_gate_postpones_without_llm_and_final_check_runs_without_schedule(
    violetdb, tmp_path, monkeypatch
):
    from ai import phone_state
    import ai.proactive_scheduler as ps

    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_SCHEDULE_ENABLED", "0")
    monkeypatch.setenv("VIOLET_PHONE_CONTEXT", "1")
    sched, sent = _make_scheduler(violetdb, tmp_path)
    morning = datetime(2026, 11, 28, 10, 58, tzinfo=TZ)
    violetdb.add_user_message("text", "晚安", created_at=(morning - timedelta(hours=11)).isoformat())
    sched._set_next_proactive_at(morning - timedelta(minutes=2))

    monkeypatch.setattr(
        phone_state,
        "sleep_check",
        lambda now=None, *, sleep_in_hint=False: (True, "user likely sleeping (screen off 7 小时 35 分钟 at 10:58)"),
    )
    due, reason = sched._is_due(morning)
    assert due is False and "sleeping" in reason
    postponed = sched._get_next_proactive_at()
    assert postponed is not None
    delta_m = (postponed - morning).total_seconds() / 60
    assert 30 <= delta_m <= 60

    # _final_check() MUST execute for kind="scheduled" even when VIOLET_SCHEDULE_ENABLED=0
    assert sched._schedule() is None
    monkeypatch.setattr(ps, "now_china", lambda: morning)
    ev_id = violetdb.add_proactive_event("scheduled_proactive_check", status="planned", action_type="chat")
    sched._handle_pipeline_result(
        {"event_id": ev_id, "should_send": True, "chat": {"content": "早呀"}},
        event_context={},
        kind="scheduled",
    )
    assert sent == []
    row = violetdb.get_proactive_event(ev_id)
    assert row["status"] == "skipped" and "final check" in (row["reason"] or "") and "sleeping" in (row["reason"] or "")


def test_phone_events_extends_wakeup_window_through_14_with_neutral_wording():
    from ai import phone_events

    ev = {"type": "unlock", "detail": {"screenOffMinutes": 480}}
    early = phone_events.moment_of(ev, datetime(2026, 11, 28, 7, 15, tzinfo=TZ))
    noon = phone_events.moment_of(ev, datetime(2026, 11, 28, 12, 44, tzinfo=TZ))
    late_noon = phone_events.moment_of(ev, datetime(2026, 11, 28, 14, 30, tzinfo=TZ))
    afternoon = phone_events.moment_of(ev, datetime(2026, 11, 28, 15, 0, tzinfo=TZ))

    assert early is not None and "道个早安" in early
    assert noon is not None and "刚醒" in noon and "道个早安" not in noon
    assert late_noon is not None and "刚醒" in late_noon and "道个早安" not in late_noon
    assert afternoon is None


# ---------------------------------------------------------------------------
# 5. Date-only effective_event_deadline, normalize_relative_dates, story exclusion & pushback
# ---------------------------------------------------------------------------

def test_effective_event_deadline_and_stale_sleep_in_upcoming_exclusion(violetdb, tmp_path, monkeypatch):
    from ai.memory_model import effective_event_deadline

    assert effective_event_deadline("2026-11-28", "用户打算2026-11-28（周六）睡懒觉") == datetime(2026, 11, 28, 13, 0, 0, tzinfo=TZ)
    assert effective_event_deadline("2026-11-28", "用户2026-11-28上午去医院") == datetime(2026, 11, 28, 12, 30, 0, tzinfo=TZ)
    assert effective_event_deadline("2026-11-28", "用户2026-11-28中午吃火锅") == datetime(2026, 11, 28, 14, 30, 0, tzinfo=TZ)
    assert effective_event_deadline("2026-11-28", "用户2026-11-28下午去图书馆") == datetime(2026, 11, 28, 18, 30, 0, tzinfo=TZ)
    assert effective_event_deadline("2026-11-28", "用户2026-11-28晚上聚餐") == datetime(2026, 11, 28, 23, 59, 59, tzinfo=TZ)
    assert effective_event_deadline("2026-11-28", "用户2026-11-28考四级") == datetime(2026, 11, 28, 23, 59, 59, tzinfo=TZ)
    assert effective_event_deadline("2026-11-28T15:30:00+08:00", "睡懒觉") == datetime(2026, 11, 28, 15, 30, 0, tzinfo=TZ)

    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    sched, _ = _make_scheduler(violetdb, tmp_path)
    monkeypatch.setattr(violetdb, "now", lambda: "2026-11-27T23:00:00+08:00")
    violetdb.save_event_memory(
        "用户打算2026-11-28（周六）睡懒觉",
        kind="event",
        progress="planned",
        event_time="2026-11-28",
    )

    # At 18:00 on 2026-11-28, date-only 睡懒觉 deadline (13:00) has passed -> excluded!
    assert sched._mentionable_upcoming_events(set(), datetime(2026, 11, 28, 18, 0, tzinfo=TZ)) == []

    # At 10:30 before user wakes up -> still before 13:00
    assert len(sched._mentionable_upcoming_events(set(), datetime(2026, 11, 28, 10, 30, tzinfo=TZ))) == 1

    # Once user sends a message after 08:00 today (awake!), today's 睡懒觉 plan is immediately excluded!
    violetdb.add_user_message("text", "刚醒", created_at="2026-11-28T10:15:00+08:00")
    assert sched._mentionable_upcoming_events(set(), datetime(2026, 11, 28, 10, 30, tzinfo=TZ)) == []


def test_same_day_stay_in_plan_excluded_once_underway_or_superseded_by_outing(violetdb, tmp_path, monkeypatch):
    """Regression for #247 (quiet track_a 17:10): date-only 窝在宿舍 plan must not stay upcoming or bump Day 0 cap."""
    from ai import persona_templates as pt
    from ai.memory_model import effective_event_deadline

    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "off")
    pt.switch(violetdb, "quiet", "keep")
    sched, _ = _make_scheduler(violetdb, tmp_path, daily_message_limit=3)

    assert effective_event_deadline("2026-11-21", "用户计划 2026-11-21 周六窝在宿舍里") == datetime(
        2026, 11, 21, 13, 0, 0, tzinfo=TZ
    )

    # Saved Friday 18:17 for Saturday 2026-11-21
    monkeypatch.setattr(violetdb, "now", lambda: "2026-11-20T18:17:00+08:00")
    violetdb.save_event_memory(
        "用户计划 2026-11-21 周六窝在宿舍里",
        kind="event",
        progress="planned",
        event_time="2026-11-21",
    )

    # Saturday 17:10 (past 13:00 + newer outing memories): excluded from upcoming AND does not bump Day 0 limit!
    monkeypatch.setattr(violetdb, "now", lambda: "2026-11-21T14:40:00+08:00")
    r_eat = violetdb.save_event_memory(
        "2026-11-21 周六，用户和隔壁班女生一起去吃饭",
        kind="event", progress="done", event_time="2026-11-21", new_event=True,
    )
    assert r_eat["action"] == "created"
    monkeypatch.setattr(violetdb, "now", lambda: "2026-11-21T14:44:00+08:00")
    r_out = violetdb.save_event_memory(
        "2026-11-21 周六下午，用户的朋友叫用户出去玩",
        kind="event", progress="ongoing", event_time="2026-11-21", new_event=True,
    )
    assert r_out["action"] == "created"

    sat_1710 = datetime(2026, 11, 21, 17, 10, tzinfo=TZ)
    assert sched._mentionable_upcoming_events(set(), sat_1710) == []
    assert sched._effective_daily_limit(sat_1710, level=0) == 1

    # Even at Saturday 10:30 before 13:00 (with no user chat yet), a newer same-day outing memory supersedes 窝在宿舍!
    violetdb.execute("UPDATE event_memories SET created_at = '2026-11-21T09:30:00+08:00' WHERE content LIKE '%去吃饭%'")
    assert sched._mentionable_upcoming_events(set(), datetime(2026, 11, 21, 10, 30, tzinfo=TZ)) == []


def test_normalize_relative_dates_and_memory_agent_integration(violetdb, tmp_path, monkeypatch):
    from ai.agents.memory_agent import MEMORY_RULES, MemoryAgent
    from ai.memory_model import normalize_relative_dates

    ref = datetime(2026, 11, 27, 22, 0, tzinfo=TZ)
    out1 = normalize_relative_dates("用户打算明天（2026-11-28 周六）睡懒觉", "2026-11-28", ref)
    assert out1 == "用户打算2026-11-28（周六）睡懒觉" and "明天" not in out1
    assert normalize_relative_dates("今天(11-28)去医院", "2026-11-28", datetime(2026, 11, 28, 9, 0, tzinfo=TZ)) == "2026-11-28去医院"
    assert normalize_relative_dates("用户明早要考四级", "2026-11-28", ref) == "用户2026-11-28早上要考四级"
    assert normalize_relative_dates("用户今晚吃火锅", "2026-11-27", ref) == "用户2026-11-27晚上吃火锅"
    # Late-night 01:03 "明天早八" refers to the same calendar day (2026-11-28)
    assert normalize_relative_dates(
        "用户明早八点有早课", "2026-11-28T08:00:00+08:00", datetime(2026, 11, 28, 1, 3, tzinfo=TZ)
    ) == "用户2026-11-28早上八点有早课"
    assert "禁止出现" in MEMORY_RULES and "今天/明天/后天" in MEMORY_RULES

    # Integration across save_memory / update_memory / correct_memory
    monkeypatch.setattr(violetdb, "now", lambda: "2026-11-27T22:00:00+08:00")
    agent = MemoryAgent()
    with memory_turn("我明天打算睡懒觉", "t-rel-1", 1):
        saved = json.loads(agent._tool_save_memory({
            "summary": "用户打算明天（2026-11-28 周六）睡懒觉",
            "category": "event",
            "kind": "event",
            "progress": "planned",
            "event_date": "2026-11-28",
        }))
    assert saved["ok"] is True
    mem_id = saved["memory_id"]
    assert violetdb.get_event_memory(mem_id)["content"] == "用户打算2026-11-28（周六）睡懒觉"

    with memory_turn("顺便明早也不吃早饭了", "t-rel-2", 2):
        updated = json.loads(agent._tool_update_memory({
            "memory_id": mem_id,
            "summary": "用户打算明早睡懒觉不吃早饭",
        }))
    assert updated["ok"] is True
    assert violetdb.get_event_memory(mem_id)["content"] == "用户打算2026-11-28早上睡懒觉不吃早饭"

    with memory_turn("其实明天还是会起来吃午饭", "t-rel-3", 3):
        corrected = json.loads(agent._tool_correct_memory({
            "memory_id": mem_id,
            "corrected_summary": "用户明天（2026-11-28 周六）睡懒觉但会起来吃午饭",
        }))
    assert corrected["ok"] is True
    assert violetdb.get_event_memory(mem_id)["content"] == "用户2026-11-28（周六）睡懒觉但会起来吃午饭"


def test_memory_agent_story_exclusion_distinguishes_real_user_family(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    from ai import persona_templates as pt
    from ai.agents.memory_agent import MemoryAgent, PROFILE_RULES
    from ai.story_store import StoryStore

    pt.switch(violetdb, "stepsister", "keep")
    StoryStore(violetdb).create_arc(
        arc_key="seed:stepsister_relative_visit",
        source="seed",
        title="亲戚突访风波",
        tone="drama",
        stage_min=1,
        premise="三姑突然来敲门施压",
        he_direction="一起化解",
        open_hook="三姑在门口敲门",
        status="active",
        outline={"premise_cast": ["三姑", "老家亲戚"]},
    )
    excl = MemoryAgent._format_active_story_exclusion()
    assert "【排除虚构故事线】" in excl
    assert "真实家人/亲戚" in excl and "照常记录" in excl
    assert "真实家人/亲戚" in PROFILE_RULES and "照常保存" in PROFILE_RULES


@pytest.mark.parametrize("pushback", [
    "你的生活可真丰富多彩啊",
    "你每天真悠闲呀",
    "怎么天天汇报日常啊",
    "少发点日常吧",
])
def test_sarcastic_pushback_marks_life_disengaged_and_cools_life_topic(violetdb, tmp_path, monkeypatch, pushback):
    from ai.conversation_state import LIFE_TOPIC, TopicTracker

    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    sched, _ = _make_scheduler(violetdb, tmp_path)
    tracker = TopicTracker(violetdb)
    now = datetime(2026, 11, 28, 16, 0, tzinfo=TZ)

    # Seed a shareable life event and record a pending proactive life broadcast
    violetdb.execute(
        "INSERT INTO life_events (uid, event_type, source, content, occurred_at, status, share_count, source_detail, created_at, updated_at) "
        "VALUES ('daily:pb', 'daily', 'life_daily', '下午逛了旧书店', ?, 'happened', 0, ?, ?, ?)",
        ("2026-11-28T14:00:00+08:00", json.dumps({"shareable": True}), "2026-11-28T14:00:00+08:00", "2026-11-28T14:00:00+08:00"),
    )
    violetdb.add_topic_mention(LIFE_TOPIC, "violet_life")
    tracker.record_eve_topic("daily_share")

    res = tracker.evaluate(pushback)
    assert res["category"] == "disengaged"
    state = tracker.topic_state(LIFE_TOPIC)
    assert state["cooling"] is True and state["unengaged"] >= 2
    assert sched._shareable_life_events(now) == []
