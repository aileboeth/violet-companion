"""Persistence for Violet's daily life events and consistency flags.

Only 'happened' rows in life_events (is_virtual=1) may be cited as Violet's own day.
Events are idempotent by uid (so restarts or repeated context builds never duplicate them).
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, Iterable

from ai.memory_model import parse_time

EVENT_TRANSITIONS = {"happened": {"retracted"}}


class TransitionError(ValueError):
    pass


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


class LifeStore:
    def __init__(self, db):
        self.db = db

    # -- consistency flags ----------------------------------------------------------
    def flag(self, entity: str, entity_ref: str | None, check_name: str, detail: str) -> int:
        cursor = self.db.execute(
            "INSERT INTO consistency_flags (entity, entity_ref, check_name, detail, status, created_at) "
            "VALUES (?, ?, ?, ?, 'open', ?)",
            (entity, entity_ref, check_name, detail[:500], self.db.now()),
        )
        return int(cursor.lastrowid)

    def flags(self, status: str | None = "open") -> list[dict[str, Any]]:
        if status:
            return self.db.fetch_all("SELECT * FROM consistency_flags WHERE status = ? ORDER BY id", (status,))
        return self.db.fetch_all("SELECT * FROM consistency_flags ORDER BY id")

    def resolve_flag(self, flag_id: int) -> None:
        self.db.execute(
            "UPDATE consistency_flags SET status = 'resolved', resolved_at = ? WHERE id = ?",
            (self.db.now(), flag_id),
        )

    # -- daily life events ----------------------------------------------------------
    def event(self, event_id: int | None) -> dict[str, Any] | None:
        if event_id is None:
            return None
        return self.db.fetch_one("SELECT * FROM life_events WHERE id = ?", (event_id,))

    def event_by_uid(self, uid: str) -> dict[str, Any] | None:
        return self.db.fetch_one("SELECT * FROM life_events WHERE uid = ?", (uid,))

    def events(
        self,
        statuses: Iterable[str] | None = ("happened",),
        thread_id: int | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses, params = [], []
        statuses = list(statuses or [])
        if statuses:
            clauses.append(f"status IN ({', '.join('?' for _ in statuses)})")
            params.extend(statuses)
        if thread_id is not None:
            clauses.append("thread_id = ?")
            params.append(thread_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.db.fetch_all(
            f"SELECT * FROM life_events {where} ORDER BY occurred_at, id LIMIT ?",
            (*params, limit),
        )
        if since:
            rows = [r for r in rows if parse_time(r["occurred_at"]) >= parse_time(since)]
        if until:
            rows = [r for r in rows if parse_time(r["occurred_at"]) <= parse_time(until)]
        return rows

    def insert_event(
        self,
        *,
        uid: str,
        thread_id: int | None = None,
        plan_id: int | None = None,
        event_type: str,
        content: str,
        occurred_at: str,
        duration_minutes: int,
        source: str,
        source_detail: Any = None,
        related_event_id: int | None = None,
        planned_at: str | None = None,
        actor: str = "life_daily",
    ) -> int | None:
        """Insert a validated event. Returns None if this uid already exists (idempotent)."""
        now = self.db.now()
        cursor = self.db.execute(
            """
            INSERT OR IGNORE INTO life_events (uid, thread_id, plan_id, event_type, content, planned_at, occurred_at,
                duration_minutes, status, source, source_detail, related_event_id, is_virtual, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'happened', ?, ?, ?, 1, ?, ?)
            """,
            (
                uid, thread_id, plan_id, event_type, content, planned_at, occurred_at, duration_minutes, source,
                _dumps(source_detail) if source_detail is not None else None, related_event_id, now, now,
            ),
        )
        if cursor.rowcount == 0:
            return None
        return int(cursor.lastrowid)

    def correct_event(self, event_id: int, content: str, reason: str, actor: str = "dashboard") -> dict[str, Any]:
        event = self.event(event_id)
        if not event or event["status"] != "happened":
            raise TransitionError("only happened events can be corrected")
        self.db.execute(
            "UPDATE life_events SET content = ?, updated_at = ? WHERE id = ?",
            (content, self.db.now(), event_id),
        )
        return self.event(event_id)

    def retract_event(self, event_id: int, reason: str, actor: str = "dashboard") -> dict[str, Any]:
        event = self.event(event_id)
        if not event or "retracted" not in EVENT_TRANSITIONS.get(event["status"], set()):
            raise TransitionError("only happened events can be retracted")
        self.db.execute(
            "UPDATE life_events SET status = 'retracted', updated_at = ? WHERE id = ?",
            (self.db.now(), event_id),
        )
        return self.event(event_id)

    def mark_shared(self, event_id: int) -> None:
        self.db.execute(
            "UPDATE life_events SET share_count = share_count + 1, shared_with_user_at = ?, updated_at = ? "
            "WHERE id = ?",
            (self.db.now(), self.db.now(), event_id),
        )

    def recent_happened(self, days: float, now: str | None = None) -> list[dict[str, Any]]:
        now_dt = parse_time(now or self.db.now())
        return [
            e for e in self.events(("happened",), since=(now_dt - timedelta(days=days)).isoformat())
            if parse_time(e["occurred_at"]) <= now_dt
        ]
