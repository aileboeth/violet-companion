"""Scheduler for Violet's proactive outreach, explicit reminders, and holiday greetings (reworked v0.7.78).

Single-model architecture:
* Code enforces ONLY the 7 hard safety/rhythm gates (enabled/test mode, quiet hours, user off/busy,
  optional timetable gate, daily limit, consecutive unanswered count, and stage-scaled spacing).
* When due, the scheduler prepares a compact proactive note (warmth level, today's fresh daily/life
  events, optional upcoming user event / open plan / schedule moment / web finding, recent proactive
  openings, and phone snapshot) and calls ChatAgent ONCE.
* ChatAgent either writes a short natural message or outputs [NO_REPLY] (skipped, nothing sent).
* Post-send tracking marks shared life events, upcoming events, web findings, and schedule moments
  directly from the actual sent text.
"""
from __future__ import annotations

import json
import logging
import random
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from ai.chat import note_web_mentions, run_commitment_pipeline, run_proactive_pipeline, violetdb
from ai.conversation_state import (
    LIFE_TOPIC,
    VIOLET_SOURCES,
    WEB_TOPIC,
    TopicTracker,
    life_topic_key,
    memory_topic_key,
)
from ai.memory_model import (
    PROGRESS_LABELS,
    effective_event_deadline,
    event_deadline,
    is_date_only,
    mentions_topic,
    parse_time,
    shared_topic_terms,
    touches_topic,
)
from ai.profile_schema import BUSY_VALUES_NO_CLASS_RE, BUSY_VALUES_RE
from ai.profile_store import Profile
from ai.settings import env_bool

logger = logging.getLogger("violet.proactive")

CHINA_TZ = timezone(timedelta(hours=8))
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "proactive_config.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "check_interval_seconds": 60,
    "quiet_hours": {"start": "23:30", "end": "08:00"},
    "daily_message_limit": 3,
    "min_minutes_after_user_message": 90,
    "min_minutes_between_proactive_messages": 180,
    "random_delay_minutes": {
        "morning": [90, 180],
        "noon": [90, 180],
        "afternoon": [120, 240],
        "evening": [90, 180],
        "night": [180, 300],
        "other": [120, 240],
    },
    # Backoff on completely unanswered proactive messages (any user reply resets to 0).
    "unanswered_backoff_factor": 2.0,
    "max_backoff_multiplier": 8,
    "max_cold_streak": 2,
    # Stepped backoff (in minutes) on consecutive skipped/declined proactive checks ([NO_REPLY]),
    # combined with unanswered_count and reset immediately on any user message.
    "skip_backoff_minutes": [120, 240, 360],
    "event_topics": {
        "enabled": True,
        "lookahead_hours": 24,
        "max_days_since_user_mention": 2,
    },
    "commitments": {
        "enabled": True,
        "max_attempts": 3,
        "retry_minutes": 5,
    },
}

CHECKIN_RE = re.compile(
    r"(今天|今晚|今早|最近|这两天|这几天)[^，。！？!?\n]{0,8}(怎么样|怎么过|还好吗|还顺|顺不顺|累不累|忙不忙|过得)|"
    r"吃(饭)?了(吗|没)|吃得怎么样|在干嘛|在做什么|起床了(吗|没)"
)
_SLEEP_IN_HINT_RE = re.compile(r"睡懒觉|补觉|午睡|多睡会儿|多睡一会|睡到自然醒|晚点起|晚起")
_PASSIVE_DAY_PLAN_RE = re.compile(
    r"睡懒觉|补觉|窝在宿舍|待在宿舍|呆在宿舍|宅在宿舍|宿舍待一天|宅在家|待在家|呆在家|在家待着|在家呆着|在家待一天|窝在家|不出门"
)
_OUTING_EVENT_RE = re.compile(r"出去玩|出门|去吃饭|约饭|聚餐|聚会|逛街|去逛|外出|出游|去外面|出去吃|见面|去图书馆|去咖啡馆|去看电影|出去逛")
_SEEDED_CUE_RE = re.compile(
    r"走神|静不下|心烦|烦|不对劲|陌生|消息|电话|刚才|停顿|情绪|累|叹气|想事情|愣|发呆|睡不着|睡不好|不安|闷|算了|没事|……"
)


def _ensure_tz(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=_zone()) if dt.tzinfo is None else dt


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _story_beat_touched(
    sent_text: str,
    offered_story: dict[str, Any],
    *,
    offered_life_events: list[dict[str, Any]],
    shared_life_ids: list[int],
) -> bool:
    """Whether the actual sent proactive text genuinely touched the offered story beat (not hijacked by chores)."""
    text = (sent_text or "").strip()
    if not text:
        return False
    hook = str(offered_story.get("hook") or "").strip()
    title = str(offered_story.get("title") or "").strip()
    cast = [str(x).strip() for x in (offered_story.get("cast") or []) if str(x).strip()]
    combined = " ".join(part for part in (title, hook, *cast) if part)
    direct_hit = bool(
        (hook and (touches_topic(text, hook) or mentions_topic(text, hook)))
        or (title and mentions_topic(text, title))
        or (combined and shared_topic_terms(text, combined))
        or any(len(item) >= 2 and item in text for item in cast)
    )
    if shared_life_ids:
        return direct_hit
    if direct_hit:
        return True
    if offered_story.get("status") == "seeded" and not offered_life_events:
        return bool(_SEEDED_CUE_RE.search(text))
    return False


def now_china() -> datetime:
    """Current time in the configured zone (VIOLET_TIMEZONE; name kept for compatibility)."""
    from ai.settings import now_local
    return now_local()


def _zone():
    from ai.settings import local_timezone
    return local_timezone()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=_zone())
    return parsed.astimezone(_zone())


def time_bucket(current: datetime | None = None) -> str:
    hour = (current or now_china()).hour
    if 5 <= hour < 11:
        return "morning"
    if 11 <= hour < 14:
        return "noon"
    if 14 <= hour < 18:
        return "afternoon"
    if 18 <= hour < 23:
        return "evening"
    return "night"


def minutes_since(value: str | None, current: datetime | None = None) -> float | None:
    parsed = parse_iso(value)
    if not parsed:
        return None
    return ((current or now_china()) - parsed).total_seconds() / 60


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in (patch or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(default, ensure_ascii=False, indent=2), encoding="utf-8")
        return dict(default)
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return dict(default)
    if not isinstance(loaded, dict):
        return dict(default)
    return deep_merge(default, loaded)


def _format_gap(minutes: float | None) -> str:
    if minutes is None or minutes < 0:
        return "很久"
    total = int(minutes)
    if total < 60:
        return f"{max(1, total)} 分钟"
    hours, rem = divmod(total, 60)
    if hours >= 24:
        return f"{hours // 24} 天多"
    return f"{hours} 小时" + (f" {rem} 分钟" if rem >= 10 else "")


def _format_schedule_moment(sm: dict[str, Any]) -> str:
    """Render one schedule moment with its structured details (course, kind, start / last_end / day counts)."""
    mtype = sm.get("type")
    note = str(sm.get("note") or "").strip()
    if mtype == "exam_tomorrow":
        exam = str(sm.get("exam") or "").strip()
        kind = str(sm.get("kind") or "考试").strip()
        kind_label = f"{kind}考试" if kind in ("期末", "期中") else kind
        when = f"（{sm['start']}）" if sm.get("start") else ""
        head = f"明天有「{exam}」{kind_label}{when}" if exam else f"明天有{kind_label}{when}"
        return f"{head}：{note}" if note else head
    if mtype == "classes_over_today":
        last_end = sm.get("last_end")
        count = sm.get("classes_today")
        parts = []
        if last_end:
            parts.append(f"最后一节课到 {last_end}")
        if count:
            parts.append(f"今天共 {count} 节课")
        head = f"今天课表已结束（{'，'.join(parts)}）" if parts else ""
        return f"{head}：{note}" if head and note else (head or note or str(mtype or ""))
    if mtype == "dense_week":
        full_days = sm.get("full_days")
        total = sm.get("classes_next_7_days")
        parts = []
        if full_days:
            parts.append(f"未来 7 天有 {full_days} 天满课")
        if total:
            parts.append(f"共 {total} 节课")
        head = "，".join(parts)
        return f"{head}：{note}" if head and note else (head or note or str(mtype or ""))
    return note or str(mtype or "")


