"""Model-driven mood state with exponential decay back to calm.

Mood is a single scalar in [-1.0, +1.0] plus an optional cause string.
Only Violet herself (via the ``note_feeling`` tool) or explicit story/runtime hooks
move her mood — there is no keyword-guessing over incoming chat text.
Off when VIOLET_MOOD=0.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from ai.settings import env_bool, env_float

SCHEMA = """
CREATE TABLE IF NOT EXISTS mood_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    value REAL NOT NULL DEFAULT 0,
    cause TEXT,
    updated_at TEXT NOT NULL
);
"""

THRESHOLD = 0.3


def enabled() -> bool:
    return env_bool("VIOLET_MOOD", True)


def _row(db) -> dict[str, Any]:
    return db.fetch_one("SELECT * FROM mood_state WHERE id = 1") or {
        "value": 0.0,
        "cause": None,
        "updated_at": db.now(),
    }


def _decayed(value: float, since: str, now: str) -> float:
    try:
        hours = (datetime.fromisoformat(now[:19]) - datetime.fromisoformat(str(since)[:19])).total_seconds() / 3600
    except ValueError:
        return value
    half = max(0.1, env_float("VIOLET_MOOD_HALF_LIFE_HOURS", 3.0))
    return value * math.pow(0.5, max(0.0, hours) / half)


def current(db) -> dict[str, Any]:
    """{"value": -1..1, "cause": str | None} as of now."""
    row = _row(db)
    return {"value": round(_decayed(float(row["value"]), row["updated_at"], db.now()), 3), "cause": row.get("cause")}


def shift(db, delta: float, cause: str | None) -> float:
    """Move her mood by ``delta`` (clamped to [-1, 1]) and record why. Returns the new value."""
    cur = current(db)["value"]
    base = 0.0 if (cur > 0 and delta <= -0.3) else cur
    value = max(-1.0, min(1.0, base + delta))
    db.execute(
        "INSERT INTO mood_state (id, value, cause, updated_at) VALUES (1, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET value = excluded.value, cause = excluded.cause, updated_at = excluded.updated_at",
        (value, cause, db.now()),
    )
    from ai import trace
    trace.step("心情", 变化=round(delta, 2), 现在=round(value, 2), 原因=cause)
    return value


def _words(value: float) -> str:
    if value >= 0.65:
        return "很开心"
    if value >= THRESHOLD:
        return "心情不错"
    if value <= -0.6:
        return "很不高兴，有点委屈"
    return "有点不高兴"


def note(db, include_cause: bool = True) -> str:
    """The prompt line for her current mood, or '' when she is calm."""
    if not enabled():
        return ""
    m = current(db)
    value = m["value"]
    if abs(value) < THRESHOLD:
        return ""
    why = f"（因为{m['cause']}）" if (include_cause and m.get("cause")) else ""
    if value > 0:
        how = "说话可以更轻快、更爱开玩笑一点，也更愿意配个表情包。"
    else:
        how = (
            "情绪按你自己的性格真切表现出来（外向或爱撒娇时话可以比平时多，委屈抱怨、嘴硬或闹点小脾气；"
            "安静内敛或偏冷淡的人设不必硬装没事，可用微停顿、轻声坦白、变短或克制的疏离透出来）。"
            "对方已经在哄你或叫你别多想时，按人设节奏顺台阶翻篇好起来（可调 note_feeling 恢复）；"
            "听得出是玩笑或打情骂俏就别当真生气。"
        )
    return f"【你现在的心情】{_words(value)}{why}。{how}心情会自己慢慢平复，别每次回复都再说。"


def initiative_factor(db) -> float:
    """For starting a topic in a quiet group: 0.5 (upset) .. 1.5 (happy)."""
    if not enabled():
        return 1.0
    return 1.0 + 0.5 * current(db)["value"]
