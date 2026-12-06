"""Unified daily life & interactive story scheduler.

One lightweight daemon thread in the main process:
  * Materializes today's daily life events (ai/daily_life.py) per persona scope (zero LLM).
  * Ticks StoryDirector (ai/story_director.py) when story mode is enabled.
  * Never sends messages directly: daily events and story beats reach the user only
    through normal chat context or proactive candidates.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any, Callable

from ai.settings import env_bool, env_float, now_local

logger = logging.getLogger("violet.life")

PAUSED_KEY = "engine_paused"


class LifeControl:
    """Mode and pause switch stored in life_settings."""

    def __init__(self, db):
        self.db = db

    def _get(self, key: str) -> str | None:
        row = self.db.fetch_one("SELECT value FROM life_settings WHERE key = ?", (key,))
        return row["value"] if row else None

    def _set(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO life_settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, value, self.db.now()),
        )

    def configured(self) -> bool:
        try:
            from ai.persona import life_config
            enabled = bool(life_config().get("enabled", True))
        except Exception:
            logger.exception("[life] life_config.json unavailable")
            return False
        return enabled and env_bool("VIOLET_LIFE_ENGINE", True)

    def mode(self) -> str:
        if not self.configured():
            return "off"
        return "paused" if self._get(PAUSED_KEY) == "1" else "on"

    def set_paused(self, paused: bool, actor: str = "dashboard", reason: str | None = None) -> str:
        self._set(PAUSED_KEY, "1" if paused else "0")
        return self.mode()

    def status(self) -> dict[str, Any]:
        return {"mode": self.mode(), "last_run": None}


class LifeScheduler:
    def __init__(
        self,
        db,
        clock: Callable[[], datetime] = now_local,
        interval_seconds: float | None = None,
    ):
        self.db = db
        self.clock = clock
        self.control = LifeControl(db)
        self.interval = interval_seconds if interval_seconds is not None else env_float("VIOLET_LIFE_CHECK_INTERVAL_SECONDS", 600)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    _QUIET_STORY_OUTCOMES = frozenset({
        "off", "waiting", "cooldown", "too_few_turns", "too_early",
        "waiting_user_at_climax", "waiting_user_engagement", "already_active",
        "climax_in_progress", "busy",
    })

    def _tick_daily(self, scope: str) -> dict[str, Any]:
        try:
            from ai.daily_life import DailyLife
            from ai.persona import PersonaCore
            core = PersonaCore.load()
            if getattr(core, "is_ai", False):
                return {"outcome": "ai_persona"}
            created = DailyLife(self.db).ensure_today(self.clock())
            return {"outcome": "daily_ok", "created": len(created or [])}
        except Exception as exc:                              # noqa: BLE001
            logger.exception("[life] daily tick failed (%s)", scope)
            return {"outcome": "error", "error": f"{exc.__class__.__name__}: {exc}"}

    def _tick_story(self, scope: str) -> str | None:
        from ai.story_store import story_lock
        lock = story_lock(self.db)
        if not lock.acquire(blocking=False):
            logger.debug("[story] %s: tick skipped (story lock busy)", scope)
            return None
        try:
            from ai.story_director import StoryDirector
            story_out = StoryDirector(self.db).tick(self.clock())
            outcome = story_out.get("outcome")
            if outcome and outcome not in self._QUIET_STORY_OUTCOMES:
                logger.info("[story] %s: %s", scope, outcome)
                return str(outcome)
        except Exception:                                     # noqa: BLE001
            logger.debug("[story] tick failed (%s)", scope, exc_info=True)
        finally:
            lock.release()
        return None

    def tick(self) -> dict[str, Any]:
        from ai import memory_scope
        from ai.story_store import configured_mode as story_configured_mode

        mode = self.control.mode()
        story_on = story_configured_mode() != "off"
        if mode != "on" and not story_on:
            return {"outcome": mode}

        result: dict[str, Any] = {"outcome": mode}
        for scope in memory_scope.all_scopes():
            with memory_scope.run_as(scope):
                one: dict[str, Any] = self._tick_daily(scope) if mode == "on" else {"outcome": mode}
                if story_on:
                    story_outcome = self._tick_story(scope)
                    if story_outcome:
                        one = {**one, "story": story_outcome}
            if scope == memory_scope.MAIN:
                result = one
            else:
                result.setdefault("personas", {})[scope] = one.get("outcome")
        return result

    def start(self) -> bool:
        from ai.story_store import configured_mode as story_configured_mode
        if self.control.mode() == "off" and story_configured_mode() == "off":
            logger.info("[life] daily life and story engine are both off")
            return False
        if self._thread and self._thread.is_alive():
            return True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="violet-life", daemon=True)
        self._thread.start()
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(max(5.0, self.interval))

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)