class ProactiveScheduler:
    """Background scheduler for Violet's proactive messages, explicit reminders, and holiday greetings."""

    HOLIDAY_ATTEMPTS = 2

    def __init__(
        self,
        chat_agent,
        send_messages: Callable[[list[dict[str, Any]], int], dict[str, Any] | None],
        config_path: str | Path = DEFAULT_CONFIG_PATH,
        is_busy: Callable[[], bool] | None = None,
        pipeline_lock=None,
    ):
        self.chat_agent = chat_agent
        self.send_messages = send_messages
        self.config_path = Path(config_path)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._is_busy = is_busy or (lambda *_a: False)
        self._pipeline_lock = pipeline_lock or threading.RLock()
        self._scope_lock: Callable[[str | None], Any] | None = None
        self.tracker = TopicTracker(violetdb)
        self.profile = Profile(violetdb)
        self.config = self.load_config()

    def attach_runtime(self, is_busy: Callable[..., bool], pipeline_lock, channel_context: Callable | None = None,
                       scope_lock: Callable[[str | None], Any] | None = None) -> None:
        self._is_busy = is_busy
        self._pipeline_lock = pipeline_lock
        self._scope_lock = scope_lock
        if channel_context is not None:
            self._channel_context = channel_context

    def _busy_in_scope(self, scope: str) -> bool:
        try:
            return bool(self._is_busy(scope))
        except TypeError:
            return bool(self._is_busy())

    def _channel_scope(self):
        from ai.channels.context import channel_scope
        provider = getattr(self, "_channel_context", None)
        try:
            context = provider() if provider is not None else None
        except Exception:
            logger.exception("[ProactiveScheduler] channel unknown; using WeChat")
            context = None
        if context is None and provider is not None:
            from ai import memory_scope
            if memory_scope.current() != memory_scope.MAIN:
                return None
        if context is None:
            from ai import memory_scope
            if memory_scope.for_channel("wechat") != memory_scope.current():
                return None
        return channel_scope(context)

    def _each_scope(self, work) -> None:
        from ai import memory_scope
        for scope in memory_scope.all_scopes():
            if self._scope_lock is not None and self._busy_in_scope(scope):
                continue
            lock = self._scope_lock(scope) if self._scope_lock is not None else None
            if lock is not None and not lock.acquire(blocking=False):
                continue
            try:
                with memory_scope.run_as(scope):
                    scoped = self._channel_scope()
                    if scoped is None:
                        continue
                    try:
                        with scoped:
                            work()
                    except Exception:
                        logger.exception("[ProactiveScheduler] tick failed for persona %s", scope)
            finally:
                if lock is not None:
                    lock.release()

    def load_config(self) -> dict[str, Any]:
        self.config = load_json(self.config_path, DEFAULT_CONFIG)
        try:
            from ai.control_config import store
            overrides = store().proactive_overrides()
            if overrides:
                self.config = deep_merge(self.config, overrides)
        except Exception:
            logger.exception("[ProactiveScheduler] control center overrides unavailable; using config file")
        return self.config

    def reload(self) -> None:
        with self._lock:
            self.load_config()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def on_user_message(self) -> None:
        """Any message from the user resets unanswered/skip backoff and schedules the next check cleanly."""
        with self._lock:
            self.load_config()
            self._reset_skip_backoff()
            self._set_next_proactive_at(self._random_next_time(now_china()))

    def _reset_skip_backoff(self) -> None:
        row = violetdb.fetch_one("SELECT MAX(id) AS max_id FROM proactive_events")
        max_id = int(row["max_id"]) if row and row.get("max_id") is not None else 0
        violetdb.set_proactive_setting("skip_backoff_reset_event_id", max_id)

    def _get_next_proactive_at(self) -> datetime | None:
        return parse_iso(violetdb.get_proactive_setting("next_proactive_at"))

    def _set_next_proactive_at(self, value: datetime) -> None:
        violetdb.set_proactive_setting("next_proactive_at", value.isoformat())

    # ------------------------------------------------------------------
    # Stage-scaled warmth & spacing
    # ------------------------------------------------------------------
    def _warmth_profile(self, current: datetime | None = None) -> tuple[Any, dict[str, Any] | None, str | None, int, dict[str, Any]]:
        from ai.relationship import RelationshipView, assess, proactive_pace, warmth_level
        try:
            view = assess(violetdb, current)
        except Exception:                                    # noqa: BLE001
            view = RelationshipView("new")
        try:
            from ai import persona_templates as pt
            persona_stage = pt.stage(None, violetdb)
            rel_kind = (pt.relationship(None) or {}).get("kind")
        except Exception:                                    # noqa: BLE001
            persona_stage, rel_kind = None, None
        level = warmth_level(view, persona_stage, rel_kind=rel_kind)
        return view, persona_stage, rel_kind, level, proactive_pace(level)

    def _effective_intervals(self, current: datetime | None = None) -> tuple[float, float, int, dict[str, Any]]:
        from ai.relationship import scaled_minutes
        _, _, _, level, pace = self._warmth_profile(current)
        try:
            pref = self.profile.preferences.effective().get("proactive_chat") or {}
        except Exception:                                    # noqa: BLE001
            pref = {}
        less = pref.get("value") == "less"
        if less:
            pace = {**pace, "delay_scale": 1.0, "after_user_scale": 1.0, "interval_scale": 1.0}
        base_after = float(self.config.get("min_minutes_after_user_message", 30))
        base_between = float(self.config.get("min_minutes_between_proactive_messages", 120))
        after_scale = 1.0 if less else float(pace["after_user_scale"])
        between_scale = 1.0 if less else float(pace["interval_scale"])
        return (
            scaled_minutes(base_after, after_scale, floor=25),
            scaled_minutes(base_between, between_scale, floor=50),
            level,
            pace,
        )

    def _random_next_time(self, current: datetime) -> datetime:
        from ai.relationship import scaled_minutes
        bucket = time_bucket(current)
        ranges = self.config.get("random_delay_minutes", {})
        min_delay, max_delay = ranges.get(bucket) or ranges.get("other") or [60, 150]
        _, _, _, pace = self._effective_intervals(current)
        scale = float(pace["delay_scale"])
        lo = int(round(scaled_minutes(float(min_delay), scale, floor=20)))
        hi = max(lo, int(round(scaled_minutes(float(max_delay), scale, floor=25))))
        return current + timedelta(minutes=random.randint(lo, hi))

    def _preference_multiplier(self) -> float:
        pref = self.profile.preferences.effective().get("proactive_chat") or {}
        if pref.get("value") != "less":
            return 1.0
        return 2.0 if pref.get("origin") == "explicit" else 1.5

    def _backoff_next_time(self, current: datetime) -> datetime:
        base = self._random_next_time(current)
        unanswered = self.unanswered_count(current)
        factor = float(self.config.get("unanswered_backoff_factor", 2.0))
        cap = float(self.config.get("max_backoff_multiplier", 8))
        multiplier = min(cap, factor ** unanswered) * self._preference_multiplier()
        return current + (base - current) * multiplier

    def unanswered_count(self, current: datetime | None = None) -> int:
        """Consecutive proactive chat messages sent since the user's latest message (any reply resets to 0)."""
        return len(self._unanswered_proactive(current or now_china()))

    def _skip_backoff_steps(self) -> list[float]:
        raw = self.config.get("skip_backoff_minutes")
        if isinstance(raw, (list, tuple)):
            steps = [float(x) for x in raw if isinstance(x, (int, float)) and float(x) > 0]
            if steps:
                return steps
        return [120.0, 240.0, 360.0]

    def consecutive_skip_count(self, current: datetime | None = None) -> int:
        """Consecutive non-final-check skipped/failed regular proactive checks since the latest user reply or send."""
        from ai import context_cut
        last_user = context_cut.owner_floor(violetdb.get_latest_message_at(role="user"))
        last_user_at = _ensure_tz(parse_time(last_user)) if last_user else None
        try:
            reset_id = int(violetdb.get_proactive_setting("skip_backoff_reset_event_id") or 0)
        except (TypeError, ValueError):
            reset_id = 0
        count = 0
        for row in violetdb.fetch_all(
            "SELECT id, status, reason, created_at FROM proactive_events "
            "WHERE event_type NOT IN ('commitment_reminder', 'holiday_greeting', 'manual_proactive_test') "
            "ORDER BY id DESC LIMIT 20"
        ):
            if int(row["id"]) <= reset_id:
                break
            at = _ensure_tz(parse_time(row["created_at"])) if row.get("created_at") else None
            if at is not None and last_user_at is not None and at <= last_user_at:
                break
            status = str(row.get("status") or "")
            reason = str(row.get("reason") or "")
            if status == "sent":
                break
            if status == "skipped" and reason.startswith("final check:"):
                continue
            if status in ("skipped", "failed"):
                count += 1
        return count

    def _skip_backoff_next_time(self, current: datetime) -> datetime:
        current = _ensure_tz(current) or now_china()
        steps = self._skip_backoff_steps()
        skips = max(1, self.consecutive_skip_count(current))
        unanswered = self.unanswered_count(current)
        idx = min(len(steps) - 1, (skips - 1) + unanswered)
        pref_mult = self._preference_multiplier()
        delay_minutes = min(steps[-1] * pref_mult, steps[idx] * pref_mult)
        return current + timedelta(minutes=delay_minutes)

    def _apply_skip_backoff(self, current: datetime) -> datetime:
        current = _ensure_tz(current) or now_china()
        with self._lock:
            target = self._skip_backoff_next_time(current)
            existing = self._get_next_proactive_at()
            chosen = existing if (existing is not None and existing > target) else target
            self._set_next_proactive_at(chosen)
            logger.info(
                "[ProactiveScheduler] skip backoff (skips=%d, unanswered=%d) -> next at %s",
                self.consecutive_skip_count(current),
                self.unanswered_count(current),
                chosen.isoformat(),
            )
            return chosen

    # ------------------------------------------------------------------
    # Loop & ticks
    # ------------------------------------------------------------------
    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick()
            except Exception:
                logger.exception("[ProactiveScheduler] tick failed")
            interval = int(self.config.get("check_interval_seconds", 60))
            self._stop_event.wait(max(5, interval))

    def tick(self) -> None:
        if self._scope_lock is not None:
            if not self._busy_in_scope("main"):
                main_lock = self._scope_lock("main")
                if main_lock.acquire(blocking=False):
                    try:
                        self._poll_phone_events()
                    finally:
                        main_lock.release()
            self._each_scope(self._tick_locked)
            return
        if self._is_busy():
            return
        if not self._pipeline_lock.acquire(blocking=False):
            return
        try:
            self._poll_phone_events()
            self._each_scope(self._tick_locked)
        finally:
            self._pipeline_lock.release()

    def _tick_locked(self) -> None:
        with self._lock:
            self.load_config()
            if not self.config.get("enabled", True):
                return
            current = now_china()
            violetdb.refresh_event_states()
            self.tracker.expire_unanswered()

        # Explicit user-requested reminders and holiday greetings run outside the regular chat cap.
        if self._deliver_due_commitments(current):
            return
        if self._holiday_greeting(current):
            return

        with self._lock:
            due, reason = self._is_due(current)
            moment = self._phone_moment(current) if not due and reason == "not due yet" else None
            if moment:
                due, reason = self._is_due(current, ignore_next_at=True)
                reason = "phone moment" if due else reason
            if not due:
                return
            event_context = self._build_event_context(current)
            if moment:
                event_context["phone_moment"] = moment
                from ai import phone_events
                phone_events.consume_moment()
            self._set_next_proactive_at(self._random_next_time(current))

        self._add_phone(event_context)
        logger.info("[ProactiveScheduler] triggering proactive pipeline: %s", reason)
        pipeline = run_proactive_pipeline(event_context=event_context, chat_agent=self.chat_agent)
        self._handle_pipeline_result(pipeline, event_context, kind="scheduled")

    @staticmethod
    def _latest_user_message_at() -> str | None:
        from ai import context_cut
        return violetdb.get_latest_message_at(role="user", since=context_cut.owner_floor() or None)

    @staticmethod
    def _latest_proactive_sent_at() -> str | None:
        from ai import context_cut
        return violetdb.get_latest_proactive_event_at(status="sent", since=context_cut.owner_floor() or None)

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            self.load_config()
            current = now_china()
            due, reason = self._is_due(current)
            from ai.relationship import WARMTH_LABELS
            view, _, _, level, _ = self._warmth_profile(current)
            eff_after, eff_between, _, _ = self._effective_intervals(current)
            unanswered = self.unanswered_count(current)
            last_user = self._latest_user_message_at()
            last_sent = self._latest_proactive_sent_at()
            return {
                "enabled": self.config.get("enabled", True),
                "current_time": current.isoformat(),
                "next_proactive_at": violetdb.get_proactive_setting("next_proactive_at"),
                "last_user_message_at": last_user,
                "last_proactive_sent_at": last_sent,
                "minutes_since_user_message": minutes_since(last_user, current),
                "minutes_since_last_proactive": minutes_since(last_sent, current),
                "daily_sent_count": self._today_sent_count(current),
                "daily_message_limit": self.config.get("daily_message_limit"),
                "relationship_stage": view.stage,
                "warmth_level": level,
                "warmth_label": WARMTH_LABELS.get(level, ""),
                "effective_min_after_user_minutes": eff_after,
                "effective_min_between_minutes": eff_between,
                "is_due": due,
                "due_reason": reason,
                "unanswered_count": unanswered,
                "cold_streak": unanswered,
                "consecutive_skip_count": self.consecutive_skip_count(current),
                "cooling_topics": self.tracker.cooling_topics(),
                "pending_commitments": violetdb.list_commitments(["pending", "sending"], limit=20),
            }

    def force_run(self, send: bool = False, event_context_patch: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            self.load_config()
            current = now_china()
            event_context = self._build_event_context(current)
            if event_context_patch:
                event_context = deep_merge(event_context, event_context_patch)
            event_context["event_type"] = "manual_proactive_test"
            event_context["manual_test"] = True

        if not self._pipeline_lock.acquire(timeout=180):
            raise RuntimeError("pipeline busy: a user turn is still being processed")
        try:
            scoped = self._channel_scope()
            if scoped is None:
                raise RuntimeError("这个人设没有可以发消息的渠道")
            with scoped:
                pipeline = run_proactive_pipeline(event_context=event_context, chat_agent=self.chat_agent)
                if send:
                    self._handle_pipeline_result(pipeline, event_context)
        finally:
            self._pipeline_lock.release()
        return pipeline

    # ------------------------------------------------------------------
    # Hard gates (7 simple rules)
    # ------------------------------------------------------------------
    def _is_due(self, current: datetime, ignore_next_at: bool = False) -> tuple[bool, str]:
        current = _ensure_tz(current) or now_china()
        next_at = self._get_next_proactive_at()
        if not next_at and not ignore_next_at:
            self._set_next_proactive_at(self._random_next_time(current))
            return False, "next proactive time initialized"
        if not ignore_next_at and current < next_at:
            return False, "not due yet"
        if self._in_quiet_hours(current):
            self._set_next_proactive_at(self._random_next_time(current))
            return False, "quiet hours"
        since_user = minutes_since(self._latest_user_message_at(), current)
        if since_user is None:
            return False, "no user message yet"
        min_after_user, min_between, level, _ = self._effective_intervals(current)
        if since_user < min_after_user:
            return False, "too soon after user message"
        since_sent = minutes_since(self._latest_proactive_sent_at(), current)
        if since_sent is not None and since_sent < min_between:
            return False, "too soon after proactive message"
        prefs = self.profile.preferences.effective()
        proactive_pref = prefs.get("proactive_chat") or {}
        if proactive_pref.get("origin") == "explicit" and proactive_pref.get("value") == "no":
            return False, "the user asked Violet not to start conversations"
        busy = self._busy_situation()
        if busy is not None:
            return False, f"the user said they are busy ({busy['value']}) until {busy['expires_at'][5:16]}"
        sleeping = self._sleep_gate(current, postpone=not ignore_next_at)
        if sleeping is not None:
            return False, sleeping
        gate = self._schedule_gate(current)
        if gate is not None and gate.blocked:
            self._postpone_past(gate)
            return False, gate.reason()
        daily_limit = self._effective_daily_limit(current, level=level)
        if self._today_sent_count(current) >= daily_limit:
            return False, "daily proactive limit reached"
        unanswered = self.unanswered_count(current)
        if unanswered >= int(self.config.get("max_cold_streak", 2)):
            return False, f"waiting for the user to reply ({unanswered} unanswered)"
        return True, "due"

    @staticmethod
    def _active_relationship() -> tuple[str | None, str]:
        try:
            from ai import persona_templates as pt
            rel = pt.relationship(None) or {}
            return rel.get("kind"), str(rel.get("label") or "").strip()
        except Exception:                                    # noqa: BLE001
            return None, ""

    def _has_sleep_in_hint(self, current: datetime) -> bool:
        today_iso = current.date().isoformat()
        try:
            for s in self.profile.situations.current(["availability", "activity"]):
                if _SLEEP_IN_HINT_RE.search(str(s.get("value") or "")):
                    return True
        except Exception:                                    # noqa: BLE001
            pass
        try:
            for m in violetdb.list_recent_event_memories(kinds=["event", "background"], include_ended=False, limit=15):
                if m.get("status") != "active":
                    continue
                et = str(m.get("event_time") or "").strip()
                if et and et[:10] != today_iso:
                    continue
                if _SLEEP_IN_HINT_RE.search(str(m.get("content") or "")):
                    return True
        except Exception:                                    # noqa: BLE001
            pass
        return False

    def _sleep_gate(self, current: datetime, *, postpone: bool = True) -> str | None:
        try:
            from ai import phone_state
            sleeping, reason = phone_state.sleep_check(current, sleep_in_hint=self._has_sleep_in_hint(current))
        except Exception:                                    # noqa: BLE001
            return None
        if not sleeping:
            return None
        if postpone:
            later = current + timedelta(minutes=random.randint(30, 60))
            current_next = self._get_next_proactive_at()
            if current_next is None or current_next <= current:
                self._set_next_proactive_at(later)
        return reason or "user likely sleeping"

    def _has_priority_topic(self, current: datetime, *, level: int) -> bool:
        try:
            if self._shareable_story_beat(current, warmth_level=level):
                return True
        except Exception:                                    # noqa: BLE001
            pass
        try:
            cooling = self.tracker.cooling_topics()
            cooling_ids = {c.get("memory_id") for c in cooling if c.get("memory_id")}
            if self._mentionable_upcoming_events(cooling_ids, current):
                return True
        except Exception:                                    # noqa: BLE001
            pass
        return False

    def _effective_daily_limit(
        self,
        current: datetime,
        *,
        level: int | None = None,
        has_priority_topic: bool | None = None,
    ) -> int:
        limit = int(self.config.get("daily_message_limit", 3))
        try:
            proactive_pref = self.profile.preferences.effective().get("proactive_chat") or {}
        except Exception:                                    # noqa: BLE001
            proactive_pref = {}
        if proactive_pref.get("origin") == "explicit" and proactive_pref.get("value") == "less":
            limit = min(limit, 1)
        if level is None:
            _, _, _, level, _ = self._warmth_profile(current)
        if level == 0:
            if has_priority_topic is None:
                has_priority_topic = self._has_priority_topic(current, level=level)
            limit = min(limit, 2 if has_priority_topic else 1)
        return limit

    def _in_quiet_hours(self, current: datetime) -> bool:
        quiet = self.config.get("quiet_hours") or {}
        start, end = quiet.get("start"), quiet.get("end")
        if not start or not end:
            return False
        now_m = current.hour * 60 + current.minute
        start_m, end_m = self._hhmm_to_minutes(start), self._hhmm_to_minutes(end)
        if start_m <= end_m:
            return start_m <= now_m < end_m
        return now_m >= start_m or now_m < end_m

    @staticmethod
    def _hhmm_to_minutes(value: str) -> int:
        hour, minute = value.split(":", 1)
        return int(hour) * 60 + int(minute)

    def _day_start(self, current: datetime) -> str:
        return current.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()

    def _today_sent_count(self, current: datetime) -> int:
        from ai import context_cut
        return violetdb.count_proactive_events_since(
            context_cut.owner_floor(self._day_start(current)),
            status="sent",
            exclude_event_types=("commitment_reminder", "holiday_greeting"),
        )

    def _busy_situation(self) -> dict[str, Any] | None:
        pattern = BUSY_VALUES_RE if env_bool("VIOLET_SCHEDULE_PROACTIVE", False) else BUSY_VALUES_NO_CLASS_RE
        for situation in self.profile.situations.current(["availability", "activity"]):
            if pattern.search(situation["value"]):
                return situation
        return None

    # ------------------------------------------------------------------
    # Single-call proactive context & direct note for ChatAgent
    # ------------------------------------------------------------------
    def _build_event_context(self, current: datetime) -> dict[str, Any]:
        current = _ensure_tz(current) or now_china()
        try:
            from ai.daily_life import DailyLife
            DailyLife(violetdb).ensure_today(current)
        except Exception:                                    # noqa: BLE001
            logger.debug("[ProactiveScheduler] daily life ensure_today skipped", exc_info=True)

        from ai.relationship import WARMTH_LABELS
        view, persona_stage, rel_kind, level, _ = self._warmth_profile(current)
        _, rel_label = self._active_relationship()
        state = self._conversation_state(current)
        schedule_moments = self._schedule_moments(current)
        if schedule_moments:
            state["allowed_schedule_moments"] = schedule_moments
        story_beat = self._shareable_story_beat(current, warmth_level=level)
        if story_beat and view.stage != "distance":
            state["offered_story_beat"] = story_beat
            # Never mix mundane life_events onto an active/seeded story proactive (#219 #1)
            state["allowed_life_events"] = []
        else:
            story_beat = None
        unanswered = self._unanswered_proactive(current)
        recent, habit_note = self._recent_proactive(current)
        since_user = minutes_since(self._latest_user_message_at(), current)
        sent_today = self._today_sent_count(current)
        try:
            proactive_pref = self.profile.preferences.effective().get("proactive_chat") or {}
        except Exception:                                    # noqa: BLE001
            proactive_pref = {}
        less_proactive = proactive_pref.get("value") == "less"
        upcoming = [m for m in state.get("allowed_memories") or [] if m.get("type") == "upcoming_event"]
        daily_limit = self._effective_daily_limit(
            current,
            level=level,
            has_priority_topic=bool(story_beat or upcoming),
        )
        class_ok = not env_bool("VIOLET_SCHEDULE_PROACTIVE", False)

        note, summary_topic = self._compose_proactive_note(
            view=view,
            level=level,
            since_user=since_user,
            sent_today=sent_today,
            daily_limit=daily_limit,
            unanswered=unanswered,
            life_events=[] if story_beat else (state.get("allowed_life_events") or []),
            upcoming=upcoming,
            schedule_moments=schedule_moments,
            story_beat=story_beat,
            recent=recent,
            habit_note=habit_note,
            class_ok=class_ok,
            less_proactive=less_proactive,
            rel_kind=rel_kind,
            rel_label=rel_label,
            persona_stage=persona_stage,
        )
        return {
            "event_type": "scheduled_proactive_check",
            "scheduled_at": current.isoformat(),
            "current_time": current.isoformat(),
            "time_bucket": time_bucket(current),
            "minutes_since_user_message": since_user,
            "minutes_since_last_proactive": minutes_since(self._latest_proactive_sent_at(), current),
            "daily_sent_count": sent_today,
            "daily_message_limit": daily_limit,
            "relationship_stage": view.stage,
            "warmth_level": level,
            "warmth_label": WARMTH_LABELS.get(level, ""),
            "class_proactive_allowed": class_ok,
            "summary_topic": summary_topic,
            "summary_reason": f"热度：{WARMTH_LABELS.get(level, '')}（{summary_topic}）",
            "proactive_note": note,
            "conversation_state": state,
        }

    def _compose_proactive_note(
        self,
        *,
        view,
        level: int,
        since_user: float | None,
        sent_today: int,
        daily_limit: int,
        unanswered: list[dict[str, Any]],
        life_events: list[dict[str, Any]],
        upcoming: list[dict[str, Any]],
        schedule_moments: list[dict[str, Any]],
        recent: list[dict[str, Any]],
        habit_note: str | None,
        class_ok: bool,
        less_proactive: bool = False,
        story_beat: dict[str, Any] | None = None,
        rel_kind: str | None = None,
        rel_label: str = "",
        persona_stage: dict[str, Any] | None = None,
        open_plans: list[dict[str, Any]] | None = None,
        web_findings: list[dict[str, Any]] | None = None,
    ) -> tuple[str, str]:
        from ai.relationship import WARMTH_LABELS
        if rel_kind is None:
            rel_kind, detected_label = self._active_relationship()
            if not rel_label:
                rel_label = detected_label
            if persona_stage is None:
                try:
                    from ai import persona_templates as pt
                    persona_stage = pt.stage(None, violetdb)
                except Exception:                            # noqa: BLE001
                    persona_stage = None
        gap = _format_gap(since_user)
        warmth_label = WARMTH_LABELS.get(level, WARMTH_LABELS[0])
        stage_label = str((persona_stage or {}).get("label") or "").strip()
        is_builtin_rel = rel_kind == "persona"
        rel_prefix = (
            f"你们的设定关系是「{rel_label or '默认关系'}」"
            + (f"，当前处于阶段「{stage_label}」" if stage_label else "")
            + f"（热度：{warmth_label}）"
        )
        lines: list[str] = ["【主动联系参考】"]
        long_quiet_first = (
            view.stage != "distance"
            and not less_proactive
            and sent_today == 0
            and not unanswered
            and since_user is not None
            and since_user >= 300
        )
        if view.stage == "distance":
            lines.append("- 对方明确要求保持轻松友好的距离：除非下面有很具体值得分享的小事，否则直接输出 [NO_REPLY]；即便开口也不撒娇、不用亲昵称呼。")
            topic = "distance"
        elif less_proactive:
            lines.append(
                f"- 对方希望你平时少主动发消息（当前热度：{warmth_label}，"
                f"距对方上次说话约 {gap}，今日已主动 {sent_today}/{daily_limit} 次）："
                "尊重对方的节奏，克制一点；下面有具体值得分享的小事或临近事项时再简短自然地说一句，"
                "没有合适内容就直接输出 [NO_REPLY]，不用刻意来蹭存在感。"
            )
            topic = "less_proactive"
        elif level >= 3:
            if is_builtin_rel:
                if long_quiet_first:
                    lines.append(
                        f"- {rel_prefix}，今天还没和对方说过话，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "按你的人设和当前阶段自然热情地来找对方就好；就算下面没有特别的大事，也可以顺着刚冒出的小念头、一点想念或轻巧搭话自然开口，不必强等大事；"
                        "仅在对方正在睡觉或明确正忙时才输出 [NO_REPLY]。"
                    )
                else:
                    lines.append(
                        f"- {rel_prefix}，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "按你的人设和当前阶段的分寸自然来找对方、分享刚发生的小事或流露一点在意与牵挂，简短自然即可。"
                    )
            else:
                if long_quiet_first:
                    lines.append(
                        f"- 你们已经很亲近（{warmth_label}），今天还没和对方说过话，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "就算下面没有特别的大事，也可以自然热情地来蹭个存在感、说一句想对方或顺着刚冒出的小念头简短开口，贴合你的人设和阶段，不必强等大事；"
                        "仅在对方正在睡觉或明确正忙时才输出 [NO_REPLY]。"
                    )
                else:
                    lines.append(f"- 你们已经很亲近（{warmth_label}），距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                                 "可以自然热情地来蹭个存在感、分享刚发生的小事、撒个娇或说一句想对方，贴合你的人设和阶段，简短自然即可。")
            topic = "warm_deep"
        elif level == 2:
            if is_builtin_rel:
                if long_quiet_first:
                    lines.append(
                        f"- {rel_prefix}，今天还没和对方说过话，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "按你们的关系和当前阶段自然开口即可；就算下面没有特别的大事，也可以顺着今天的小念头、对对方的在意或之前聊过的话茬大方发一句，不必强等大事"
                        "（不用过度犹豫，也别问空洞的“吃了吗/在干嘛”）；仅在对方正在睡觉或明确正忙时才输出 [NO_REPLY]。"
                    )
                else:
                    lines.append(
                        f"- {rel_prefix}，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "按你们的关系和当前阶段自然开口即可，有今天的小念头、对对方的在意或具体小事就大方发一句（不用过度犹豫，也别问空洞的“吃了吗/在干嘛”）。"
                    )
            else:
                if long_quiet_first:
                    lines.append(
                        f"- 你们已经挺熟了（{warmth_label}），今天还没和对方说过话，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "就算下面没有特别的大事，也可以顺着随口冒出的小念头、一点想念或之前聊过的话茬大方发一句，不必强等大事"
                        "（不用过度犹豫，也别问空洞的“吃了吗/在干嘛”）；仅在对方正在睡觉或明确正忙时才输出 [NO_REPLY]。"
                    )
                else:
                    lines.append(f"- 你们已经挺熟了（{warmth_label}），距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                                 "只要有今天的小事、想念或随口冒出的小念头，就大方发一句（不用过度犹豫，也别问空洞的“吃了吗/在干嘛”）。")
            topic = "warm_active"
        elif level == 1:
            if is_builtin_rel:
                if long_quiet_first:
                    lines.append(
                        f"- {rel_prefix}，今天还没和对方说过话，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "按你们原本的关系和当前阶段的分寸，主动自然地搭一句话就好，不必装作初识；"
                        "就算下面没有特别的大事，也可以顺着刚冒出的小念头、对对方的在意或之前聊过的话茬自然开口，不必强等大事；"
                        "仅在对方正在睡觉或明确正忙时才输出 [NO_REPLY]。"
                    )
                else:
                    lines.append(
                        f"- {rel_prefix}，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "按你们原本的关系和当前阶段的分寸来，有顺口想提的小念头、对对方的在意或临近事项时自然发一句就好，不必装作初识。"
                    )
            else:
                if long_quiet_first:
                    lines.append(
                        f"- 你们正在慢慢熟起来（{warmth_label}），今天还没和对方说过话，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "就算下面没有特别的大事，也可以顺着随口冒出的小念头、轻松问候或之前聊过的话茬自然发一句，不必强等大事；"
                        "仅在对方正在睡觉或明确正忙时才输出 [NO_REPLY]。"
                    )
                else:
                    lines.append(f"- 你们正在慢慢熟起来（{warmth_label}），距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                                 "有下面的生活小事、计划，或隔了一阵子想轻轻搭一句时，自然说一句就好。")
            topic = "warming"
        else:
            if is_builtin_rel:
                if long_quiet_first:
                    lines.append(
                        f"- {rel_prefix}，今天还没和对方说过话，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "按你们原本的关系背景和当前阶段的分寸，主动轻声搭一句话就好（保留已有相处底色，不擦掉关系设定，也不越过当前阶段去直白说想念或撒娇）；"
                        "就算没有特别的大事，也可以顺着刚冒出的念头、之前聊过的话茬或对对方近况的轻问自然开口，不必强等大事；仅在对方正在睡觉或明确正忙时才输出 [NO_REPLY]。"
                    )
                else:
                    lines.append(
                        f"- {rel_prefix}，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "按你们原本的关系背景和当前阶段的分寸克制开口（保留已有相处底色，不擦掉关系设定，也不越过当前阶段去直白说想念或撒娇）；"
                        "有真正值得搭一句的念头、伏笔或临近事项时再简短发一句，没有合适话头就直接输出 [NO_REPLY]。"
                    )
            else:
                if long_quiet_first:
                    lines.append(
                        f"- 你们还在互相熟悉（{warmth_label}），今天还没和对方说过话，距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                        "即使下面没有特别的大事，也可以顺着随口冒出的小念头、之前聊过的话茬或轻松问候自然发一句简短消息（还不说想念、不撒娇）；"
                        "仅在对方正在睡觉或明确正忙时才输出 [NO_REPLY]。"
                    )
                else:
                    lines.append(f"- 你们还在互相熟悉（{warmth_label}），距对方上次说话约 {gap}（今日已主动 {sent_today}/{daily_limit} 次）："
                                 "下面有具体值得提的小事或临近事项时再顺口发一句；没有合适话题就输出 [NO_REPLY]，还不说想念、不撒娇。")
            topic = "initial"

        if unanswered:
            last = unanswered[0]
            waited = float(last.get("elapsed_hours", last.get("hours", 0)))
            gate = 3.0 if level >= 3 else 4.0
            if level >= 2 and not view.cooled and not less_proactive and len(unanswered) == 1 and waited >= gate:
                lines.append(f"- 你 {last.get('at', '')} 主动发过一条，对方过了约 {int(waited)} 小时还没回："
                             "已经很亲近了，可以带点轻巧小情绪再找一次（想对方、小委屈或玩笑式撒娇），只找这一次；不认真指责、不重复上一条内容。")
                topic = "miss_unanswered"
            else:
                lines.append(f"- 你 {last.get('at', '')} 发的那条对方还没回：若没新鲜事就输出 [NO_REPLY]，别重复催问。")

        from ai import phone_state as _ps
        silent_phone = _ps.effective_sensing_mode() == "silent_dnd"
        if silent_phone:
            lines.append("- 时机判断：对方亲口说过正在睡觉、正忙、开会或别打扰时输出 [NO_REPLY]，其余时间按关系与当前阶段自然决定。")
        elif class_ok:
            lines.append("- 时机判断：对方打游戏、刷视频、刷手机或平时上课都不算勿扰，照常可以发简短轻松的消息；"
                         "无论深夜还是白天/上午补觉，只要屏幕连续熄灭数小时（尤其在充电、步数为 0 或对方提过睡懒觉）疑似仍在睡觉，"
                         "或对方亲口说过正忙/开会/别打扰时，都输出 [NO_REPLY]。")
        else:
            lines.append("- 时机判断：对方打游戏、刷视频、刷手机不算勿扰；"
                         "无论深夜还是白天/上午补觉，只要屏幕连续熄灭数小时疑似仍在睡觉，或对方正忙/别打扰时，都输出 [NO_REPLY]。")
        lines.append(
            "- 开头禁令：禁止以“早上了/上午了/下午了/晚上了/快九点了/几点了”这类机械报时句式开头，"
            "直接从具体念头、轻问或话题自然切入。"
        )

        if story_beat and view.stage != "distance":
            if topic not in ("miss_unanswered", "upcoming_event"):
                topic = "story_beat"
            if story_beat.get("status") == "seeded":
                lines.append(
                    "- 你最近有一件想顺口提起的真实小事（如果决定提，就直接给一个清晰具体、可接话的表层事实或念头，"
                    "严禁发“有点走神……没事”这类欲言又止钓追问的谜语消息；若此刻不想提就彻底不露半句，照常聊别的）：\n"
                    f"  · {story_beat['hook']}"
                )
            else:
                lines.append(
                    "- 你眼下正经历一件事（若要聊起，用自己的口吻直接分享眼下具体进展或真实态度；你自有主见，"
                    "只是愿意跟对方聊聊、听听对方想法，绝不把人生决定甩给对方，也不像念旁白）：\n"
                    f"  · {story_beat['hook']}"
                )
        if life_events:
            if topic not in ("miss_unanswered", "story_beat"):
                topic = "daily_share" if any(e.get("type") == "violet_daily_event" for e in life_events) else "life_share"
            lines.append(
                "- 背景参考（严禁照抄原句或当成生活流水账汇报！只有真想借它自然搭一句话、带出此刻念头或对对方的在意时才提；"
                "觉得平淡琐碎就忽略，改聊别的或按上面热度决定）："
            )
            for ev in life_events:
                lines.append(f"  · {ev['content']}")
        if upcoming:
            topic = "upcoming_event"
            lines.append("- 对方即将到来的事（可在发生前自然提一次比如祝顺利，别追问结果）：")
            for m in upcoming[:2]:
                lines.append(f"  · {m['content']}（{m.get('event_time') or ''}）")
        if schedule_moments:
            lines.append("- 课表小背景（仅供参考，别说成确定事实，不提也正常）：")
            for sm in schedule_moments[:2]:
                lines.append(f"  · {_format_schedule_moment(sm)}")
        if recent:
            preview = " / ".join(f"{r['at']}「{r['text'].replace(chr(10), ' ')[:26]}」" for r in recent[-4:])
            lines.append(f"- 你最近主动发过：{preview}（换个新角度，别重复同样的话）。")
        if habit_note:
            lines.append(f"- {habit_note}")
        return "\n".join(lines), topic

    def _conversation_state(self, current: datetime | None = None) -> dict[str, Any]:
        now_dt = _ensure_tz(current) or parse_time(violetdb.now())
        cooling = self.tracker.cooling_topics()
        cooling_ids = {c.get("memory_id") for c in cooling if c.get("memory_id")}
        upcoming = self._mentionable_upcoming_events(cooling_ids, now_dt)
        upcoming_ids = {m["id"] for m in upcoming}
        restricted = [
            {
                "memory_id": m["id"],
                "content": m["content"],
                "reason": f"{m.get('kind')}: {PROGRESS_LABELS.get(m.get('progress'), m.get('progress')) or m.get('progress')}",
            }
            for m in violetdb.list_recent_event_memories(kinds=["event", "legacy", "background"], limit=20)
            if m["id"] not in upcoming_ids
        ]
        avoid = self.profile.preferences.effective().get("avoid_topic", [])
        restricted += [{"memory_id": None, "content": item["value"], "reason": "user asked not to dwell on this"}
                       for item in avoid]
        allowed = [
            {"id": m["id"], "content": m["content"], "type": "fact"}
            for m in violetdb.list_recent_event_memories(kinds=["fact"], limit=10)
            if m.get("status") == "active" and m["id"] not in cooling_ids
        ]
        allowed += upcoming
        unanswered = self.unanswered_count(now_dt)
        return {
            "unanswered_count": unanswered,
            "cold_streak": unanswered,
            "cooling_topics": cooling,
            "restricted_memories": restricted,
            "allowed_memories": allowed,
            "allowed_life_events": self._shareable_life_events(now_dt),
            "avoid_topics": [item["value"] for item in avoid],
        }

    # ------------------------------------------------------------------
    # Shareable content collectors
    # ------------------------------------------------------------------
    def _shareable_story_beat(self, current: datetime, warmth_level: int | None = None) -> dict[str, Any] | None:
        """2026-11-26: offer at most one fresh active story beat for proactive chat (respects all DND/limits)."""
        try:
            from ai.persona import PersonaCore
            from ai.story_director import StoryDirector
            from ai.story_store import StoryStore, effective_mode
            cur_dt = _ensure_tz(current) or now_china()
            core = PersonaCore.load()
            if effective_mode(core) == "off":
                return None
            if self.unanswered_count(cur_dt) > 0:
                return None
            arc = StoryStore(violetdb).active_arc()
            if not arc or not (arc.get("open_hook") or "").strip():
                return None
            status = str(arc.get("status") or "")
            turns_engaged = int(arc.get("turns_engaged") or 0)
            if warmth_level is None:
                _, _, _, warmth_level, _ = self._warmth_profile(cur_dt)
            warmth = int(warmth_level or 0)
            if status == "seeded":
                created = parse_time(arc.get("created_at"))
                revealed = arc.get("revealed_beats") or []
                if not StoryDirector(violetdb, core)._stage_allows_advance(arc):
                    return None
                if warmth == 0:
                    if revealed or created is None or (cur_dt - created) < timedelta(hours=6):
                        return None
                    if int(arc.get("stage_min") or 0) > 0:
                        return None
                else:
                    min_age = timedelta(hours=6 if not revealed else 12)
                    if created is not None and (cur_dt - created) < min_age:
                        return None
            elif turns_engaged < (2 if warmth == 0 else 1):
                return None
            step_key = f"{status}:{str(arc.get('last_advanced_at') or '')[:16]}"
            if arc.get("proactive_shared_step") == step_key:
                return None
            cast = [str(x).strip() for x in ((arc.get("outline") or {}).get("premise_cast") or []) if str(x).strip()]
            return {
                "id": int(arc["id"]),
                "step_key": step_key,
                "status": status,
                "turns_engaged": turns_engaged,
                "title": arc.get("title") or "",
                "hook": str(arc["open_hook"]).strip(),
                "cast": cast[:6],
            }
        except Exception:                                    # noqa: BLE001
            logger.debug("[ProactiveScheduler] story beat unavailable", exc_info=True)
            return None

    def _shareable_life_events(self, current: datetime | None = None) -> list[dict[str, Any]]:
        try:
            from ai.life_store import LifeStore
            from ai.persona import life_config
            cfg = life_config().get("sharing") or {}
        except Exception:
            logger.exception("[life] sharing config unavailable")
            return []
        if not cfg.get("enabled", True):
            return []
        if self.tracker.topic_state(LIFE_TOPIC)["unengaged"] >= int(cfg.get("cooling_after_disengaged_shares", 2)):
            return []
        now_dt = _ensure_tz(current) or parse_time(violetdb.now())
        min_hours = float(cfg.get("min_hours_between_shares", 18))
        if min_hours > 0 and now_dt is not None:
            last_shared = violetdb.fetch_one(
                "SELECT MAX(shared_with_user_at) AS t FROM life_events WHERE shared_with_user_at IS NOT NULL"
            )
            last_at = parse_time(last_shared["t"]) if last_shared and last_shared.get("t") else None
            if last_at is not None and timedelta(0) <= (now_dt - last_at) < timedelta(hours=min_hours):
                return []
        result, daily_today = [], []
        today_iso = now_dt.date().isoformat() if now_dt is not None else violetdb.now()[:10]
        now_iso = now_dt.isoformat() if now_dt is not None else None
        for event in LifeStore(violetdb).recent_happened(days=float(cfg.get("recent_days", 3)), now=now_iso):
            if event.get("event_type") == "thread_started":
                continue
            if int(event["share_count"]) >= int(cfg.get("max_shares_per_event", 1)):
                continue
            if self.tracker.topic_state(life_topic_key(event["id"]))["cooling"]:
                continue
            if event["source"] == "life_daily":
                detail = _parse_json_dict(event.get("source_detail"))
                if detail.get("shareable") is not True:
                    continue
                if str(event.get("occurred_at") or "")[:10] == today_iso:
                    daily_today.append({
                        "id": event["id"], "content": event["content"], "occurred_at": event["occurred_at"],
                        "type": "violet_daily_event",
                    })
                continue
            result.append({
                "id": event["id"], "content": event["content"], "occurred_at": event["occurred_at"],
                "type": "violet_life_event",
            })
        _, _, _, _, pace = self._warmth_profile(now_dt)
        picked = result[-2:]
        if len(picked) < 2 and daily_today:
            room = min(int(pace.get("max_daily_offers") or 1), 2 - len(picked))
            picked.extend(daily_today[-room:])
        return picked

    def _mentionable_upcoming_events(self, cooling_memory_ids: set, current: datetime | None = None) -> list[dict[str, Any]]:
        cfg = self.config.get("event_topics") or {}
        if not cfg.get("enabled", True):
            return []
        now = _ensure_tz(current) or parse_time(violetdb.now())
        horizon = now + timedelta(hours=float(cfg.get("lookahead_hours", 24)))
        fresh_after = now - timedelta(days=float(cfg.get("max_days_since_user_mention", 2)))
        latest_user_at = parse_iso(self._latest_user_message_at())
        user_awake_today = (
            latest_user_at is not None
            and latest_user_at.date() == now.date()
            and latest_user_at.hour >= 8
        )
        today_iso = now.date().isoformat()
        all_recent = [
            row for row in violetdb.list_recent_event_memories(kinds=["event", "background"], include_ended=True, limit=30)
            if row.get("status") == "active"
        ]
        result = []
        for m in violetdb.list_recent_event_memories(kinds=["event"], include_ended=False, limit=30):
            content = m.get("content") or ""
            raw_et = str(m.get("event_time") or "").strip()
            event_time = effective_event_deadline(m.get("event_time"), content)
            raised_by_user = parse_time(m.get("last_user_mention_at")) or parse_time(m.get("created_at"))
            if m.get("progress") != "planned" or not event_time or not (now < event_time <= horizon):
                continue
            if raw_et[:10] == today_iso and is_date_only(raw_et) and _PASSIVE_DAY_PLAN_RE.search(content):
                if user_awake_today or now.hour >= 13:
                    continue
                if any(
                    other["id"] != m["id"]
                    and (
                        str(other.get("event_time") or "").strip()[:10] == today_iso
                        or str(other.get("created_at") or "").strip()[:10] == today_iso
                    )
                    and raised_by_user < (parse_time(other.get("created_at")) or now) <= now
                    and _OUTING_EVENT_RE.search(other.get("content") or "")
                    for other in all_recent
                ):
                    continue
            if raised_by_user < fresh_after or m["id"] in cooling_memory_ids or m.get("status") != "active":
                continue
            if violetdb.list_topic_mentions(topic_key=memory_topic_key(m["id"]), sources=VIOLET_SOURCES,
                                            since=raised_by_user.isoformat(), limit=1):
                continue
            result.append({"id": m["id"], "content": content, "type": "upcoming_event",
                           "event_time": m["event_time"]})
        return result

    def _unanswered_proactive(self, current: datetime) -> list[dict[str, Any]]:
        from ai import context_cut
        last_user = context_cut.owner_floor(violetdb.get_latest_message_at(role="user"))
        last_user_at = parse_time(last_user) if last_user else None
        out = []
        for row in violetdb.fetch_all(
            "SELECT created_at FROM proactive_events WHERE status = 'sent' "
            "AND event_type NOT IN ('commitment_reminder', 'holiday_greeting') ORDER BY id DESC LIMIT 20"
        ):
            at = parse_time(row["created_at"]) if row["created_at"] else None
            if at is None or (last_user_at is not None and at <= last_user_at):
                continue
            elapsed = (current - at).total_seconds() / 3600
            out.append({"at": at.strftime("%H:%M"), "hours": round(elapsed, 1), "elapsed_hours": elapsed})
        return out[::-1]

    def _raised_unanswered(self, plans: list[dict[str, Any]]) -> dict[int, datetime]:
        from ai import context_cut
        from ai.daily_life import mentions_life
        from ai.life_store import LifeStore
        last_user = context_cut.owner_floor(violetdb.get_latest_message_at(role="user"))
        last_user_at = parse_time(last_user) if last_user else None
        raised: dict[int, datetime] = {}
        for row in violetdb.fetch_all(
            "SELECT created_at, sent_messages FROM proactive_events WHERE status = 'sent' "
            "AND event_type NOT IN ('commitment_reminder', 'holiday_greeting') ORDER BY id DESC LIMIT 20"
        ):
            at = parse_time(row["created_at"]) if row["created_at"] else None
            if at is None or (last_user_at is not None and at <= last_user_at):
                continue
            try:
                sent = json.loads(row["sent_messages"] or "[]")
            except (TypeError, ValueError):
                sent = []
            text = "\n".join(str(m.get("content") if isinstance(m, dict) else m) for m in sent if m)
            for plan in plans:
                if plan["id"] not in raised and mentions_life(text, plan["content"]):
                    raised[plan["id"]] = at
        if raised:
            contents = {p["id"]: p["content"] for p in plans}
            for event in LifeStore(violetdb).recent_happened(days=3):
                when = parse_time(event["occurred_at"])
                for pid, at in list(raised.items()):
                    if when > at and mentions_life(event["content"], contents[pid]):
                        del raised[pid]
        return raised

    def _recent_proactive(self, current: datetime) -> tuple[list[dict[str, Any]], str | None]:
        from ai import context_cut
        since = current - timedelta(days=3)
        cut = context_cut.owner_floor()
        if cut:
            since = max(since, parse_time(cut))
        recent = []
        for row in violetdb.fetch_all(
            "SELECT created_at, sent_messages FROM proactive_events WHERE status = 'sent' "
            "AND event_type NOT IN ('commitment_reminder', 'holiday_greeting') ORDER BY id DESC LIMIT 20"
        )[::-1]:
            if not row["created_at"] or parse_time(row["created_at"]) < since:
                continue
            try:
                sent = json.loads(row["sent_messages"] or "[]")
            except (TypeError, ValueError):
                sent = []
            text = "\n".join(str(m.get("content") if isinstance(m, dict) else m) for m in sent if m)
            if text:
                recent.append({"at": row["created_at"][5:16].replace("T", " "), "text": text,
                               "checkin": bool(CHECKIN_RE.search(text))})
        checkins = [r for r in recent if r["checkin"]]
        if not checkins:
            return recent, None
        example = checkins[-1]["text"].replace("\n", " ")[:40]
        return recent, (f"这几天你主动找对方 {len(recent)} 次，有 {len(checkins)} 次是用问近况收尾的（比如“{example}”）。"
                        "这次换个样子：只说你想说的那件事、一句想念或撒娇就好，不用再问对方怎么样。")

    # ------------------------------------------------------------------
    # Send handling & post-send tracking (derived directly from sent text)
    # ------------------------------------------------------------------
    @staticmethod
    def _clean_sent_messages(messages: list[Any]) -> list[Any]:
        from ai.channels.outbound import without_seal
        cleaned: list[Any] = []
        for m in messages or []:
            item = without_seal(m)
            if isinstance(item, dict):
                item = {k: v for k, v in item.items() if not str(k).startswith("_")}
            cleaned.append(item)
        return cleaned

    def _handle_pipeline_result(self, pipeline: dict[str, Any], event_context: dict[str, Any] | None = None,
                                kind: str | None = None) -> None:
        event_id = pipeline.get("event_id")
        chat_result = pipeline.get("chat")
        from ai import trace
        trace.step("主动联系", 方式=kind or "手动测试", 事件=event_id,
                   要发送=pipeline.get("should_send", True), 内容=trace.text((chat_result or {}).get("content")),
                   错误=pipeline.get("error"))
        if event_id is None or not chat_result or not pipeline.get("should_send", True):
            if kind is not None:
                self._apply_skip_backoff(now_china())
            return
        event_id = int(event_id)
        content = chat_result.get("content", "")
        from ai.channels.outbound import chat_payload
        payload = chat_payload(content if isinstance(content, str) else "", images=False)
        if not payload.get("should_send", False):
            violetdb.update_proactive_event(event_id, status="skipped", reason="ChatAgent decided not to send")
            if kind is not None:
                self._apply_skip_backoff(now_china())
            return
        if kind is not None:
            with self._lock:
                blocked = self._final_check(now_china(), event_context=event_context)
            if blocked:
                logger.info("[ProactiveScheduler] not sent, final check: %s", blocked)
                violetdb.update_proactive_event(event_id, status="skipped", reason=f"final check: {blocked}"[:500])
                return
        messages = payload.get("messages", [])
        try:
            report = self.send_messages(messages, event_id)
        except Exception as exc:
            logger.exception("proactive send crashed for event %s", event_id)
            violetdb.update_proactive_event(event_id, status="failed", reason=f"send error: {exc}"[:500])
            if kind is not None:
                self._apply_skip_backoff(now_china())
            return
        if report is None:
            clean_messages = self._clean_sent_messages(messages)
            violetdb.update_proactive_event(event_id, status="sent", sent_messages=clean_messages)
            self._after_proactive_sent(event_context, clean_messages, event_id)
            return
        sent = self._clean_sent_messages(report.get("sent_messages") or [])
        if sent:
            reason = None
            if report.get("failed_count") or report.get("cancelled_count"):
                reason = f"partially sent {len(sent)}/{len(messages)}: {report.get('error')}"[:500]
            violetdb.update_proactive_event(event_id, status="sent", sent_messages=sent, reason=reason)
            self._after_proactive_sent(event_context, sent, event_id)
        else:
            violetdb.update_proactive_event(event_id, status="failed", sent_messages=[],
                                            reason=f"send failed: {report.get('error')}"[:500])
            if kind is not None:
                self._apply_skip_backoff(now_china())

    def _after_proactive_sent(self, event_context: dict[str, Any] | None, sent: list[Any], event_id: int) -> None:
        try:
            sent_text = "\n".join(str(m.get("content") if isinstance(m, dict) else m) for m in sent if m)
            state = (event_context or {}).get("conversation_state") or {}

            # 1. Mark any offered life / daily events mentioned in the sent text as shared
            from ai.daily_life import mentions_life
            from ai.life_store import LifeStore
            store = LifeStore(violetdb)
            shared_life_ids: list[int] = []
            for ev in state.get("allowed_life_events") or []:
                eid = ev.get("id")
                if eid is not None and mentions_life(sent_text, ev.get("content") or ""):
                    shared_life_ids.append(int(eid))
            for eid in shared_life_ids:
                if store.event(eid):
                    store.mark_shared(eid)
                    violetdb.add_topic_mention(life_topic_key(eid), "violet_life", proactive_event_id=event_id)
            if shared_life_ids:
                violetdb.add_topic_mention(LIFE_TOPIC, "violet_life", proactive_event_id=event_id)

            # 2. Mark any offered upcoming user event mentioned in the sent text (one-shot wish)
            mentioned_mem_ids = [
                int(m["id"]) for m in state.get("allowed_memories") or []
                if m.get("type") == "upcoming_event" and m.get("id") is not None
                and touches_topic(sent_text, m.get("content") or "")
            ]
            self.tracker.record_eve_topic(
                (event_context or {}).get("summary_topic") or "proactive",
                mentioned_mem_ids,
                proactive_event_id=event_id,
            )

            # 3. Mark mentioned web findings & schedule moments
            offered_web_ids = [int(f["id"]) for f in state.get("allowed_web_findings") or [] if f.get("id") is not None]
            note_web_mentions(sent_text, used_finding_ids=offered_web_ids)
            offered_schedule = state.get("allowed_schedule_moments") or []
            if offered_schedule:
                from ai.schedule.awareness import record_mentions
                record_mentions(violetdb, offered_schedule, None, sent_text, event_id)
            offered_story = state.get("offered_story_beat")
            if isinstance(offered_story, dict) and offered_story.get("id") and offered_story.get("step_key"):
                if _story_beat_touched(
                    sent_text,
                    offered_story,
                    offered_life_events=state.get("allowed_life_events") or [],
                    shared_life_ids=shared_life_ids,
                ):
                    from ai.story_store import StoryStore
                    StoryStore(violetdb).mark_proactive_shared(int(offered_story["id"]), str(offered_story["step_key"]))
            if sent_text.strip():
                try:
                    from ai.story_recorder import record_proactive_turn
                    record_proactive_turn(violetdb, sent_text)
                except Exception:                            # noqa: BLE001
                    logger.debug("[ProactiveScheduler] story record_proactive_turn skipped", exc_info=True)

            self._set_next_proactive_at(self._backoff_next_time(now_china()))
        except Exception:
            logger.exception("could not record post-send tracking for event %s", event_id)

    # ------------------------------------------------------------------
    # Timetable awareness (VIOLET_SCHEDULE_ENABLED + VIOLET_SCHEDULE_PROACTIVE)
    # ------------------------------------------------------------------
    def _schedule(self):
        from ai.schedule import awareness
        if not awareness.enabled():
            return None
        from ai.schedule.store import ScheduleStore
        return awareness.Awareness(ScheduleStore(violetdb))

    def _schedule_gate(self, current: datetime):
        aware = self._schedule()
        if aware is None:
            return None
        gate = aware.gate(current)
        if gate.blocked:
            logger.info("[schedule-gate] %s until %s", gate.code, gate.until.strftime("%H:%M"))
        return gate

    def _postpone_past(self, gate) -> None:
        later = self._random_next_time(gate.until)
        current_next = self._get_next_proactive_at()
        if current_next is None or current_next < later:
            self._set_next_proactive_at(later)

    def _schedule_moments(self, current: datetime) -> list[dict[str, Any]]:
        aware = self._schedule()
        if aware is None:
            return []
        avoid = [item["value"] for item in self.profile.preferences.effective().get("avoid_topic", [])]
        from ai.context_engine import PLAN_ANSWERED_KINDS, USER_STATED_SOURCES
        stated = any(s.get("source") in USER_STATED_SOURCES for s in self.profile.situations.current(list(PLAN_ANSWERED_KINDS)))
        return aware.moments(
            current, violetdb, avoid_topics=avoid,
            unanswered=bool(self._unanswered_proactive(current)), user_stated_now=stated,
        )

    def _final_check(self, current: datetime, event_context: dict[str, Any] | None = None) -> str | None:
        current = _ensure_tz(current) or now_china()
        if self._in_quiet_hours(current):
            return "quiet hours"
        pref = self.profile.preferences.effective().get("proactive_chat") or {}
        if pref.get("origin") == "explicit" and pref.get("value") == "no":
            return "the user asked Violet not to start conversations"
        busy = self._busy_situation()
        if busy is not None:
            return f"the user said they are busy ({busy['value']})"
        sleeping = self._sleep_gate(current, postpone=True)
        if sleeping is not None:
            return sleeping
        gate = self._schedule_gate(current)
        if gate is not None and gate.blocked:
            self._postpone_past(gate)
            return gate.reason()
        has_priority: bool | None = None
        if isinstance(event_context, dict):
            state = event_context.get("conversation_state") or {}
            has_priority = bool(
                event_context.get("summary_topic") in ("story_beat", "upcoming_event")
                or state.get("offered_story_beat")
                or any(m.get("type") == "upcoming_event" for m in state.get("allowed_memories") or [])
            )
        limit = self._effective_daily_limit(current, has_priority_topic=has_priority)
        if self._today_sent_count(current) >= limit:
            return "daily proactive limit reached"
        return None

    # ------------------------------------------------------------------
    # Phone snapshot & wake moments
    # ------------------------------------------------------------------
    @staticmethod
    def _poll_phone_events() -> None:
        try:
            from ai import phone_events
            phone_events.poll(now_china())
        except Exception:                                   # noqa: BLE001
            logger.exception("[ProactiveScheduler] phone events unavailable")

    @staticmethod
    def _phone_moment(current: datetime) -> str | None:
        try:
            from ai import phone_events, phone_state
            if phone_state.effective_sensing_mode() == "silent_dnd":
                return None
            return phone_events.pending_moment(current) if phone_events.enabled() else None
        except Exception:                                   # noqa: BLE001
            return None

    @staticmethod
    def _add_phone(event_context: dict[str, Any]) -> None:
        try:
            from ai import phone_state
            text = phone_state.line("proactive")
        except Exception:                                   # noqa: BLE001
            logger.exception("[ProactiveScheduler] phone state unavailable")
            text = ""
        if text:
            event_context["phone_now"] = text

    # ------------------------------------------------------------------
    # Holiday greeting & explicit commitments
    # ------------------------------------------------------------------
    def _holiday_greeting(self, current: datetime) -> bool:
        from ai import holidays
        if not holidays.enabled() or self._in_quiet_hours(current):
            return False
        try:
            from ai.channels.context import current as current_channel
            channel = current_channel().channel
        except Exception:                                   # noqa: BLE001
            channel = "wechat"
        found, rel = holidays.today_for_channel(violetdb, current.date(), channel)
        if not found:
            return False
        key = "holiday_greeted:" + current.date().isoformat()
        state = violetdb.get_proactive_setting(key) or ""
        if state in ("sent", "chat") or state.startswith("gave_up"):
            return False
        last_user = parse_iso(self._latest_user_message_at())
        if last_user is not None and last_user.date() == current.date():
            violetdb.set_proactive_setting(key, "chat")
            return False
        pref = self.profile.preferences.effective().get("proactive_chat") or {}
        if pref.get("origin") == "explicit" and pref.get("value") == "no":
            return False
        if self._busy_situation() is not None:
            return False
        gate = self._schedule_gate(current)
        if gate is not None and gate.blocked:
            return False
        names = "、".join(h.name for h in found)
        hints = "；".join(f"{h.name}：{h.hint}" for h in found if h.hint)
        note = (f"【节日】今天是{names}。你们的关系：{rel.get('label') or '亲近'}。" + (hints + "。" if hints else "")
                + "现在主动给主人发节日祝福：用你平常的语气，真心、具体、短一点（一两条消息），像你自己想到的，"
                  "不要群发祝福语那种套话，也不要提“系统”“提醒”。")
        decision = {"action_type": "holiday_greeting", "reason": f"今天是{names}",
                    "chat_brief": {"topic": f"{names}的祝福", "must_say": []}}
        from ai.channels.outbound import chat_payload
        try:
            result = self.chat_agent.run("[holiday]", call_context={"is_proactive": True, "proactive_result": decision,
                                                                    "commitment": None, "proactive_note": note})
            payload = chat_payload(str(result.get("content") or ""), images=False)
        except Exception:                                   # noqa: BLE001
            logger.exception("[holiday] greeting could not be written")
            payload = {}
        attempts = int(state.split(":", 1)[1]) if state.startswith("tried:") else 0
        if not payload.get("should_send") or not payload.get("messages"):
            attempts += 1
            violetdb.set_proactive_setting(key, "gave_up" if attempts >= self.HOLIDAY_ATTEMPTS else f"tried:{attempts}")
            return False
        event_id = violetdb.add_proactive_event(event_type="holiday_greeting", status="planned", action_type="chat",
                                                reason=f"今天是{names}", decision=decision,
                                                metadata={"holidays": [h.key for h in found], "channel": channel})
        try:
            report = self.send_messages(payload["messages"], event_id)
        except Exception as exc:                            # noqa: BLE001
            logger.exception("[holiday] send crashed")
            report = {"sent_messages": [], "error": f"{exc.__class__.__name__}: {exc}"}
        if report is None:
            report = {"sent_messages": payload["messages"]}
        sent = [{k: v for k, v in m.items() if not str(k).startswith("_")} if isinstance(m, dict) else m
                for m in report.get("sent_messages") or []]
        if sent:
            violetdb.update_proactive_event(event_id, status="sent", sent_messages=sent)
            violetdb.set_proactive_setting(key, "sent")
            logger.info("[holiday] greeting sent for %s", names)
            return True
        attempts += 1
        violetdb.update_proactive_event(event_id, status="failed", reason=str(report.get("error") or "not sent")[:500])
        violetdb.set_proactive_setting(key, "gave_up" if attempts >= self.HOLIDAY_ATTEMPTS else f"tried:{attempts}")
        return False

    def _deliver_due_commitments(self, current: datetime) -> int:
        cfg = self.config.get("commitments") or {}
        if not cfg.get("enabled", True):
            return 0
        due = violetdb.list_due_commitments(current.isoformat())
        if not due:
            return 0
        delivered = 0
        for commitment in due:
            if not violetdb.claim_commitment(commitment["id"]):
                continue
            commitment = violetdb.get_commitment(commitment["id"])
            event_id = violetdb.add_proactive_event(
                event_type="commitment_reminder",
                status="planned",
                action_type="chat",
                reason=f"commitment #{commitment['id']} due",
                decision={"commitment_id": commitment["id"], "content": commitment["content"]},
                metadata={"commitment": commitment},
                scheduled_at=commitment["due_at"],
            )
            result = run_commitment_pipeline(commitment, self.chat_agent)
            try:
                report = self.send_messages(result["messages"], event_id)
            except Exception as exc:
                logger.exception("[commitments] send crashed for #%s", commitment["id"])
                report = {"sent_messages": [], "error": f"{exc.__class__.__name__}: {exc}"}
            if report is None:
                report = {"sent_messages": result["messages"]}
            sent = self._clean_sent_messages(report.get("sent_messages") or [])
            if sent:
                violetdb.update_commitment(commitment["id"], status="sent", delivered_at=violetdb.now(),
                                           proactive_event_id=event_id, last_error=result.get("error"))
                violetdb.update_proactive_event(event_id, status="sent", sent_messages=sent,
                                                reason="fallback template used" if result.get("used_fallback") else None)
                self.tracker.record_eve_topic(f"commitment:{commitment['id']}", (), proactive_event_id=event_id,
                                              source="violet_commitment")
                delivered += 1
                continue
            error = str(report.get("error") or "not sent")[:500]
            max_attempts = int(cfg.get("max_attempts", 3))
            if commitment["attempts"] >= max_attempts:
                violetdb.update_commitment(commitment["id"], status="failed", proactive_event_id=event_id, last_error=error)
            else:
                retry_at = (current + timedelta(minutes=float(cfg.get("retry_minutes", 5)))).isoformat()
                violetdb.update_commitment(commitment["id"], status="pending", next_attempt_at=retry_at,
                                           proactive_event_id=event_id, last_error=error)
            violetdb.update_proactive_event(event_id, status="failed", sent_messages=[], reason=error)
        return delivered
