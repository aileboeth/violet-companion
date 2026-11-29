"""Tests & shared helpers for Violet's unified daily life + story scheduler."""

from __future__ import annotations

from datetime import datetime, timedelta


def tz():
    from ai.settings import local_timezone
    return local_timezone()


def day(offset_days: int, hour: int = 22) -> datetime:
    base = datetime.now(tz()).replace(hour=hour, minute=0, second=0, microsecond=0)
    return base + timedelta(days=offset_days)


def happened(store, content, hours_ago=20, thread=None, plan_id=None, uid=None):
    occurred = datetime.fromisoformat(store.db.now()) - timedelta(hours=hours_ago)
    return store.insert_event(
        uid=uid or f"t:{content}:{hours_ago}",
        thread_id=thread,
        plan_id=plan_id,
        event_type="daily",
        content=content,
        occurred_at=occurred.isoformat(),
        duration_minutes=60,
        source="life_daily",
    )


def new_thread(store, title="读《边城》", item="边城", days_ago=5, key=None):
    """Legacy test helper retained as no-op after life_threads removal."""
    return None


def system_text(call):
    return "\n".join(m.get("content") or "" for m in call["messages"] if m["role"] in ("system", "user"))


def test_unified_life_scheduler_materializes_daily_life_without_life_engine_runs(violetdb, monkeypatch):
    from ai.life_scheduler import LifeScheduler
    from ai.life_store import LifeStore

    monkeypatch.setenv("VIOLET_LIFE_ENGINE", "1")
    monkeypatch.setenv("VIOLET_STORY_MODE", "off")
    sched = LifeScheduler(violetdb, clock=lambda: day(0, hour=21))
    res = sched.tick()
    assert res["outcome"] == "daily_ok"
    assert violetdb.fetch_all("SELECT * FROM life_engine_runs") == []
    assert violetdb.fetch_all("SELECT * FROM life_threads") == []
    assert violetdb.fetch_all("SELECT * FROM life_plans") == []
    assert isinstance(LifeStore(violetdb).events(), list)
