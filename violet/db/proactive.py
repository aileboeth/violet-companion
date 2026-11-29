"""VioletDatabase proactive operations."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional


class ProactiveStoreMixin:
    def create_task_session(
        self,
        task_name: str,
        task_description: str,
        task_info: dict[str, Any] | None = None,
        status: str = "pending_info",
        last_question: str | None = None,
        last_message_at: str | None = None,
    ) -> int:
        if status not in self.VALID_TASK_STATUSES:
            raise ValueError(f"Invalid task status: {status}")
        now = self.now()
        cursor = self.execute(
            """
            INSERT INTO task_sessions
            (status, task_name, task_description, task_info, last_question, created_at, updated_at, last_message_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                status,
                task_name,
                task_description,
                self.to_json(task_info or {}),
                last_question,
                now,
                now,
                last_message_at or now,
            ),
        )
        return int(cursor.lastrowid)


    def get_task_session(self, task_id: int) -> dict[str, Any] | None:
        row = self.fetch_one("SELECT * FROM task_sessions WHERE id = ?", (task_id,))
        return self._decode_task_row(row)


    def get_active_task_session(self) -> dict[str, Any] | None:
        placeholders = ", ".join("?" for _ in self.ACTIVE_TASK_STATUSES)
        row = self.fetch_one(
            f"""
            SELECT * FROM task_sessions
            WHERE status IN ({placeholders})
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
            """,
            tuple(self.ACTIVE_TASK_STATUSES),
        )
        return self._decode_task_row(row)


    def list_active_task_sessions(self, limit: int = 10) -> list[dict[str, Any]]:
        placeholders = ", ".join("?" for _ in self.ACTIVE_TASK_STATUSES)
        rows = self.fetch_all(
            f"""
            SELECT * FROM task_sessions
            WHERE status IN ({placeholders})
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            (*tuple(self.ACTIVE_TASK_STATUSES), limit),
        )
        return [self._decode_task_row(row) for row in rows]


    def list_task_sessions(
        self,
        status: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        if status:
            rows = self.fetch_all(
                """
                SELECT * FROM task_sessions
                WHERE status = ?
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (status, limit),
            )
        else:
            rows = self.fetch_all(
                """
                SELECT * FROM task_sessions
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            )
        return [self._decode_task_row(row) for row in rows]


    def update_task_session(
        self,
        task_id: int,
        status: str | None = None,
        task_info: dict[str, Any] | None = None,
        last_question: str | None = None,
        result: dict[str, Any] | None = None,
        error_message: str | None = None,
        touch_last_message: bool = True,
    ) -> None:
        current = self.get_task_session(task_id)
        if not current:
            raise ValueError(f"Task session not found: {task_id}")

        next_status = status or current["status"]
        if next_status not in self.VALID_TASK_STATUSES:
            raise ValueError(f"Invalid task status: {next_status}")
        now = self.now()
        completed_at = now if next_status in {"completed", "failed", "cancelled"} else current.get("completed_at")

        self.execute(
            """
            UPDATE task_sessions
            SET status = ?,
                task_info = ?,
                last_question = ?,
                result = ?,
                error_message = ?,
                updated_at = ?,
                last_message_at = ?,
                completed_at = ?
            WHERE id = ?
            """,
            (
                next_status,
                self.to_json(task_info if task_info is not None else current.get("task_info", {})),
                last_question if last_question is not None else current.get("last_question"),
                self.to_json(result) if result is not None else self.to_json(current.get("result")),
                error_message if error_message is not None else current.get("error_message"),
                now,
                now if touch_last_message else current.get("last_message_at"),
                completed_at,
                task_id,
            ),
        )


    def update_task_info(
        self,
        task_id: int,
        task_info: dict[str, Any],
        merge: bool = True,
    ) -> dict[str, Any]:
        current = self.get_task_session(task_id)
        if not current:
            raise ValueError(f"Task session not found: {task_id}")

        next_state = (
            self.merge_dict(current.get("task_info", {}), task_info)
            if merge
            else task_info
        )
        self.update_task_session(task_id=task_id, task_info=next_state)
        return next_state


    def replace_task_info(self, task_id: int, task_info: dict[str, Any]) -> dict[str, Any]:
        return self.update_task_info(task_id=task_id, task_info=task_info, merge=False)


    def update_task_state(self, task_id: int, task_state: dict[str, Any], merge: bool = True) -> dict[str, Any]:
        """Backward-compatible alias for update_task_info."""
        return self.update_task_info(task_id=task_id, task_info=task_state, merge=merge)


    def replace_task_state(self, task_id: int, task_state: dict[str, Any]) -> dict[str, Any]:
        """Backward-compatible alias for replace_task_info."""
        return self.replace_task_info(task_id=task_id, task_info=task_state)


    def change_task_status(self, task_id: int, status: str) -> None:
        self.update_task_session(task_id=task_id, status=status)


    def complete_task_session(self, task_id: int, result: dict[str, Any] | None = None) -> None:
        self.update_task_session(task_id=task_id, status="completed", result=result)


    def fail_task_session(self, task_id: int, error_message: str | None = None, result: dict[str, Any] | None = None) -> None:
        self.update_task_session(task_id=task_id, status="failed", error_message=error_message, result=result)


    def cancel_task_session(self, task_id: int, reason: str | None = None) -> None:
        self.update_task_session(task_id=task_id, status="cancelled", error_message=reason)


    def delete_task_session(self, task_id: int) -> None:
        self.execute("DELETE FROM task_sessions WHERE id = ?", (task_id,))


    def add_proactive_event(
        self,
        event_type: str,
        status: str = "planned",
        action_type: str = "none",
        reason: str | None = None,
        decision: dict[str, Any] | None = None,
        task_id: int | None = None,
        sent_messages: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
        scheduled_at: str | None = None,
    ) -> int:
        now = self.now()
        cursor = self.execute(
            """
            INSERT INTO proactive_events
            (event_type, status, action_type, reason, decision, task_id, sent_messages, metadata, scheduled_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_type,
                status,
                action_type,
                reason,
                self.to_json(decision),
                task_id,
                self.to_json(sent_messages or []),
                self.to_json(metadata or {}),
                scheduled_at,
                now,
                now,
            ),
        )
        return int(cursor.lastrowid)


    def update_proactive_event(
        self,
        event_id: int,
        status: str | None = None,
        action_type: str | None = None,
        reason: str | None = None,
        decision: dict[str, Any] | None = None,
        task_id: int | None = None,
        sent_messages: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        current = self.get_proactive_event(event_id)
        if not current:
            raise ValueError(f"Proactive event not found: {event_id}")
        self.execute(
            """
            UPDATE proactive_events
            SET status = ?, action_type = ?, reason = ?, decision = ?, task_id = ?,
                sent_messages = ?, metadata = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                status or current["status"],
                action_type or current["action_type"],
                reason if reason is not None else current.get("reason"),
                self.to_json(decision) if decision is not None else self.to_json(current.get("decision")),
                task_id if task_id is not None else current.get("task_id"),
                self.to_json(sent_messages) if sent_messages is not None else self.to_json(current.get("sent_messages", [])),
                self.to_json(metadata) if metadata is not None else self.to_json(current.get("metadata", {})),
                self.now(),
                event_id,
            ),
        )
        return self.get_proactive_event(event_id)


    def _decode_proactive_event_row(self, row: dict[str, Any] | None) -> dict[str, Any] | None:
        if not row:
            return None
        row["decision"] = self.from_json(row.get("decision"), default=None)
        row["sent_messages"] = self.from_json(row.get("sent_messages"), default=[])
        row["metadata"] = self.from_json(row.get("metadata"), default={})
        return row


    def get_proactive_event(self, event_id: int) -> dict[str, Any] | None:
        row = self.fetch_one("SELECT * FROM proactive_events WHERE id = ?", (event_id,))
        return self._decode_proactive_event_row(row)


    def list_proactive_events(
        self,
        event_type: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.fetch_all(
            f"""
            SELECT * FROM proactive_events
            {where}
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (*params, limit),
        )
        return [self._decode_proactive_event_row(row) for row in rows]


    def set_proactive_setting(self, key: str, value: Any) -> None:
        now = self.now()
        self.execute(
            """
            INSERT INTO proactive_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, self.to_json(value), now),
        )


    def get_proactive_setting(self, key: str, default: Any = None) -> Any:
        row = self.fetch_one("SELECT value FROM proactive_settings WHERE key = ?", (key,))
        if not row:
            return default
        return self.from_json(row.get("value"), default=default)


    def get_latest_message_at(self, role: str | None = None, since: str | None = None) -> str | None:
        clauses, params = [], []
        if role:
            clauses.append("role = ?")
            params.append(role)
        if since:
            clauses.append("created_at >= ?")
            params.append(since)
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        row = self.fetch_one(f"SELECT created_at FROM messages {where}ORDER BY created_at DESC, id DESC LIMIT 1", params)
        return row.get("created_at") if row else None


    def count_proactive_events_since(
        self,
        start_at: str,
        status: str | None = None,
        action_type: str | None = None,
        task_name: str | None = None,
        exclude_event_types: Iterable[str] | None = None,
    ) -> int:
        clauses = ["created_at >= ?"]
        params: list[Any] = [start_at]
        for event_type in exclude_event_types or ():
            clauses.append("event_type != ?")
            params.append(event_type)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if action_type:
            clauses.append("action_type = ?")
            params.append(action_type)
        if task_name:
            clauses.append("json_extract(decision, '$.task.name') = ?")
            params.append(task_name)
        row = self.fetch_one(
            f"SELECT COUNT(*) AS count FROM proactive_events WHERE {' AND '.join(clauses)}",
            params,
        )
        return int(row.get("count", 0)) if row else 0


    def get_latest_proactive_event_at(self, status: str | None = None, since: str | None = None) -> str | None:
        clauses, params = [], []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if since:
            clauses.append("updated_at >= ?")
            params.append(since)
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        row = self.fetch_one(
            f"SELECT updated_at FROM proactive_events {where}ORDER BY updated_at DESC, id DESC LIMIT 1",
            params,
        )
        return row.get("updated_at") if row else None


    @classmethod
    def _normalize_commitment_content(cls, text: str) -> str:
        norm = cls.normalize_text(text)
        return norm.rstrip("！!。.?？~～,，;；…·、 ")


    def add_commitment(
        self,
        content: str,
        due_at: str,
        kind: str = "reminder",
        evidence: str | None = None,
        source_turn_id: str | None = None,
        created_by: str = "user",
    ) -> dict[str, Any]:
        """Create a pending commitment; idempotent per active (source_turn_id, content, due_at)."""
        from ai.memory_model import parse_time
        content = (content or "").strip()
        norm_content = self._normalize_commitment_content(content)
        due_dt = parse_time(due_at)

        def _same_due(other_due: str | None) -> bool:
            if other_due == due_at:
                return True
            if due_dt is not None and other_due:
                other_dt = parse_time(other_due)
                if other_dt is not None and other_dt == due_dt:
                    return True
            return False

        if source_turn_id:
            for row in self.fetch_all(
                "SELECT * FROM commitments WHERE source_turn_id = ? AND status IN ('pending', 'sending')",
                (source_turn_id,),
            ):
                if self._normalize_commitment_content(row["content"]) == norm_content and _same_due(row.get("due_at")):
                    return {"action": "already_saved", "commitment": row}
        for row in self.fetch_all("SELECT * FROM commitments WHERE status IN ('pending', 'sending')"):
            if self._normalize_commitment_content(row["content"]) == norm_content and _same_due(row.get("due_at")):
                return {"action": "duplicate", "commitment": row}
        now = self.now()
        cursor = self.execute(
            """
            INSERT INTO commitments
            (kind, content, due_at, status, evidence, source_turn_id, created_by, next_attempt_at, created_at, updated_at)
            VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)
            """,
            (kind, content, due_at, evidence, source_turn_id, created_by, due_at, now, now),
        )
        return {"action": "created", "commitment": self.get_commitment(int(cursor.lastrowid))}


    def get_commitment(self, commitment_id: int) -> dict[str, Any] | None:
        return self.fetch_one("SELECT * FROM commitments WHERE id = ?", (commitment_id,))


    def list_commitments(self, statuses: Iterable[str] | None = None, limit: int = 50) -> list[dict[str, Any]]:
        statuses = list(statuses or [])
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            return self.fetch_all(
                f"SELECT * FROM commitments WHERE status IN ({placeholders}) ORDER BY due_at ASC, id ASC LIMIT ?",
                (*statuses, limit),
            )
        return self.fetch_all("SELECT * FROM commitments ORDER BY due_at DESC, id DESC LIMIT ?", (limit,))


    def list_due_commitments(self, now: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        from ai.memory_model import parse_time
        now_dt = parse_time(now or self.now())
        due = []
        for row in self.list_commitments(["pending"], limit=200):
            due_at = parse_time(row["due_at"])
            next_at = parse_time(row.get("next_attempt_at")) or due_at
            if due_at and due_at <= now_dt and (next_at is None or next_at <= now_dt):
                due.append(row)
        return due[:limit]


    def claim_commitment(self, commitment_id: int) -> bool:
        """pending -> sending, atomically. Returns False if someone else claimed it."""
        cursor = self.execute(
            "UPDATE commitments SET status = 'sending', attempts = attempts + 1, updated_at = ? WHERE id = ? AND status = 'pending'",
            (self.now(), commitment_id),
        )
        return cursor.rowcount == 1


    def update_commitment(self, commitment_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {"status", "next_attempt_at", "last_error", "proactive_event_id", "delivered_at", "due_at", "content"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unknown commitment fields: {unknown}")
        if "status" in fields and fields["status"] not in self.COMMITMENT_STATUSES:
            raise ValueError(f"Invalid commitment status: {fields['status']}")
        if not fields:
            return self.get_commitment(commitment_id)
        sets = [f"{k} = ?" for k in fields] + ["updated_at = ?"]
        self.execute(
            f"UPDATE commitments SET {', '.join(sets)} WHERE id = ?",
            (*fields.values(), self.now(), commitment_id),
        )
        return self.get_commitment(commitment_id)


    def add_topic_mention(
        self,
        topic_key: str,
        source: str,
        memory_id: int | None = None,
        proactive_event_id: int | None = None,
        user_engaged: int | None = None,
        created_at: str | None = None,
    ) -> int:
        cursor = self.execute(
            """
            INSERT INTO topic_mentions (topic_key, memory_id, source, proactive_event_id, user_engaged, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (topic_key, memory_id, source, proactive_event_id, user_engaged, created_at or self.now()),
        )
        return int(cursor.lastrowid)


    def list_topic_mentions(
        self,
        topic_key: str | None = None,
        memory_id: int | None = None,
        sources: Iterable[str] | None = None,
        since: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses, params = [], []
        if topic_key is not None:
            clauses.append("topic_key = ?")
            params.append(topic_key)
        if memory_id is not None:
            clauses.append("memory_id = ?")
            params.append(memory_id)
        sources = list(sources or [])
        if sources:
            clauses.append(f"source IN ({', '.join('?' for _ in sources)})")
            params.extend(sources)
        if since:
            clauses.append("created_at > ?")
            params.append(since)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return self.fetch_all(
            f"SELECT * FROM topic_mentions {where} ORDER BY created_at DESC, id DESC LIMIT ?",
            (*params, limit),
        )


    def set_topic_engagement(self, mention_ids: Iterable[int], engaged: bool) -> None:
        ids = [int(i) for i in mention_ids]
        if not ids:
            return
        placeholders = ", ".join("?" for _ in ids)
        self.execute(
            f"UPDATE topic_mentions SET user_engaged = ?, evaluated_at = ? WHERE id IN ({placeholders})",
            (1 if engaged else 0, self.now(), *ids),
        )


    def add_memory_job(self, turn_id: str, user_message: str, user_message_id: int | None,
                       status: str = "waiting_reply") -> int | None:
        if status not in self.MEMORY_JOB_STATUSES:
            raise ValueError(f"Invalid memory job status: {status}")
        now = self.now()
        cursor = self.execute(
            """
            INSERT OR IGNORE INTO memory_jobs (turn_id, user_message, user_message_id, status, next_attempt_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (turn_id, user_message, user_message_id, status, now, now, now),
        )
        return int(cursor.lastrowid) if cursor.rowcount else None


    def get_memory_job(self, job_id: int) -> dict[str, Any] | None:
        return self.fetch_one("SELECT * FROM memory_jobs WHERE id = ?", (job_id,))


    def get_memory_job_by_turn(self, turn_id: str) -> dict[str, Any] | None:
        return self.fetch_one("SELECT * FROM memory_jobs WHERE turn_id = ?", (turn_id,))


    def update_memory_job(self, job_id: int, **fields: Any) -> None:
        allowed = {"status", "assistant_reply", "attempts", "next_attempt_at", "last_error", "finished_at", "progress"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unknown memory job fields: {unknown}")
        if "status" in fields and fields["status"] not in self.MEMORY_JOB_STATUSES:
            raise ValueError(f"Invalid memory job status: {fields['status']}")
        sets = [f"{k} = ?" for k in fields] + ["updated_at = ?"]
        self.execute(f"UPDATE memory_jobs SET {', '.join(sets)} WHERE id = ?", (*fields.values(), self.now(), job_id))


    def claim_next_memory_job(self) -> dict[str, Any] | None:
        """Atomically move the oldest runnable pending job to 'running'."""
        from ai.memory_model import parse_time
        now = self.now()
        now_dt = parse_time(now)
        now_iso = now_dt.isoformat() if now_dt is not None else now
        with self._lock:
            rows = self.fetch_all(
                "SELECT * FROM memory_jobs WHERE status = 'pending' "
                "AND (next_attempt_at IS NULL OR next_attempt_at = '' OR replace(next_attempt_at, ' ', 'T') <= ?) "
                "ORDER BY id ASC LIMIT 50",
                (now_iso,),
            )
            for row in rows:
                next_at = parse_time(row.get("next_attempt_at"))
                if next_at and now_dt and next_at > now_dt:
                    continue
                cursor = self.execute(
                    "UPDATE memory_jobs SET status = 'running', attempts = attempts + 1, updated_at = ? WHERE id = ? AND status = 'pending'",
                    (now, row["id"]),
                )
                if cursor.rowcount == 1:
                    return self.get_memory_job(row["id"])
        return None


    def list_memory_jobs(self, statuses: Iterable[str] | None = None, limit: int = 100) -> list[dict[str, Any]]:
        statuses = list(statuses or [])
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            return self.fetch_all(f"SELECT * FROM memory_jobs WHERE status IN ({placeholders}) ORDER BY id LIMIT ?", (*statuses, limit))
        return self.fetch_all("SELECT * FROM memory_jobs ORDER BY id DESC LIMIT ?", (limit,))


    def count_memory_jobs_by_status(self) -> dict[str, int]:
        rows = self.fetch_all("SELECT status, COUNT(*) AS count FROM memory_jobs GROUP BY status")
        return {row["status"]: int(row["count"]) for row in rows}

