"""VioletDatabase messages operations."""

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


class MessageStoreMixin:
    def _monotonic_message_ts(self, created_at: str | None) -> str:
        """Clamp ``created_at`` so it is never earlier than the latest already-persisted message timestamp."""
        ts = created_at or self.now()
        latest = self.fetch_one("SELECT MAX(created_at) AS latest FROM messages")
        latest_ts = (latest or {}).get("latest")
        if latest_ts:
            from ai.memory_model import parse_time
            c_dt, l_dt = parse_time(ts), parse_time(latest_ts)
            if c_dt is not None and l_dt is not None:
                if c_dt < l_dt:
                    return str(latest_ts)
            elif str(ts) < str(latest_ts):
                return str(latest_ts)
        return ts


    def add_message(
        self,
        role: str,
        direction: str,
        message_type: str,
        content: str | None = None,
        media_id: str | None = None,
        created_at: str | None = None,
        channel: str | None = None,
        peer_id: str | None = None,
        monotonic: bool = False,
    ) -> int:
        if role not in self.VALID_ROLES:
            raise ValueError(f"Invalid role: {role}")
        if direction not in self.VALID_DIRECTIONS:
            raise ValueError(f"Invalid direction: {direction}")
        if message_type not in self.VALID_MESSAGE_TYPES:
            raise ValueError(f"Invalid message_type: {message_type}")

        ts = self._monotonic_message_ts(created_at) if monotonic else (created_at or self.now())
        cursor = self.execute(
            """
            INSERT INTO messages
            (role, direction, message_type, content, media_id, created_at, channel, peer_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (role, direction, message_type, content, media_id, ts, channel, peer_id or None),
        )
        return int(cursor.lastrowid)


    def add_user_message(
        self,
        message_type: str,
        content: str | None = None,
        media_id: str | None = None,
        created_at: str | None = None,
        channel: str | None = None,
        peer_id: str | None = None,
        monotonic: bool = False,
    ) -> int:
        return self.add_message(
            role="user",
            direction="incoming",
            message_type=message_type,
            content=content,
            media_id=media_id,
            created_at=created_at,
            channel=channel,
            peer_id=peer_id,
            monotonic=monotonic,
        )


    def add_assistant_message(
        self,
        message_type: str,
        content: str | None = None,
        media_id: str | None = None,
        created_at: str | None = None,
        channel: str | None = None,
        peer_id: str | None = None,
    ) -> int:
        return self.add_message(
            role="assistant",
            direction="outgoing",
            message_type=message_type,
            content=content,
            media_id=media_id,
            created_at=created_at,
            channel=channel,
            peer_id=peer_id,
        )


    def set_message_tool_notes(self, message_id: int, notes: str | None) -> None:
        self.execute("UPDATE messages SET tool_notes = ? WHERE id = ?", ((notes or "")[:2000] or None, message_id))


    def get_message(self, message_id: int) -> Optional[dict[str, Any]]:
        return self.fetch_one("SELECT * FROM messages WHERE id = ?", (message_id,))


    def get_recent_messages(self, limit: int = 30) -> list[dict[str, Any]]:
        rows = self.fetch_all(
            """
            SELECT id, role, direction, message_type, content, media_id, created_at, channel, tool_notes
            FROM messages
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        )
        return list(reversed(rows))


    def get_latest_completed_turn_messages(self) -> list[dict[str, Any]]:
        """Return the latest completed conversation turn, starting with assistant messages.

        A completed turn is the newest continuous block of assistant messages followed by
        user messages. If the latest message is from the user and has not been answered
        yet, that pending user block is skipped first.
        """
        rows = self.fetch_all(
            """
            SELECT id, role, direction, message_type, content, media_id, created_at
            FROM messages
            ORDER BY created_at DESC, id DESC
            """
        )
        if not rows:
            return []

        index = 0

        while index < len(rows) and rows[index]["role"] == "user":
            index += 1

        if index >= len(rows) or rows[index]["role"] != "assistant":
            return []

        turn_rows = []

        while index < len(rows) and rows[index]["role"] == "assistant":
            turn_rows.append(rows[index])
            index += 1

        while index < len(rows) and rows[index]["role"] == "user":
            turn_rows.append(rows[index])
            index += 1

        return list(reversed(turn_rows))


    def get_messages_between(self, start_at: str, end_at: str) -> list[dict[str, Any]]:
        return self.fetch_all(
            """
            SELECT id, role, direction, message_type, content, media_id, created_at
            FROM messages
            WHERE created_at >= ? AND created_at < ?
            ORDER BY created_at ASC, id ASC
            """,
            (start_at, end_at),
        )


    def delete_message(self, message_id: int) -> None:
        self.execute("DELETE FROM messages WHERE id = ?", (message_id,))


    def increment_stat(self, key: str, amount: int = 1) -> int:
        self.execute(
            """
            INSERT INTO message_stats (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = value + excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, amount, self.now()),
        )
        return self.get_stat(key)


    def increment_received_count(self, amount: int = 1) -> int:
        return self.increment_stat("received_count", amount)


    def increment_sent_count(self, amount: int = 1) -> int:
        return self.increment_stat("sent_count", amount)


    def get_stat(self, key: str, default: int = 0) -> int:
        row = self.fetch_one("SELECT value FROM message_stats WHERE key = ?", (key,))
        return int(row["value"]) if row else default


    def get_message_stats(self) -> dict[str, int]:
        rows = self.fetch_all("SELECT key, value FROM message_stats")
        stats = {row["key"]: int(row["value"]) for row in rows}
        stats.setdefault("received_count", 0)
        stats.setdefault("sent_count", 0)
        return stats


    def reset_message_stats(self) -> None:
        now = self.now()
        self.execute(
            """
            INSERT INTO message_stats (key, value, updated_at)
            VALUES ('received_count', 0, ?), ('sent_count', 0, ?)
            ON CONFLICT(key) DO UPDATE SET value = 0, updated_at = excluded.updated_at
            """,
            (now, now),
        )


    def add_inbound_message(
        self,
        dedup_key: str,
        wx_message_id: str | None,
        item_index: int,
        item_type: int | None,
        content: str | None,
        status: str = "received",
        received_at: str | None = None,
        channel: str | None = None,
        peer_id: str | None = None,
    ) -> int | None:
        """Insert an inbox row; returns its id, or None if dedup_key was already seen."""
        if status not in self.INBOUND_STATUSES:
            raise ValueError(f"Invalid inbound status: {status}")
        now = self.now()
        cursor = self.execute(
            """
            INSERT OR IGNORE INTO inbound_messages
            (dedup_key, wx_message_id, item_index, item_type, content, status, received_at, updated_at, channel, peer_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (dedup_key, wx_message_id, item_index, item_type, content, status, received_at or now, now, channel,
             peer_id),
        )
        if cursor.rowcount == 0:
            return None
        return int(cursor.lastrowid)


    def update_inbound_messages(
        self,
        ids: Iterable[int],
        status: str | None = None,
        turn_id: str | None = None,
        error: str | None = None,
        stored_message_id: int | None = None,
        content: str | None = None,
        increment_attempts: bool = False,
    ) -> None:
        ids = [int(i) for i in ids]
        if not ids:
            return
        if status is not None and status not in self.INBOUND_STATUSES:
            raise ValueError(f"Invalid inbound status: {status}")
        sets = ["updated_at = ?"]
        params: list[Any] = [self.now()]
        for column, value in (
            ("status", status),
            ("turn_id", turn_id),
            ("error", error),
            ("stored_message_id", stored_message_id),
            ("content", content),
        ):
            if value is not None:
                sets.append(f"{column} = ?")
                params.append(value)
        if increment_attempts:
            sets.append("attempts = attempts + 1")
        placeholders = ", ".join("?" for _ in ids)
        self.execute(
            f"UPDATE inbound_messages SET {', '.join(sets)} WHERE id IN ({placeholders})",
            (*params, *ids),
        )


    def get_inbound_message(self, inbound_id: int) -> dict[str, Any] | None:
        return self.fetch_one("SELECT * FROM inbound_messages WHERE id = ?", (inbound_id,))


    def list_inbound_messages(self, statuses: Iterable[str] | None = None, limit: int = 100) -> list[dict[str, Any]]:
        statuses = list(statuses or [])
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            return self.fetch_all(
                f"""
                SELECT * FROM inbound_messages
                WHERE status IN ({placeholders})
                ORDER BY received_at ASC, id ASC
                LIMIT ?
                """,
                (*statuses, limit),
            )
        return self.fetch_all(
            "SELECT * FROM inbound_messages ORDER BY received_at DESC, id DESC LIMIT ?",
            (limit,),
        )


    def count_inbound_by_status(self) -> dict[str, int]:
        rows = self.fetch_all("SELECT status, COUNT(*) AS count FROM inbound_messages GROUP BY status")
        return {row["status"]: int(row["count"]) for row in rows}


    def add_outbound_message(
        self,
        client_id: str,
        origin: str,
        message_type: str,
        content: str | None,
        turn_id: str | None = None,
        proactive_event_id: int | None = None,
        status: str = "queued",
        channel: str | None = None,
        peer_id: str | None = None,
    ) -> int:
        if status not in self.OUTBOUND_STATUSES:
            raise ValueError(f"Invalid outbound status: {status}")
        now = self.now()
        cursor = self.execute(
            """
            INSERT INTO outbound_messages
            (client_id, origin, turn_id, proactive_event_id, message_type, content, status, created_at, updated_at,
             channel, peer_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (client_id, origin, turn_id, proactive_event_id, message_type, content, status, now, now, channel, peer_id),
        )
        return int(cursor.lastrowid)


    def update_outbound_message(
        self,
        outbound_id: int,
        status: str | None = None,
        error: str | None = None,
        message_id: int | None = None,
        increment_attempts: bool = False,
    ) -> None:
        if status is not None and status not in self.OUTBOUND_STATUSES:
            raise ValueError(f"Invalid outbound status: {status}")
        now = self.now()
        sets = ["updated_at = ?"]
        params: list[Any] = [now]
        if status is not None:
            sets.append("status = ?")
            params.append(status)
            if status == "sent":
                sets.append("sent_at = ?")
                params.append(now)
        if error is not None:
            sets.append("error = ?")
            params.append(error)
        if message_id is not None:
            sets.append("message_id = ?")
            params.append(message_id)
        if increment_attempts:
            sets.append("attempts = attempts + 1")
        self.execute(
            f"UPDATE outbound_messages SET {', '.join(sets)} WHERE id = ?",
            (*params, outbound_id),
        )


    def get_outbound_message(self, outbound_id: int) -> dict[str, Any] | None:
        return self.fetch_one("SELECT * FROM outbound_messages WHERE id = ?", (outbound_id,))


    def list_outbound_messages(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if status:
            return self.fetch_all(
                "SELECT * FROM outbound_messages WHERE status = ? ORDER BY created_at DESC, id DESC LIMIT ?",
                (status, limit),
            )
        return self.fetch_all(
            "SELECT * FROM outbound_messages ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        )


    def count_outbound_by_status(self) -> dict[str, int]:
        rows = self.fetch_all("SELECT status, COUNT(*) AS count FROM outbound_messages GROUP BY status")
        return {row["status"]: int(row["count"]) for row in rows}

