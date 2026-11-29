"""Token usage of every model call (2026-10-30, rework step 2: "token 用量" -- measure first, then cut).

One row per call in llm_usage: which part of Violet asked (Intent / Chat / Memory / 群聊决定 / 识图 ...), the model, the
prompt / completion tokens and how many prompt tokens the provider served from its cache (DeepSeek:
prompt_cache_hit_tokens; OpenAI-style: prompt_tokens_details.cached_tokens), and the conversation turn it belonged
to. The overview page shows today's totals, per part, per owner turn, and the cache hit rate. Never raises.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("violet.usage")

SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    model TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    turn_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_llm_usage_created ON llm_usage(created_at);
"""

LABELS = {"ChatAgent": "回复", "MemoryAgent": "记忆整理",
          "proactive": "主动联系", "ProactiveAgent": "主动联系",
          "social": "群聊 / 别人私聊", "vision": "识图", "aux": "辅助（故事与决断）",
          "qzone": "QQ 动态"}


def _get(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def numbers(usage: Any) -> tuple[int, int, int]:
    """(prompt, completion, cached) from an SDK usage object or a dict; zeros when missing."""
    prompt = int(_get(usage, "prompt_tokens") or 0)
    completion = int(_get(usage, "completion_tokens") or 0)
    cached = _get(usage, "prompt_cache_hit_tokens")
    if cached is None:
        cached = _get(_get(usage, "prompt_tokens_details"), "cached_tokens")
    if cached is None:
        cached = _get(usage, "cache_read_input_tokens")
    return prompt, completion, int(cached or 0)


def reasoning_tokens(usage: Any) -> int:
    """Thinking/reasoning token count from completion_tokens_details (or flat field); 0 when missing."""
    val = _get(_get(usage, "completion_tokens_details"), "reasoning_tokens")
    if val is None:
        val = _get(usage, "reasoning_tokens")
    if val is None:
        val = _get(usage, "thoughts_token_count")
    return int(val or 0)


def record(source: str, model: str | None, usage: Any, db=None) -> None:
    if usage is None:
        return
    try:
        if db is None:
            from ai.chat import violetdb as db
        from ai.settings import CURRENT_TURN
        prompt, completion, cached = numbers(usage)
        thinking = reasoning_tokens(usage)
        if thinking:
            logger.debug("usage %s (%s): prompt=%d completion=%d cached=%d reasoning=%d",
                         source, model, prompt, completion, cached, thinking)
        db.execute("INSERT INTO llm_usage (created_at, source, model, prompt_tokens, completion_tokens, cached_tokens, "
                   "turn_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (db.now(), source, (model or "")[:120] or None, prompt, completion, cached, CURRENT_TURN.get()))
    except Exception:                                    # noqa: BLE001 -- metering never breaks a conversation
        logger.debug("usage not recorded", exc_info=True)


def summary(db, day: str | None = None) -> dict[str, Any]:
    """Today's (or `day`'s) totals, per part, and per owner turn."""
    day = day or db.now()[:10]
    rows = db.fetch_all("SELECT source, COUNT(*) AS calls, SUM(prompt_tokens) AS prompt, SUM(completion_tokens) AS completion, "
                        "SUM(cached_tokens) AS cached FROM llm_usage WHERE substr(created_at, 1, 10) = ? GROUP BY source "
                        "ORDER BY SUM(prompt_tokens + completion_tokens) DESC", (day,))
    parts = [{"source": r["source"], "label": LABELS.get(r["source"], r["source"]), "calls": int(r["calls"] or 0),
              "prompt": int(r["prompt"] or 0), "completion": int(r["completion"] or 0), "cached": int(r["cached"] or 0)}
             for r in rows]
    prompt = sum(p["prompt"] for p in parts)
    completion = sum(p["completion"] for p in parts)
    cached = sum(p["cached"] for p in parts)
    turns = db.fetch_one("SELECT COUNT(DISTINCT turn_id) AS n, SUM(prompt_tokens + completion_tokens) AS t FROM llm_usage "
                         "WHERE substr(created_at, 1, 10) = ? AND turn_id IS NOT NULL", (day,))
    n = int(turns["n"] or 0)
    calls = sum(p["calls"] for p in parts)
    return {"day": day, "calls": calls, "prompt": prompt, "completion": completion, "total": prompt + completion,
            "cached": cached, "cache_rate": round(cached / prompt, 3) if prompt else None, "parts": parts,
            "turns": n, "per_turn": int((turns["t"] or 0) / n) if n else None,
            "calls_per_turn": round(db.fetch_one("SELECT COUNT(*) AS c FROM llm_usage WHERE substr(created_at, 1, 10) = ? "
                                                 "AND turn_id IS NOT NULL", (day,))["c"] / n, 1) if n else None}


def turn(db, turn_id: str) -> dict[str, Any]:
    """One turn's LLM usage summary."""
    rows = db.fetch_all("SELECT source, prompt_tokens, completion_tokens, cached_tokens FROM llm_usage WHERE turn_id = ?",
                        (turn_id,))
    return {"calls": len(rows), "prompt": sum(r["prompt_tokens"] for r in rows),
            "completion": sum(r["completion_tokens"] for r in rows), "cached": sum(r["cached_tokens"] for r in rows),
            "sources": [LABELS.get(r["source"], r["source"]) for r in rows]}


def daily_series(db, days: int = 14) -> list[dict[str, Any]]:
    """Multi-day time series of real token usage, messages, and proactive sends for the Control Center chart."""
    from datetime import date, timedelta

    span = max(1, min(60, int(days)))
    today_str = db.now()[:10]
    try:
        end_day = date.fromisoformat(today_str)
    except ValueError:
        end_day = date.today()
    day_keys = [(end_day - timedelta(days=span - 1 - i)).isoformat() for i in range(span)]
    start_day = day_keys[0]

    by_day: dict[str, dict[str, Any]] = {
        d: {
            "day": d,
            "tokens": 0,
            "prompt": 0,
            "completion": 0,
            "cached": 0,
            "calls": 0,
            "messages": 0,
            "proactive": 0,
        }
        for d in day_keys
    }

    try:
        for r in db.fetch_all(
            "SELECT substr(created_at, 1, 10) AS d, COUNT(*) AS calls, "
            "SUM(prompt_tokens) AS prompt, SUM(completion_tokens) AS completion, SUM(cached_tokens) AS cached "
            "FROM llm_usage WHERE substr(created_at, 1, 10) >= ? GROUP BY d",
            (start_day,),
        ):
            slot = by_day.get(r["d"])
            if slot is not None:
                p = int(r["prompt"] or 0)
                c = int(r["completion"] or 0)
                slot["prompt"] = p
                slot["completion"] = c
                slot["tokens"] = p + c
                slot["cached"] = int(r["cached"] or 0)
                slot["calls"] = int(r["calls"] or 0)
    except Exception:  # noqa: BLE001
        pass

    try:
        for r in db.fetch_all(
            "SELECT substr(created_at, 1, 10) AS d, COUNT(*) AS n "
            "FROM messages WHERE substr(created_at, 1, 10) >= ? GROUP BY d",
            (start_day,),
        ):
            slot = by_day.get(r["d"])
            if slot is not None:
                slot["messages"] = int(r["n"] or 0)
    except Exception:  # noqa: BLE001
        pass

    try:
        for r in db.fetch_all(
            "SELECT substr(created_at, 1, 10) AS d, COUNT(*) AS n "
            "FROM proactive_events WHERE status = 'sent' AND substr(created_at, 1, 10) >= ? GROUP BY d",
            (start_day,),
        ):
            slot = by_day.get(r["d"])
            if slot is not None:
                slot["proactive"] = int(r["n"] or 0)
    except Exception:  # noqa: BLE001
        pass

    return [by_day[d] for d in day_keys]
