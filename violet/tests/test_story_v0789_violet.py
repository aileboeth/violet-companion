"""Regression tests for Violet v0.7.89 Story Arc Engine fixes.

Covers:
1. Concurrency race condition: per-scope RLock + DB transaction double-check in StoryStore.create_arc()
   + non-blocking lock guard in LifeScheduler._tick_story().
2. Legacy zombie dedup: self-healing active_arc() / dedup_active_arcs() cleaning concurrent duplicate
   seeded rows and orphan same-key zombies without triggering cooldown or resurrecting after resolve.
3. Proactive story recording: story_recorder.record_proactive_turn() resolving climax announcements,
   recording active updates without inflating turns_engaged, idempotency, zero-LLM skips, and LLM-timeout fallback.
4. Climax fallback resolution: StoryDirector.maybe_advance_after_chat() and tick() gracefully resolving
   deeply-engaged climax arcs while strictly refusing to resolve unengaged or stance-less climaxes.
5. StoryRecorder latency & anti-repetition: reasoning_effort='low', fallback_model, anti-repeat prompts,
   near-duplicate beat dedup, and record_turn LLM-timeout climax fallback.
6. Day-1 startup pacing: slow/normal paces block premature Day-1 first-arc seeding (turns + elapsed hours),
   while fast pace and force=True remain fully compatible.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest


def _fake_llm_factory(responses: list[str] | None = None, handler=None):
    queue = list(responses or [])
    calls: list[dict] = []
    calls_lock = threading.Lock()

    class _Completions:
        def create(self, **kwargs):
            with calls_lock:
                calls.append(dict(kwargs))
            if handler is not None:
                res = handler(kwargs)
                if not isinstance(res, str):
                    return res
                text = res
            else:
                with calls_lock:
                    text = queue.pop(0) if queue else '{"touched": false}'
            msg = SimpleNamespace(content=text, tool_calls=None)
            choice = SimpleNamespace(message=msg, finish_reason="stop")
            usage = SimpleNamespace(prompt_tokens=100, completion_tokens=30, total_tokens=130)
            return SimpleNamespace(choices=[choice], usage=usage)

    client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    return (lambda _cfg: client), calls


# ---------------------------------------------------------------------------
# 1. Concurrency race protection + DB transaction dedup
# ---------------------------------------------------------------------------

def test_concurrent_start_new_arc_tick_and_life_scheduler_never_duplicate(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_STORY_PACE", "fast")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "mock-mem")
    monkeypatch.setenv("CHAT_LLM_MODEL", "mock-chat")
    from ai import memory_scope, persona_templates as pt
    from ai.agents.base_agent import BaseAgent
    from ai.life_scheduler import LifeScheduler
    from ai.story_director import StoryDirector
    from ai.story_store import StoryStore

    pt.switch(violetdb, "quiet", "keep")
    t0 = datetime(2026, 11, 30, 14, 0, 0)
    violetdb.add_user_message("text", "你好呀", created_at=t0.isoformat())

    llm_entered = threading.Event()
    release_llm = threading.Event()

    def _slow_director(_kw):
        llm_entered.set()
        release_llm.wait(timeout=3.0)
        return json.dumps({
            "title": "老宅打来的陌生号码",
            "premise": "本家派周助理联系她要求回老宅联姻。",
            "open_hook": "手机里多了一条没备注的陌生号码短信。",
            "he_direction": "在对方陪伴下正面回绝家族安排。",
            "next_turn_brief": "先聊日常，不主动挑明。",
            "premise_cast": ["周助理"],
            "acts": [
                {"act": 1, "stage": "seeded", "title": "陌生短信", "summary": "收到短信", "reveal_boundary": "不剧透", "trigger": "追问"},
                {"act": 2, "stage": "active", "title": "风波展开", "summary": "松口承认", "reveal_boundary": "留空间", "trigger": "陪伴"},
                {"act": 3, "stage": "climax", "title": "关键抉择", "summary": "正面回应", "reveal_boundary": "自然对峙", "trigger": "拒绝"},
                {"act": 4, "stage": "resolved", "title": "温暖收束", "summary": "风波平息", "reveal_boundary": "翻篇", "trigger": "结束"},
            ],
        }, ensure_ascii=False)

    factory, calls = _fake_llm_factory(handler=_slow_director)
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory))

    ts_chat = (t0 + timedelta(minutes=33, seconds=20)).isoformat()
    ts_tick = t0 + timedelta(minutes=33, seconds=47)
    results: dict[str, object] = {}

    def _run_chat_start():
        results["chat"] = StoryDirector(violetdb).maybe_advance_after_chat(now_iso=ts_chat)

    def _run_director_tick():
        assert llm_entered.wait(timeout=2.0)
        results["tick"] = StoryDirector(violetdb).tick(now=ts_tick)

    def _run_life_tick():
        assert llm_entered.wait(timeout=2.0)
        sched = LifeScheduler(violetdb, clock=lambda: ts_tick)
        results["life"] = sched._tick_story(memory_scope.MAIN)

    th1 = threading.Thread(target=_run_chat_start)
    th2 = threading.Thread(target=_run_director_tick)
    th3 = threading.Thread(target=_run_life_tick)
    th1.start()
    th2.start()
    th3.start()

    assert llm_entered.wait(timeout=2.0)
    # Give th2 (blocking on story_lock) & th3 (non-blocking lock skip) a moment to contend
    time.sleep(0.15)
    assert th3.is_alive() is False, "LifeScheduler._tick_story should skip non-blocking when story lock is busy"
    assert results["life"] is None
    release_llm.set()
    th1.join(timeout=3.0)
    th2.join(timeout=3.0)
    th3.join(timeout=3.0)

    assert len(calls) == 1, f"expected exactly 1 LLM call, got {len(calls)}"
    assert results["chat"]["outcome"] == "started"
    assert results["tick"]["outcome"] == "waiting_user_engagement"

    rows = violetdb.fetch_all("SELECT id, arc_key, status FROM story_arcs")
    assert len(rows) == 1
    assert rows[0]["arc_key"] == "seed:quiet_old_manor_call"

    # Direct StoryStore.create_arc() transactional double-check refuses duplicate active insert
    store = StoryStore(violetdb)
    dup = store.create_arc(
        arc_key="seed:quiet_old_manor_call",
        source="seed",
        title="重复插入测试",
        tone="drama",
        stage_min=1,
        premise="重复",
        he_direction="重复",
        open_hook="重复",
        status="seeded",
        now=ts_chat,
    )
    assert dup["id"] == rows[0]["id"]
    assert len(violetdb.fetch_all("SELECT id FROM story_arcs")) == 1

    # Also verify transactional dedup works inside a separate persona scope DB
    with memory_scope.use("quiet"):
        scoped_store = StoryStore(violetdb)
        first = scoped_store.create_arc(
            arc_key="seed:scoped_arc",
            source="seed",
            title="作用域故事",
            tone="drama",
            stage_min=1,
            premise="测试",
            he_direction="收束",
            open_hook="钩子",
            status="seeded",
            now=ts_chat,
        )
        second = scoped_store.create_arc(
            arc_key="seed:scoped_arc_dup",
            source="seed",
            title="重复作用域故事",
            tone="drama",
            stage_min=1,
            premise="测试2",
            he_direction="收束2",
            open_hook="钩子2",
            status="seeded",
            now=ts_chat,
        )
        assert second["id"] == first["id"]
        assert len(violetdb.fetch_all("SELECT id FROM story_arcs")) == 1


# ---------------------------------------------------------------------------
# 2. Legacy zombie dedup & no resurrection after resolve
# ---------------------------------------------------------------------------

def test_legacy_zombie_seeded_dedup_and_no_resurrection(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    from ai import persona_templates as pt
    from ai.story_store import StoryStore, _DEDUP_ABANDON_REASON

    pt.switch(violetdb, "quiet", "keep")
    store = StoryStore(violetdb)

    # Inject exact production corruption: #1 zombie seeded + #2 progressed climax
    violetdb.execute(
        """
        INSERT INTO story_arcs (
            arc_key, source, title, tone, stage_min, status, premise, he_direction,
            outline, current_act, next_turn_brief, canon_beats, revealed_beats,
            open_hook, user_role, turns_engaged, turns_ignored,
            created_at, last_advanced_at, updated_at
        ) VALUES
        ('seed:quiet_old_manor_call', 'seed', '老宅打来的陌生号码', 'drama', 1, 'seeded',
         '家族施压', '一起拒绝', '{}', 1, '', '[]', '[]', '陌生来电', '', 0, 0,
         '2026-11-30T14:33:20+08:00', '2026-11-30T14:33:20+08:00', '2026-11-30T14:33:20+08:00'),
        ('seed:quiet_old_manor_call', 'seed', '老宅打来的陌生号码', 'drama', 1, 'climax',
         '家族施压', '一起拒绝', '{}', 4, '', '["表态拒绝"]', '["已表态拒绝"]', '关键抉择',
         '对方支持她留下', 3, 0,
         '2026-11-30T14:33:47+08:00', '2026-12-02T19:31:00+08:00', '2026-12-03T12:55:00+08:00')
        """
    )

    # 1. active_arc() returns #2 climax and self-heals zombie #1 cleanly
    active = store.active_arc()
    assert active is not None and active["status"] == "climax" and active["turns_engaged"] == 3
    all_rows = violetdb.fetch_all("SELECT id, status, open_hook, cooldown_until FROM story_arcs ORDER BY id ASC")
    assert all_rows[0]["status"] == "abandoned"
    assert all_rows[0]["open_hook"] == _DEDUP_ABANDON_REASON
    assert all_rows[0]["cooldown_until"] is None
    assert all_rows[1]["status"] == "climax"
    # Idempotent re-run cleans 0 additional rows
    assert store.dedup_active_arcs() == 0

    # 2. Resolving #2 leaves active_arc() == None (zombie #1 NEVER resurrects!) and latest_finished() == #2
    resolved = store.resolve_arc(active["id"], "一起回绝了家族联姻安排", now="2026-12-03T14:46:00+08:00")
    assert resolved["status"] == "resolved"
    assert store.active_arc() is None
    latest = store.latest_finished()
    assert latest is not None and latest["id"] == active["id"] and latest["status"] == "resolved"

    # 3. Pre-resolved legacy DB where orphan zombie #3 (seeded) precedes #4 (resolved) with same arc_key
    violetdb.execute(
        """
        INSERT INTO story_arcs (
            arc_key, source, title, tone, stage_min, status, premise, he_direction,
            outline, current_act, next_turn_brief, canon_beats, revealed_beats,
            open_hook, user_role, turns_engaged, turns_ignored,
            created_at, last_advanced_at, resolved_at, updated_at
        ) VALUES
        ('seed:orphan_test', 'seed', '旧线', 'drama', 1, 'seeded',
         'p', 'he', '{}', 1, '', '[]', '[]', 'h', '', 0, 0,
         '2026-12-04T10:00:00+08:00', '2026-12-04T10:00:00+08:00', NULL, '2026-12-04T10:00:00+08:00'),
        ('seed:orphan_test', 'seed', '旧线', 'drama', 1, 'resolved',
         'p', 'he', '{}', 4, '', '[]', '[]', '', '支持', 3, 0,
         '2026-12-04T10:00:25+08:00', '2026-12-04T12:00:00+08:00', '2026-12-04T12:00:00+08:00', '2026-12-04T12:00:00+08:00')
        """
    )
    assert store.active_arc() is None

    # 4. Legitimate fresh replay created strictly AFTER previous same-key arc resolved is NOT cleaned
    replayed = store.create_arc(
        arc_key="seed:orphan_test",
        source="seed",
        title="手动重开测试",
        tone="drama",
        stage_min=1,
        premise="p",
        he_direction="he",
        open_hook="新钩子",
        status="seeded",
        now="2026-12-05T10:00:00+08:00",
    )
    assert store.active_arc()["id"] == replayed["id"]


# ---------------------------------------------------------------------------
# 3. Proactive story recording (record_proactive_turn)
# ---------------------------------------------------------------------------

def test_record_proactive_turn_resolves_climax_updates_active_and_handles_timeout_fallback(
    violetdb, tmp_path, monkeypatch
):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "mock-mem")
    from ai import mood, persona_templates as pt, story_recorder
    from ai.agents.base_agent import BaseAgent
    from ai.story_store import StoryStore

    pt.switch(violetdb, "quiet", "keep")
    store = StoryStore(violetdb)

    # (a) Seeded arc -> skipped_seeded (zero LLM calls)
    arc_seed = store.create_arc(
        arc_key="seed:quiet_seeded_skip",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="家族要求她转学联姻",
        he_direction="一起拒绝家族安排",
        open_hook="手机里多了一条陌生短信",
        status="seeded",
    )
    factory_unused, calls_unused = _fake_llm_factory([])
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory_unused))
    assert story_recorder.record_proactive_turn(violetdb, "刚才看手机有点走神")["outcome"] == "skipped_seeded"
    assert len(calls_unused) == 0
    store.abandon_arc(arc_seed["id"], reason="cleanup")

    # (b) Active arc: unrelated daily message skips (0 LLM); related progress records without bumping turns_engaged; duplicate call is idempotent
    arc_act = store.create_arc(
        arc_key="seed:quiet_active_proactive",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="显赫本家派周助理逼她转学联姻",
        he_direction="一起正面拒绝家族安排",
        open_hook="周助理刚发来短信催她周末答复",
        status="active",
        current_act=2,
    )
    store.append_update(arc_act["id"], turns_engaged_delta=2, user_role="对方支持她留下")
    store.mark_proactive_shared(arc_act["id"], "active:2026-12-02T10:00")

    factory_act, calls_act = _fake_llm_factory([
        json.dumps({
            "touched": True,
            "new_revealed_beat": "她主动告知周助理再次发短信催促转学答复",
            "new_canon_detail": "周助理把截止时间提前到了今晚",
            "next_turn_brief": "承接她已告知的压力，自然讨论如何回复拒绝",
            "resolved_now": False,
            "resolved_summary": "",
        }, ensure_ascii=False),
    ])
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory_act))

    r_unrel = story_recorder.record_proactive_turn(violetdb, "下午在图书馆最里面看了两章旧书")
    assert r_unrel["outcome"] == "skipped_unrelated" and len(calls_act) == 0

    msg_prog = "周助理刚才又发短信催我今晚给转学答复，我有点烦。"
    r_prog = story_recorder.record_proactive_turn(violetdb, msg_prog)
    assert r_prog["outcome"] == "recorded" and len(calls_act) == 1
    refreshed = store.get(arc_act["id"])
    assert refreshed["turns_engaged"] == 2  # proactive NEVER inflates user turns_engaged
    assert refreshed["proactive_shared_step"] == "active:2026-12-02T10:00"  # untouched
    assert any("截止时间提前到了今晚" in b for b in refreshed["canon_beats"])

    # Exact duplicate call is idempotent (0 extra LLM calls)
    r_dup = story_recorder.record_proactive_turn(violetdb, msg_prog)
    assert r_dup["outcome"] == "duplicate_proactive" and len(calls_act) == 1

    # (c) Exact prod climax proactive announcement resolves immediately via LLM
    store.append_update(arc_act["id"], status="climax", current_act=4, advanced=True)
    factory_res, calls_res = _fake_llm_factory([
        json.dumps({
            "touched": True,
            "new_revealed_beat": "她主动发消息说已正式回绝家里的转学与联姻安排",
            "new_canon_detail": "",
            "next_turn_brief": "",
            "resolved_now": True,
            "resolved_summary": "在对方支持下她果断发消息回绝了家族的转学和联姻安排",
        }, ensure_ascii=False),
    ])
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory_res))
    prod_reply = "拒绝发出去了。转学和联姻，我都回绝了。"
    r_res = story_recorder.record_proactive_turn(violetdb, prod_reply, now="2026-12-03T14:46:00+08:00")
    assert r_res["outcome"] == "resolved" and r_res["used_llm"] is True
    assert store.active_arc() is None
    assert store.get(arc_act["id"])["status"] == "resolved"
    assert mood.current(violetdb)["value"] > 0.2
    # Calling again is idempotent
    assert story_recorder.record_proactive_turn(violetdb, prod_reply)["outcome"] == "no_active_arc"
    assert len(calls_res) == 1

    # (d) Climax with turns_engaged == 0 MUST NOT be resolved silently via proactive
    arc_zero = store.create_arc(
        arc_key="seed:quiet_zero_engaged",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="家族要求她转学联姻",
        he_direction="一起拒绝",
        open_hook="关键抉择",
        status="climax",
        current_act=4,
    )
    factory_zero, _ = _fake_llm_factory([
        json.dumps({
            "touched": True,
            "new_revealed_beat": "她发消息说已经拒绝了转学和联姻",
            "new_canon_detail": "",
            "next_turn_brief": "等对方回应",
            "resolved_now": True,
            "resolved_summary": "不应静默结束",
        }, ensure_ascii=False),
    ])
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory_zero))
    r_zero = story_recorder.record_proactive_turn(violetdb, "拒绝发出去了。转学和联姻，我都回绝了。")
    assert r_zero["outcome"] == "recorded"
    assert store.get(arc_zero["id"])["status"] == "climax"
    store.abandon_arc(arc_zero["id"], reason="cleanup")

    # (e) LLM timeout/error fallback on engaged climax resolves unambiguous announcement, NOT pending hesitation
    arc_fb = store.create_arc(
        arc_key="seed:quiet_proactive_timeout_fb",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="显赫本家要求她转学回老宅联姻",
        he_direction="在对方支持下果断拒绝家族安排",
        open_hook="周助理催她做最终表态",
        status="climax",
        current_act=4,
    )
    store.append_update(arc_fb["id"], turns_engaged_delta=3, user_role="对方支持她留下")

    def _boom(_kw):
        raise RuntimeError("upstream timeout 504")

    factory_err, _ = _fake_llm_factory(handler=_boom)
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory_err))

    # Pending / uncertain message must NOT falsely resolve on error
    r_pending = story_recorder.record_proactive_turn(violetdb, "我还没想好怎么拒绝转学和联姻，明天再决定吧")
    assert r_pending["outcome"] == "llm_error"
    assert store.get(arc_fb["id"])["status"] == "climax"

    # Unambiguous completion announcement rescues resolution even when LLM errors out
    r_rescue = story_recorder.record_proactive_turn(
        violetdb, "拒绝发出去了。转学和联姻，我都回绝了。", now="2026-12-03T14:46:00+08:00"
    )
    assert r_rescue["outcome"] == "resolved" and r_rescue["used_llm"] is False
    assert store.active_arc() is None


# ---------------------------------------------------------------------------
# 4. Sustained climax fallback resolution in StoryDirector (chat + tick)
# ---------------------------------------------------------------------------

def test_story_director_climax_fallback_resolution_chat_and_tick(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_STORY_PACE", "slow")
    monkeypatch.setenv("VIOLET_DECISION_MODEL", "")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "")
    monkeypatch.setenv("CHAT_LLM_MODEL", "")
    from ai import persona_templates as pt
    from ai.story_director import StoryDirector
    from ai.story_store import StoryStore

    pt.switch(violetdb, "quiet", "keep")
    store = StoryStore(violetdb)
    director = StoryDirector(violetdb)
    t0 = datetime(2026, 12, 2, 19, 0, 0)

    # (a) Unengaged / low-engagement / stance-less climax MUST NOT auto-resolve
    arc = store.create_arc(
        arc_key="seed:quiet_climax_guard",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="家族催她转学联姻",
        he_direction="在对方陪伴下正面回绝家族安排",
        open_hook="周助理等着她答复",
        status="climax",
        current_act=4,
        now=t0.isoformat(),
    )
    assert director.tick(now=t0 + timedelta(hours=72))["outcome"] == "waiting_user_engagement"

    # Engaged 2 turns (< slow climax floor 4): still waiting_user_at_climax & climax_in_progress
    store.append_update(arc["id"], turns_engaged_delta=2, user_role="对方支持她", now=(t0 + timedelta(hours=1)).isoformat())
    assert director.tick(now=t0 + timedelta(hours=72))["outcome"] == "waiting_user_at_climax"
    assert director.maybe_advance_after_chat(ready_hint=True, now_iso=(t0 + timedelta(hours=2)).isoformat())["outcome"] == "climax_in_progress"

    # High engagement (6 turns) WITHOUT user_role: tick() MUST NOT silently resolve in background
    store.abandon_arc(arc["id"], reason="reset")
    arc_no_stance = store.create_arc(
        arc_key="seed:quiet_climax_no_stance",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="家族催她转学联姻",
        he_direction="正面回绝",
        open_hook="关键节点",
        status="climax",
        current_act=4,
        now=t0.isoformat(),
    )
    store.append_update(arc_no_stance["id"], turns_engaged_delta=6, revealed_beat="提到老宅短信", now=(t0 + timedelta(hours=1)).isoformat())
    assert director.tick(now=t0 + timedelta(hours=72))["outcome"] == "waiting_user_at_climax"
    store.abandon_arc(arc_no_stance["id"], reason="reset")

    # (b) Sustained climax in chat (maybe_advance_after_chat):
    #     1st climax turn stays climax_in_progress; 3 climax user turns + stance resolves!
    arc_chat = store.create_arc(
        arc_key="seed:quiet_climax_chat",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="家族催她转学联姻",
        he_direction="在对方陪伴下正面回绝家族安排",
        open_hook="周助理等着最终答复",
        status="climax",
        current_act=4,
        now=t0.isoformat(),
    )
    store.append_update(arc_chat["id"], turns_engaged_delta=4, user_role="对方坚定支持她留下拒绝联姻", now=(t0 + timedelta(minutes=10)).isoformat())
    violetdb.add_user_message("text", "我站你这边，别答应转学", created_at=(t0 + timedelta(minutes=20)).isoformat())
    # First turn in climax without ready_hint -> still in progress (breathing room)
    assert director.maybe_advance_after_chat(ready_hint=False, now_iso=(t0 + timedelta(minutes=25)).isoformat())["outcome"] == "climax_in_progress"

    # 2 more user turns in climax (total 3 turns after last_advanced_at, engaged=5) -> resolves!
    violetdb.add_user_message("text", "放心，联姻直接回绝就行", created_at=(t0 + timedelta(minutes=40)).isoformat())
    violetdb.add_user_message("text", "留下来我一直陪着你", created_at=(t0 + timedelta(minutes=60)).isoformat())
    store.append_update(arc_chat["id"], turns_engaged_delta=1, now=(t0 + timedelta(minutes=61)).isoformat())
    r_chat_res = director.maybe_advance_after_chat(ready_hint=False, now_iso=(t0 + timedelta(minutes=62)).isoformat())
    assert r_chat_res["outcome"] == "resolved"
    assert store.get(arc_chat["id"])["status"] == "resolved"

    # (c) Background tick() fallback when proactive already broadcast climax and >=24h elapsed & >=6h idle
    arc_pro = store.create_arc(
        arc_key="seed:quiet_climax_proactive_tick",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="家族催她转学联姻",
        he_direction="在对方支持下拒绝家族安排",
        open_hook="拒绝发出去了",
        status="climax",
        current_act=4,
        now=t0.isoformat(),
    )
    store.append_update(arc_pro["id"], turns_engaged_delta=4, user_role="对方支持她留下", now=(t0 + timedelta(hours=2)).isoformat())
    store.mark_proactive_shared(arc_pro["id"], f"climax:{t0.isoformat()[:16]}", now=(t0 + timedelta(hours=22)).isoformat())
    # At +25h (only 3h since proactive update at +22h): idle < 6h -> still waiting_user_at_climax
    assert director.tick(now=t0 + timedelta(hours=25))["outcome"] == "waiting_user_at_climax"
    # At +29h (elapsed 29h >= 24h, idle 7h >= 6h) -> resolves cleanly!
    r_tick_res = director.tick(now=t0 + timedelta(hours=29))
    assert r_tick_res["outcome"] == "resolved"
    assert store.get(arc_pro["id"])["status"] == "resolved"


# ---------------------------------------------------------------------------
# 5. StoryRecorder speed config, anti-repeat prompts, and record_turn timeout rescue
# ---------------------------------------------------------------------------

def test_story_recorder_speed_config_anti_repeat_and_timeout_fallback(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "grok-4.6")
    monkeypatch.setenv("MEMORY_LLM_FALLBACK_MODEL", "gemini-flash-backup")
    monkeypatch.setenv("LLM_REQUEST_TIMEOUT_SECONDS", "60")
    from ai import persona_templates as pt, story_recorder, story_store
    from ai.agents.base_agent import BaseAgent
    from ai.persona import PersonaCore

    pt.switch(violetdb, "quiet", "keep")
    aux = story_recorder._recorder_aux(violetdb)
    assert aux is not None
    assert aux.config.reasoning_effort == "low"
    assert aux.config.max_output_tokens == 768
    assert aux.config.fallback_model == "gemini-flash-backup"
    assert aux.config.timeout_seconds == 60.0

    store = story_store.StoryStore(violetdb)
    arc = store.create_arc(
        arc_key="seed:quiet_anti_repeat",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="家族要求她转学联姻",
        he_direction="一起拒绝家族安排",
        open_hook="关键抉择",
        status="climax",
        current_act=4,
    )
    store.append_update(arc["id"], turns_engaged_delta=3, user_role="对方坚定支持她")

    # Anti-repeat & climax resolution instructions present in recorder prompt and active block footer
    msgs = story_recorder._recorder_messages(arc, PersonaCore.load(), "我支持你", "我已经决定了")
    sys_txt = msgs[0]["content"]
    assert "禁止原地复读与重演同一抉择" in sys_txt
    assert "果断将 resolved_now 设为 true" in sys_txt
    _, _, active_footer = story_store.format_active_arc_block(arc)
    assert "已做过的决定或表态不要反复原地重演" in active_footer

    # Near-duplicate beat normalization in append_update (punctuation-only difference is deduplicated)
    store.append_update(arc["id"], canon_beat="她决定留下来拒绝联姻。")
    updated = store.append_update(arc["id"], canon_beat="她决定留下来拒绝联姻！")
    assert len(updated["canon_beats"]) == 1

    # record_turn timeout fallback rescues unambiguous climax resolution
    monkeypatch.setenv("MEMORY_LLM_FALLBACK_MODEL", "")
    factory_err, _ = _fake_llm_factory(handler=lambda _kw: (_ for _ in ()).throw(RuntimeError("timeout after 60.0s")))
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory_err))
    rec = story_recorder.record_turn(
        violetdb,
        "那你最后怎么回复家里联姻和转学的事了？",
        "拒绝发出去了。转学和联姻，我都回绝了。",
        now="2026-12-03T15:00:00+08:00",
    )
    assert rec["outcome"] == "resolved" and rec["used_llm"] is False
    assert store.active_arc() is None


# ---------------------------------------------------------------------------
# 6. Day-1 startup pacing gate (slow / normal vs fast / force)
# ---------------------------------------------------------------------------

def test_first_arc_day1_pacing_gates_slow_normal_and_preserves_fast_force(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_DECISION_MODEL", "")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "")
    monkeypatch.setenv("CHAT_LLM_MODEL", "")
    from ai import persona_templates as pt
    from ai.story_director import StoryDirector
    from ai.story_store import StoryStore

    pt.switch(violetdb, "quiet", "keep")
    director = StoryDirector(violetdb)
    store = StoryStore(violetdb)
    t0 = datetime(2026, 11, 30, 13, 55, 0)

    # Simulate Day-1 first 38 minutes with 10 quick messages (prod bug scenario)
    for i in range(10):
        violetdb.add_user_message("text", f"刚认识第{i + 1}句闲聊", created_at=(t0 + timedelta(minutes=i * 3)).isoformat())

    at_38m = (t0 + timedelta(minutes=38)).isoformat()

    # Slow pace: 10 turns < 12 -> too_few_turns
    monkeypatch.setenv("VIOLET_STORY_PACE", "slow")
    assert director.start_new_arc(force=False, now_iso=at_38m)["outcome"] == "too_few_turns"

    # Normal pace: 10 turns >= 8, but only 38m (< 4h) since first message -> too_early
    monkeypatch.setenv("VIOLET_STORY_PACE", "normal")
    assert director.start_new_arc(force=False, now_iso=at_38m)["outcome"] == "too_early"
    # Once >= 4h elapsed under normal pace -> starts cleanly!
    res_norm = director.start_new_arc(force=False, now_iso=(t0 + timedelta(hours=4, minutes=5)).isoformat())
    assert res_norm["outcome"] == "started"
    violetdb.execute("DELETE FROM story_arcs")

    # Slow pace with 12 turns at +38m -> still too_early (< 12h)
    violetdb.add_user_message("text", "第11句闲聊", created_at=(t0 + timedelta(minutes=32)).isoformat())
    violetdb.add_user_message("text", "第12句闲聊", created_at=(t0 + timedelta(minutes=35)).isoformat())
    monkeypatch.setenv("VIOLET_STORY_PACE", "slow")
    assert director.start_new_arc(force=False, now_iso=at_38m)["outcome"] == "too_early"
    # Once >= 12h elapsed under slow pace -> starts cleanly!
    res_slow = director.start_new_arc(force=False, now_iso=(t0 + timedelta(hours=12, minutes=5)).isoformat())
    assert res_slow["outcome"] == "started"
    violetdb.execute("DELETE FROM story_arcs")

    # Fast pace remains immediately ready even at +1m with 1 message
    monkeypatch.setenv("VIOLET_STORY_PACE", "fast")
    res_fast = director.start_new_arc(force=False, now_iso=(t0 + timedelta(minutes=1)).isoformat())
    assert res_fast["outcome"] == "started"
    violetdb.execute("DELETE FROM story_arcs")

    # force=True always bypasses turn & time gates even under slow pace
    monkeypatch.setenv("VIOLET_STORY_PACE", "slow")
    res_force = director.start_new_arc(force=True, now_iso=at_38m)
    assert res_force["outcome"] == "started"
    assert store.active_arc()["id"] == res_force["arc"]["id"]
