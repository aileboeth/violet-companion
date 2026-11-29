"""Progressive SQLite legacy table inspection & backed-up cleanup.

Older violet.db files remain 100% readable and upgradable. When an admin explicitly
confirms cleanup from the Control Center, this module:
  1. Creates a verified SQLite backup copy of each DB file (main + persona scopes)
     using SQLite's online backup API (safe under WAL mode).
  2. Drops only known deprecated tables whose features were removed during the rebuild.
  3. Runs VACUUM to reclaim freed disk space.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("violet.db.maintenance")

# Tables created by removed legacy features (memes, old life engine, eve imports,
# persona dynamics, implicit preference observations, onboarding questions).
LEGACY_TABLES: tuple[str, ...] = (
    "memes",
    "owner_memes",
    "life_threads",
    "life_plans",
    "life_engine_runs",
    "life_revisions",
    "eve_imports",
    "persona_dynamic",
    "preference_observations",
    "profile_questions",
)


def _all_db_targets(db) -> list[tuple[str, Any]]:
    """Return [('main', main_db), (scope_name, scope_db), ...] for all existing scopes."""
    targets: list[tuple[str, Any]] = [("main", db)]
    try:
        for scope in db.scope_files():
            if scope and scope != "main":
                targets.append((scope, db.scope_db(scope)))
    except Exception:  # noqa: BLE001
        pass
    return targets


def _inspect_conn(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    existing = {r[0] for r in rows}
    stats: dict[str, int] = {}
    for table in LEGACY_TABLES:
        if table in existing:
            try:
                cnt = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                stats[table] = int(cnt or 0)
            except sqlite3.Error:
                stats[table] = 0
    return stats


def legacy_table_stats(db) -> dict[str, Any]:
    """Inspect all scopes and report which legacy tables exist and their row counts."""
    by_scope: dict[str, dict[str, int]] = {}
    total_tables = 0
    total_rows = 0
    for scope, target in _all_db_targets(db):
        with target._lock:
            stats = _inspect_conn(target.conn)
        if stats:
            by_scope[scope] = stats
            total_tables += len(stats)
            total_rows += sum(stats.values())
    return {
        "legacy_tables_known": list(LEGACY_TABLES),
        "scopes": by_scope,
        "total_tables": total_tables,
        "total_rows": total_rows,
        "has_legacy": total_tables > 0,
    }


def _backup_sqlite(conn: sqlite3.Connection, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dst_conn = sqlite3.connect(dest)
    try:
        conn.backup(dst_conn)
        # Verify backup integrity before returning
        check = dst_conn.execute("PRAGMA quick_check").fetchone()
        if not check or str(check[0]).lower() != "ok":
            raise RuntimeError(f"backup integrity check failed for {dest.name}: {check}")
    finally:
        dst_conn.close()


def cleanup_legacy_tables(db, backup_dir: str | Path | None = None) -> dict[str, Any]:
    """Back up every DB containing legacy tables, drop those tables, and VACUUM."""
    before = legacy_table_stats(db)
    if not before["has_legacy"]:
        return {
            "cleaned": False,
            "reason": "no_legacy_tables",
            "dropped": {},
            "backups": [],
            "reclaimed_bytes": 0,
        }

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_backup = Path(backup_dir) if backup_dir else (Path(db.db_path).parent / "backups" / f"legacy-cleanup-{stamp}")
    base_backup.mkdir(parents=True, exist_ok=True)

    dropped: dict[str, list[str]] = {}
    backups: list[str] = []
    reclaimed = 0

    for scope, target in _all_db_targets(db):
        if scope not in before["scopes"]:
            continue
        tables = list(before["scopes"][scope].keys())
        src_path = Path(target.db_path)
        size_before = src_path.stat().st_size if src_path.exists() else 0
        backup_file = base_backup / f"{scope}-{src_path.name}"

        with target._lock:
            _backup_sqlite(target.conn, backup_file)
            backups.append(str(backup_file))
            for table in tables:
                if table in LEGACY_TABLES:
                    target.conn.execute(f'DROP TABLE IF EXISTS "{table}"')
            target.conn.commit()
            try:
                target.conn.execute("VACUUM")
            except sqlite3.Error as exc:
                logger.warning("VACUUM skipped for %s: %s", scope, exc)

        size_after = src_path.stat().st_size if src_path.exists() else 0
        reclaimed += max(0, size_before - size_after)
        dropped[scope] = tables

    return {
        "cleaned": True,
        "dropped": dropped,
        "backups": backups,
        "reclaimed_bytes": reclaimed,
    }
