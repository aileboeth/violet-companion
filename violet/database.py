"""SQLite storage facade for Violet.

Schema DDL, message queues, memory stores, proactive/commitment tables, and legacy
table cleanup live in the ``db/`` subpackage; ``VioletDatabase`` composes them cleanly.
"""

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

from db.memories import MemoryStoreMixin
from db.messages import MessageStoreMixin
from db.proactive import ProactiveStoreMixin
from db.schema import SchemaMixin


class VioletDatabase(SchemaMixin, MessageStoreMixin, MemoryStoreMixin, ProactiveStoreMixin):
    """SQLite storage layer for Violet chat messages."""

    VALID_ROLES = {"user", "assistant"}


    VALID_DIRECTIONS = {"incoming", "outgoing"}


    VALID_MESSAGE_TYPES = {"text", "image", "file", "voice", "video"}


    VALID_TASK_STATUSES = {"pending_info", "completed", "failed", "cancelled"}


    ACTIVE_TASK_STATUSES = {"pending_info"}


    INBOUND_STATUSES = {"received", "processing", "done", "failed", "skipped", "expired"}


    OUTBOUND_STATUSES = {"queued", "sending", "sent", "failed", "cancelled", "skipped", "unknown"}


    COMMITMENT_STATUSES = {"pending", "sending", "sent", "cancelled", "failed", "expired", "unknown"}


    MEMORY_JOB_STATUSES = {"waiting_reply", "pending", "running", "done", "failed"}


    def __init__(self, db_path: str | Path | None = None, initialize: bool = True):
        project_root = Path(__file__).resolve().parent
        env_path = os.environ.get("VIOLET_DB_PATH", "").strip()
        if not db_path and not env_path and os.environ.get("VIOLET_ENV_FILE", "").strip():
            try:
                from dotenv import load_dotenv
                from ai.settings import ENV_PATH
                load_dotenv(ENV_PATH)
                env_path = os.environ.get("VIOLET_DB_PATH", "").strip()
            except Exception:
                pass
        if db_path:
            self.db_path = Path(db_path)
        elif env_path:
            self.db_path = Path(env_path)
        else:
            self.db_path = project_root / "violet.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        # One connection is shared by the poll loop, turn worker, scheduler and
        # Flask threads; the lock keeps statements and their commits from interleaving.
        self._lock = threading.RLock()
        self._tx_depth = 0          # > 0 while transaction() is open (only ever in the thread holding _lock)
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        # Deleted rows are overwritten on disk (personal data deletion, phase 3).
        self.conn.execute("PRAGMA secure_delete = ON")
        # Phase 9.4.1: the timetable tables declare foreign keys (no older table does, so nothing else changes).
        self.conn.execute("PRAGMA foreign_keys = ON")

        # 2026-11-02 (ai/memory_scope.py): a persona of its own keeps its memory in its own file; statements on those
        # tables go there while that persona's scope is in effect. A scope database never routes further.
        self._scopes: dict[str, "VioletDatabase"] = {}
        self._is_scope_db = False
        self._tx_conns: list[sqlite3.Connection] = []

        if initialize:
            self.initialize_schema()


    def close(self) -> None:
        with self._lock:
            for db in self._scopes.values():
                db.close()
            self._scopes.clear()
            self.conn.close()


    def scope_path(self, scope: str) -> Path:
        if str(self.db_path) == ":memory:":
            return Path(":memory:")
        return self.db_path.parent / "personas" / f"{scope}.db"


    def scope_db(self, scope: str) -> "VioletDatabase":
        """The database of one persona scope ("main" = this one), opened (and created) on first use."""
        from ai.memory_scope import MAIN, clean
        scope = clean(scope)
        if scope == MAIN or self._is_scope_db:
            return self
        with self._lock:
            db = self._scopes.get(scope)
            if db is None:
                path = self.scope_path(scope)
                if str(path) != ":memory:":
                    path.parent.mkdir(parents=True, exist_ok=True)
                db = VioletDatabase(path)
                db._is_scope_db = True
                db._lock = self._lock                # one lock for every file: statements never interleave
                self._scopes[scope] = db
            return db


    def move_scope(self, src: str, dst: str) -> bool:
        """0.7.55 (persona_templates._records_for_switch): one persona's own file becomes another's -- a new main
        persona taking over, with "keep", the records of the one she replaces. A file the new one already had (no chat,
        no memories, see has_own_records) is kept beside it as <dst>.db.replaced-<time>, never deleted."""
        import os
        import time as _time
        from ai.memory_scope import MAIN, clean
        src, dst = clean(src), clean(dst)
        if MAIN in (src, dst) or src == dst or self._is_scope_db or str(self.db_path) == ":memory:":
            return False
        with self._lock:
            if self._tx_depth:
                raise RuntimeError("move_scope inside a transaction")
            for scope in (src, dst):
                db = self._scopes.pop(scope, None)
                if db is not None:
                    db.conn.close()
            a, b = self.scope_path(src), self.scope_path(dst)
            if not a.is_file():
                return False
            if b.is_file():
                os.replace(b, b.with_name(f"{dst}.db.replaced-{_time.strftime('%Y%m%d-%H%M%S')}"))  # not *.db
            for suffix in ("-wal", "-shm"):
                Path(str(b) + suffix).unlink(missing_ok=True)
            os.replace(a, b)
            for suffix in ("-wal", "-shm"):
                old = Path(str(a) + suffix)
                if old.exists():
                    os.replace(old, Path(str(b) + suffix))
        return True


    def scope_files(self) -> list[str]:
        """Scopes that have a database file (also ones no channel uses any more)."""
        folder = self.db_path.parent / "personas"
        if self._is_scope_db or str(self.db_path) == ":memory:" or not folder.is_dir():
            return []
        return sorted(p.stem for p in folder.glob("*.db"))


    def _conn_for(self, sql: str) -> sqlite3.Connection:
        if self._is_scope_db:
            return self.conn
        from ai import memory_scope
        scope = memory_scope.current()
        if scope == memory_scope.MAIN or not memory_scope.is_scoped(sql):
            return self.conn
        return self.scope_db(scope).conn


    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            conn = self._conn_for(sql)
            if self._tx_depth:
                # inside transaction(): no per-statement commit; the transaction decides
                if conn not in self._tx_conns:
                    if conn.in_transaction:
                        conn.commit()
                    conn.execute("BEGIN IMMEDIATE")
                    self._tx_conns.append(conn)
                return conn.execute(sql, tuple(params))
            with conn:
                return conn.execute(sql, tuple(params))


    @contextmanager
    def transaction(self):
        """All statements inside commit together or not at all (phase 7: personal-data deletion).

        Holds the connection lock for the whole block, so other threads' writes wait
        instead of interleaving. Nested use joins the outer transaction. A rollback
        undoes database changes only -- never files, sent WeChat messages or backups.
        """
        with self._lock:
            if self._tx_depth:
                self._tx_depth += 1
                try:
                    yield self
                finally:
                    self._tx_depth -= 1
                return
            if self.conn.in_transaction:
                self.conn.commit()
            self.conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            self._tx_conns = [self.conn]
            try:
                yield self
            except BaseException:
                self._tx_depth = 0
                conns, self._tx_conns = self._tx_conns, []
                for conn in conns:
                    conn.rollback()
                raise
            self._tx_depth = 0
            conns, self._tx_conns = self._tx_conns, []
            for conn in conns:
                conn.commit()


    def fetch_one(self, sql: str, params: Iterable[Any] = ()) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn_for(sql).execute(sql, tuple(params)).fetchone()
        return dict(row) if row else None


    def fetch_all(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn_for(sql).execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]


    def initialize_schema(self) -> None:
        with self._lock:
            self._initialize_schema_locked()


    @staticmethod
    def now() -> str:
        from ai.settings import now_local
        return now_local().isoformat()


    @staticmethod
    def to_json(value: Any) -> str | None:
        if value is None:
            return None
        return json.dumps(value, ensure_ascii=False)


    @staticmethod
    def from_json(value: str | None, default: Any = None) -> Any:
        if value is None:
            return default
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return default


    def _decode_task_row(self, row: dict[str, Any] | None) -> dict[str, Any] | None:
        if not row:
            return None
        row["task_info"] = self.from_json(row.get("task_info"), default={})
        row["task_state"] = row["task_info"]  # backward-compatible alias
        row["result"] = self.from_json(row.get("result"), default=None)
        return row


    def _decode_event_memory_row(self, row: dict[str, Any] | None) -> dict[str, Any] | None:
        if not row:
            return None
        row["source_message_ids"] = self.from_json(row.get("source_message_ids"), default=[])
        return row


    @staticmethod
    def merge_dict(base: dict[str, Any] | None, patch: dict[str, Any] | None) -> dict[str, Any]:
        """Recursively merge patch into base and return a new dict."""
        merged = dict(base or {})
        for key, value in (patch or {}).items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = VioletDatabase.merge_dict(merged[key], value)
            else:
                merged[key] = value
        return merged


    @staticmethod
    def normalize_text(text: str) -> str:
        text = (text or "").lower().strip()
        return re.sub(r"\s+", "", text)


    @staticmethod
    def text_similarity(first: str, second: str) -> float:
        first_norm = VioletDatabase.normalize_text(first)
        second_norm = VioletDatabase.normalize_text(second)
        if not first_norm or not second_norm:
            return 0.0
        if first_norm == second_norm:
            return 1.0
        if first_norm in second_norm or second_norm in first_norm:
            # Full containment is at least as strong as full character coverage
            # (0.8 below); the old pure length ratio made exact short queries
            # ("服务器" in a long memory) score lower than partial overlaps.
            ratio = min(len(first_norm), len(second_norm)) / max(len(first_norm), len(second_norm))
            return max(ratio, 0.8)

        first_chars = set(first_norm)
        second_chars = set(second_norm)
        if not first_chars or not second_chars:
            return 0.0
        intersection = len(first_chars & second_chars)
        jaccard = intersection / len(first_chars | second_chars)
        coverage = intersection / min(len(first_chars), len(second_chars))
        return max(jaccard, coverage * 0.8)


    CONFIRMED_REVISION_SOURCES = ("dashboard", "user_confirmed")

