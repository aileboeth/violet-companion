"""VioletDatabase memories operations."""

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


class MemoryStoreMixin:
    def add_core_memory(
        self,
        memory_key: str,
        category: str,
        content: str,
        priority: int = 3,
        confidence: float = 1.0,
        source: str = "memory_agent",
    ) -> int:
        now = self.now()
        priority = max(1, min(5, int(priority)))
        confidence = max(0.0, min(1.0, float(confidence)))
        self.execute(
            """
            INSERT INTO core_memories
            (memory_key, category, content, priority, confidence, source, mention_count, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (memory_key, category, content, priority, confidence, source, now, now),
        )
        row = self.fetch_one("SELECT id FROM core_memories WHERE memory_key = ?", (memory_key,))
        return int(row["id"])


    def upsert_core_memory(
        self,
        memory_key: str,
        category: str,
        content: str,
        priority: int = 3,
        confidence: float = 1.0,
        source: str = "memory_agent",
        reinforce: bool = True,
    ) -> dict[str, Any]:
        now = self.now()
        priority = max(1, min(5, int(priority)))
        confidence = max(0.0, min(1.0, float(confidence)))
        existing = self.get_core_memory_by_key(memory_key)
        if existing:
            self.execute(
                """
                UPDATE core_memories
                SET category = ?, content = ?, priority = ?, confidence = ?, source = ?,
                    mention_count = mention_count + ?, updated_at = ?
                WHERE memory_key = ?
                """,
                (category, content, priority, confidence, source, 1 if reinforce else 0, now, memory_key),
            )
            return {"action": "updated", "memory": self.get_core_memory_by_key(memory_key)}

        memory_id = self.add_core_memory(memory_key, category, content, priority, confidence, source)
        return {"action": "created", "memory": self.get_core_memory(memory_id)}


    def get_core_memory(self, memory_id: int) -> dict[str, Any] | None:
        return self.fetch_one("SELECT * FROM core_memories WHERE id = ?", (memory_id,))


    def get_core_memory_by_key(self, memory_key: str) -> dict[str, Any] | None:
        return self.fetch_one("SELECT * FROM core_memories WHERE memory_key = ?", (memory_key,))


    def list_core_memories(
        self,
        category: str | None = None,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        if category:
            return self.fetch_all(
                """
                SELECT * FROM core_memories
                WHERE category = ?
                ORDER BY priority DESC, confidence DESC, updated_at DESC
                LIMIT ?
                """,
                (category, limit),
            )
        return self.fetch_all(
            """
            SELECT * FROM core_memories
            ORDER BY priority DESC, confidence DESC, updated_at DESC
            LIMIT ?
            """,
            (limit,),
        )


    def search_core_memories(
        self,
        query: str,
        category: str | None = None,
        limit: int = 8,
        min_similarity: float = 0.35,
    ) -> list[dict[str, Any]]:
        candidates = self.list_core_memories(category=category, limit=200)
        scored = []
        for memory in candidates:
            score = max(
                self.text_similarity(query, memory.get("content", "")),
                self.text_similarity(query, memory.get("memory_key", "")),
                self.text_similarity(query, memory.get("category", "")),
            )
            if score >= min_similarity:
                memory["similarity"] = score
                scored.append(memory)
        scored.sort(key=lambda item: (item["similarity"], item.get("priority", 0), item.get("confidence", 0)), reverse=True)
        return scored[:limit]


    def update_core_memory(
        self,
        memory_id: int,
        content: str | None = None,
        category: str | None = None,
        memory_key: str | None = None,
        priority: int | None = None,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        current = self.get_core_memory(memory_id)
        if not current:
            raise ValueError(f"Core memory not found: {memory_id}")
        next_priority = current["priority"] if priority is None else max(1, min(5, int(priority)))
        next_confidence = current["confidence"] if confidence is None else max(0.0, min(1.0, float(confidence)))
        self.execute(
            """
            UPDATE core_memories
            SET memory_key = ?, category = ?, content = ?, priority = ?, confidence = ?,
                mention_count = mention_count + 1, updated_at = ?
            WHERE id = ?
            """,
            (
                memory_key or current["memory_key"],
                category or current["category"],
                content or current["content"],
                next_priority,
                next_confidence,
                self.now(),
                memory_id,
            ),
        )
        return self.get_core_memory(memory_id)


    def reinforce_core_memory(self, memory_id: int) -> dict[str, Any]:
        self.execute(
            """
            UPDATE core_memories
            SET mention_count = mention_count + 1, updated_at = ?
            WHERE id = ?
            """,
            (self.now(), memory_id),
        )
        return self.get_core_memory(memory_id)


    def delete_core_memory(self, memory_id: int) -> None:
        self.execute("DELETE FROM core_memories WHERE id = ?", (memory_id,))


    def add_event_memory(
        self,
        content: str,
        category: str = "general",
        happened_at: str | None = None,
        valid_until: str | None = None,
        importance: float = 1.0,
        emotional_weight: float = 1.0,
        forget_weight: float | None = None,
        source_message_ids: list[int] | None = None,
        status: str = "active",
        kind: str = "event",
        progress: str | None = None,
        event_time: str | None = None,
        event_key: str | None = None,
        source_turn_id: str | None = None,
        confidence: float = 1.0,
    ) -> int:
        from ai.memory_model import EVENT_PROGRESS, MEMORY_KINDS

        now = self.now()
        kind = kind if kind in MEMORY_KINDS else "event"
        if progress is None:
            progress = "na" if kind in ("fact", "background") else "unknown"
        if progress not in EVENT_PROGRESS:
            raise ValueError(f"Invalid event progress: {progress}")
        if forget_weight is None:
            forget_weight = max(0.1, float(importance) + float(emotional_weight) * 0.5)
        cursor = self.execute(
            """
            INSERT INTO event_memories
            (content, category, happened_at, valid_until, status, importance, emotional_weight,
             recall_count, mention_count, forget_weight, source_message_ids, created_at, updated_at,
             kind, progress, event_time, event_key, source_turn_id, progress_updated_at, confidence)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                content,
                category,
                happened_at,
                valid_until,
                status,
                float(importance),
                float(emotional_weight),
                float(forget_weight),
                self.to_json(source_message_ids or []),
                now,
                now,
                kind,
                progress,
                event_time,
                event_key,
                source_turn_id,
                now,
                max(0.0, min(1.0, float(confidence))),
            ),
        )
        return int(cursor.lastrowid)


    def set_event_intent(self, memory_id: int, level: str | None, condition: str | None) -> None:
        """Phase 9.2.1: plan / conditional (+ the open condition) / wish of an event memory."""
        self.execute("UPDATE event_memories SET intent_level = ?, intent_condition = ?, updated_at = ? WHERE id = ?",
                     (level, condition, self.now(), int(memory_id)))


    def get_event_memory(self, memory_id: int) -> dict[str, Any] | None:
        row = self.fetch_one("SELECT * FROM event_memories WHERE id = ?", (memory_id,))
        return self._decode_event_memory_row(row)


    def list_event_memories(
        self,
        status: str | None = None,
        category: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if category:
            clauses.append("category = ?")
            params.append(category)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.fetch_all(
            f"""
            SELECT * FROM event_memories
            {where}
            ORDER BY forget_weight DESC, updated_at DESC, id DESC
            LIMIT ?
            """,
            (*params, limit),
        )
        return [self._decode_event_memory_row(row) for row in rows]


    def search_event_memories(
        self,
        query: str,
        category: str | None = None,
        status: str | None = None,
        limit: int = 10,
        min_similarity: float = 0.35,
        include_disabled: bool = False,
        recall: bool = False,
    ) -> list[dict[str, Any]]:
        candidates = self.list_event_memories(status=status, category=category, limit=self.search_window())
        topics, focus = [], None
        if recall:
            from ai.recall_search import query_topics, recall_focus, recall_score
            topics = query_topics(query)
            focus = recall_focus(topics, [m.get("content", "") for m in candidates
                                         if self._event_searchable(m, status, include_disabled)])
        scored = []
        for memory in candidates:
            if not self._event_searchable(memory, status, include_disabled):
                continue
            score = self.text_similarity(query, memory.get("content", ""))
            if recall:
                evidence = recall_score(query, memory.get("content", ""), topics, focus, score, self.text_similarity)
                memory["retrieval"] = evidence
                score = evidence["similarity"]
                if score <= 0:
                    continue  # Even a zero/negative requested threshold cannot invent lexical evidence.
            if score >= min_similarity:
                memory["similarity"] = score
                scored.append(memory)
        scored.sort(key=lambda item: (item["similarity"], item.get("retrieval", {}).get("original_similarity", item["similarity"]),
                                      item.get("forget_weight", 0)), reverse=True)
        return scored[:limit]


    @staticmethod
    def search_window() -> int:
        """How many rows a search looks at (highest forget_weight first). Phase 9.1 (A4): it was 300, so once
        there were more rows, old memories whose weight had decayed were never candidates at all."""
        from ai.settings import env_int
        return max(300, env_int("VIOLET_MEMORY_SEARCH_WINDOW", 5000))


    @staticmethod
    def _event_searchable(memory: dict[str, Any], status: str | None, include_disabled: bool) -> bool:
        """The row filter of search_event_memories (before text similarity)."""
        if status is None and memory.get("status") == "deleted":
            return False
        if not include_disabled and not memory.get("use_in_context", 1):
            return False            # the user forbade using this memory
        return True


    def event_link_candidates(self, content: str, min_similarity: float | None = None,
                              exclude_id: int | None = None) -> list[dict[str, Any]]:
        """Existing memories a new statement may belong to (phase 2 + phase 7 B.6.1). Candidates only:
        the caller has to decide (related_to / update_event_progress, or new_event)."""
        from ai.memory_model import shared_topic_terms
        from ai.settings import env_float
        threshold = min_similarity if min_similarity is not None else env_float("VIOLET_MEMORY_LINK_CANDIDATE_SIMILARITY", 0.4)
        found: dict[int, dict[str, Any]] = {}
        for m in self.search_event_memories(content, status=None, limit=3, min_similarity=threshold):
            if m["id"] != exclude_id:
                found[m["id"]] = {**m, "basis": {"rule": "text_similarity", "shared_terms": shared_topic_terms(content, m["content"])}}
        # an event still open on the same topic ("答辩结束了" / "将于10-21参加天文观测课程答辩"): the wording of
        # a reported outcome often differs too much for text_similarity; one distinctive shared word is enough
        # to ask. Independent of the progress the caller claims, so a mislabelled outcome is asked as well.
        for row in self.fetch_all(
                "SELECT * FROM event_memories WHERE status != 'deleted' AND use_in_context = 1 "
                "AND progress NOT IN ('done', 'cancelled', 'na') ORDER BY id"):
            if row["id"] in found or row["id"] == exclude_id:
                continue
            terms = shared_topic_terms(content, row["content"])
            if terms:
                m = self._decode_event_memory_row(row)
                found[m["id"]] = {**m, "similarity": self.text_similarity(content, m["content"]),
                                  "basis": {"rule": "open_event_same_topic", "shared_terms": terms}}
        return [
            {"id": m["id"], "content": m["content"], "kind": m.get("kind"), "progress": m.get("progress"),
             "event_time": m.get("event_time"), "status": m.get("status"),
             "similarity": round(float(m.get("similarity") or 0), 2), "basis": m["basis"]}
            for m in sorted(found.values(), key=lambda m: m["id"])
        ][:5]


    @staticmethod
    def event_candidate_fingerprint(candidate: dict[str, Any]) -> tuple:
        """What a decision about a candidate was based on; any change means it has to be decided again."""
        return (candidate.get("content"), candidate.get("progress"), candidate.get("status"), candidate.get("event_time"))


    def ended_event_contradictions(self) -> list[dict[str, Any]]:
        """Active events reported as ended next to an active, still open event on the same topic
        (e.g. 答辩已结束 [done] and 将于10-21参加答辩 [unknown]): the memory says two things at once."""
        from ai.memory_model import ENDED_PROGRESS
        out = []
        for row in self.fetch_all("SELECT * FROM event_memories WHERE status = 'active' AND progress IN ('done', 'cancelled') "
                                  "ORDER BY id"):
            for c in self.event_link_candidates(row["content"], exclude_id=row["id"]):
                if c["status"] == "active" and c["progress"] not in ENDED_PROGRESS and c["progress"] != "na":
                    out.append({"ended_id": row["id"], "ended": row["content"], "open_id": c["id"], "open": c["content"],
                                "open_progress": c["progress"], "basis": c["basis"]})
        return out


    def has_searchable_event_memories(self, include_disabled: bool = False) -> bool:
        """Phase 7 B.2: could search_event_memories (no status / category filter) return anything at all?
        Same candidate window and the same row filter as the search itself."""
        return any(self._event_searchable(m, None, include_disabled)
                   for m in self.list_event_memories(limit=self.search_window()))


    def update_event_memory(
        self,
        memory_id: int,
        content: str | None = None,
        category: str | None = None,
        happened_at: str | None = None,
        valid_until: str | None = None,
        status: str | None = None,
        importance: float | None = None,
        emotional_weight: float | None = None,
        forget_weight: float | None = None,
        source_message_ids: list[int] | None = None,
    ) -> None:
        current = self.get_event_memory(memory_id)
        if not current:
            raise ValueError(f"Event memory not found: {memory_id}")
        self.execute(
            """
            UPDATE event_memories
            SET content = ?, category = ?, happened_at = ?, valid_until = ?, status = ?,
                importance = ?, emotional_weight = ?, forget_weight = ?, source_message_ids = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                content if content is not None else current["content"],
                category if category is not None else current["category"],
                happened_at if happened_at is not None else current.get("happened_at"),
                valid_until if valid_until is not None else current.get("valid_until"),
                status if status is not None else current["status"],
                float(importance) if importance is not None else current["importance"],
                float(emotional_weight) if emotional_weight is not None else current["emotional_weight"],
                float(forget_weight) if forget_weight is not None else current["forget_weight"],
                self.to_json(source_message_ids) if source_message_ids is not None else self.to_json(current.get("source_message_ids", [])),
                self.now(),
                memory_id,
            ),
        )


    def reinforce_event_memory(
        self,
        memory_id: int,
        importance_delta: float = 0.3,
        emotional_delta: float = 0.1,
        forget_delta: float = 0.8,
        content: str | None = None,
    ) -> dict[str, Any]:
        current = self.get_event_memory(memory_id)
        if not current:
            raise ValueError(f"Event memory not found: {memory_id}")
        self.execute(
            """
            UPDATE event_memories
            SET content = ?,
                importance = importance + ?,
                emotional_weight = emotional_weight + ?,
                forget_weight = forget_weight + ?,
                mention_count = mention_count + 1,
                recall_count = recall_count + 1,
                last_recalled_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                content or current["content"],
                float(importance_delta),
                float(emotional_delta),
                float(forget_delta),
                self.now(),
                self.now(),
                memory_id,
            ),
        )
        return self.get_event_memory(memory_id)


    def _check_related_event_overwrite(
        self,
        memory_id: int,
        *,
        content: str,
        kind: str,
        event_time: str | None,
        progress: str | None,
        user_text: str | None,
    ) -> dict[str, Any] | None:
        """Guard save_event_memory(related_to=<id>) against silently wiping out a planned/dated event.

        related_to replaces the target memory's content with `content`. Passing kind="fact"/"background"
        or dropping the original event's core topic is rejected with an actionable message so the caller
        either writes a merged summary or saves the new fact separately.
        """
        target = self.get_event_memory(memory_id)
        if not target or target.get("status") != "active":
            return None
        if target.get("kind") != "event" or not (target.get("progress") == "planned" or target.get("event_time")):
            return None
        orig = target["content"]
        if kind != "event":
            return {
                "action": "rejected",
                "reason": "related_to_kind_mismatch",
                "memory": target,
                "candidates": [],
                "note": (
                    f"没有保存：related_to 会用 summary 整体覆盖原记忆，不能用 kind={kind} 覆盖计划中的事件"
                    f"（原事件：{orig}）。如果要保存独立长期事实，请不传 related_to（若返回候选再传 new_event=true）"
                    "另存一条，或改用 remember_profile_fact；如果确实是更新该事件，请用 kind=event 并在 summary 里"
                    "把原事件主题/时间与新信息合并写全。"
                ),
            }
        from ai.memory_model import _bigrams, dropped_time_details, mentions_topic, recall_terms

        shared_terms = recall_terms(content, orig)
        ascii_overlap = {
            g for g in _bigrams(content) & _bigrams(orig)
            if g.isascii() and not g.isdigit() and g not in ("eve", "violet")
        }
        overlap = len(shared_terms) + len(ascii_overlap)
        progress_changing = progress in ("planned", "ongoing", "done", "cancelled") and progress != target.get("progress")
        keeps_topic = (
            (overlap >= 1 and mentions_topic(content, orig))
            or overlap >= 3
            or (progress_changing and overlap >= 1)
        )
        if not keeps_topic and event_time and event_time != target.get("event_time") and user_text:
            # Preserve phase 9.1.1 date-update behaviour when the user's turn references the original event
            # and apply_event_update will carry the dropped original date/clock back onto the content.
            if recall_terms(user_text, orig) and dropped_time_details(orig, content, user_text, event_time):
                keeps_topic = True
        if not keeps_topic:
            return {
                "action": "rejected",
                "reason": "related_to_drops_event_topic",
                "memory": target,
                "candidates": [],
                "note": (
                    f"没有保存：related_to 会用 summary 整体覆盖原记忆，但这次的 summary 丢失了原事件的核心主题"
                    f"（原事件：{orig}）。如果是同一件事的新进展或补充，请在 summary 里保留原事件主题和时间、"
                    "与新信息合并写全；如果是另一件事或独立的长期事实，请不要传 related_to，改用 new_event=true 另存"
                    "或用 remember_profile_fact。"
                ),
            }
        return None


    def save_event_memory(
        self,
        content: str,
        category: str = "general",
        kind: str = "event",
        progress: str | None = None,
        happened_at: str | None = None,
        event_time: str | None = None,
        valid_until: str | None = None,
        importance: float = 1.0,
        emotional_weight: float = 1.0,
        event_key: str | None = None,
        related_to: int | None = None,
        new_event: bool = False,
        source_turn_id: str | None = None,
        confidence: float = 1.0,
        candidate_min_similarity: float | None = None,
        decided: dict[int, tuple] | None = None,
        source_message_id: int | None = None,
        preserve_details: str | None = None,
    ) -> dict[str, Any]:
        """preserve_details (phase 9.1.1): the user's words of this turn, when a model wrote it -- an update of an
        existing memory then keeps the dates / clock times the old text had (see apply_event_update)."""
        from ai.memory_model import ENDED_PROGRESS, default_valid_until, event_deadline, parse_time

        content = (content or "").strip()
        if not content:
            raise ValueError("content is empty")
        norm = self.normalize_text(content)

        # 1) idempotent retries of the same background job
        if source_turn_id:
            for row in self.fetch_all(
                "SELECT * FROM event_memories WHERE source_turn_id = ? AND status != 'deleted'", (source_turn_id,)
            ):
                if self.normalize_text(row["content"]) == norm:
                    return {"action": "already_saved", "memory": self._decode_event_memory_row(row), "candidates": []}

        # 2) explicit link to an existing memory
        if related_to is not None:
            rejected = self._check_related_event_overwrite(
                int(related_to), content=content, kind=kind, event_time=event_time,
                progress=progress, user_text=preserve_details,
            )
            if rejected is not None:
                return rejected
            memory = self.apply_event_update(
                int(related_to), content=content, progress=progress, event_time=event_time,
                valid_until=valid_until, importance=importance, source="user", source_turn_id=source_turn_id,
                reason="linked by memory agent", record_user_mention=True, source_message_id=source_message_id,
                preserve_details=preserve_details,
            )
            return {"action": "updated", "memory": memory, "candidates": []}

        # 3) the same event_key means the same (still open) event
        if event_key:
            same = self.fetch_one(
                """
                SELECT * FROM event_memories
                WHERE event_key = ? AND status != 'deleted' AND progress NOT IN ('done', 'cancelled')
                ORDER BY id DESC LIMIT 1
                """,
                (event_key,),
            )
            if same:
                memory = self.apply_event_update(
                    same["id"], content=content, progress=progress, event_time=event_time, valid_until=valid_until,
                    importance=importance, source="user", source_turn_id=source_turn_id,
                    reason=f"same event_key {event_key}", record_user_mention=True, source_message_id=source_message_id,
                    preserve_details=preserve_details,
                )
                return {"action": "updated_by_key", "memory": memory, "candidates": []}

        # 4) exact repetition: the user mentioned the same thing again
        for row in self.fetch_all("SELECT * FROM event_memories WHERE status != 'deleted'"):
            if self.normalize_text(row["content"]) == norm:
                memory = self.record_user_mention(row["id"], importance=importance)
                return {"action": "reinforced", "memory": memory, "candidates": []}

        # 5) similar memories exist: ask for an explicit decision instead of guessing.
        #    decided (phase 7 B.6.1): the candidates the deciding model was shown in its current run, as
        #    {id: event_candidate_fingerprint}. With it, new_event=True only passes candidates in it that have
        #    not changed since; anything new or changed is asked again. decided=None keeps the plain rule for
        #    code that decided by itself (no model involved).
        if not new_event or decided is not None:
            candidates = self.event_link_candidates(content, candidate_min_similarity)
            if new_event:
                undecided = [c["id"] for c in candidates
                             if decided.get(c["id"]) != self.event_candidate_fingerprint(c)]
                if undecided:
                    return {"action": "needs_decision", "memory": None, "candidates": candidates,
                            "undecided_ids": undecided}
            elif candidates:
                return {"action": "needs_decision", "memory": None, "candidates": candidates,
                        "undecided_ids": [c["id"] for c in candidates]}

        # 6) new memory
        if progress is None:
            progress = "na" if kind in ("fact", "background") else "unknown"
        if valid_until is None:
            valid_until = default_valid_until(kind, progress, event_time)
        if progress == "planned" and event_time and event_deadline(event_time) and event_deadline(event_time) < parse_time(self.now()):
            progress = "unknown"
        memory_id = self.add_event_memory(
            content=content, category=category, happened_at=happened_at, valid_until=valid_until,
            importance=importance, emotional_weight=emotional_weight, kind=kind, progress=progress,
            event_time=event_time, event_key=event_key, source_turn_id=source_turn_id, confidence=confidence,
            source_message_ids=[int(source_message_id)] if source_message_id is not None else None,
        )
        if progress in ENDED_PROGRESS:
            self.execute("UPDATE event_memories SET last_user_mention_at = ? WHERE id = ?", (self.now(), memory_id))
        return {"action": "created", "memory": self.get_event_memory(memory_id), "candidates": []}


    def save_event_memory_dedup(
        self,
        content: str,
        category: str = "general",
        happened_at: str | None = None,
        valid_until: str | None = None,
        importance: float = 1.0,
        emotional_weight: float = 1.0,
        source_message_ids: list[int] | None = None,
        duplicate_threshold: float = 0.72,
    ) -> dict[str, Any]:
        """Backward-compatible wrapper. No longer merges by similarity (see save_event_memory)."""
        result = self.save_event_memory(
            content=content, category=category, happened_at=happened_at, valid_until=valid_until,
            importance=importance, emotional_weight=emotional_weight,
        )
        result.setdefault("matched_similarity", None)
        return result


    def apply_event_update(
        self,
        memory_id: int,
        content: str | None = None,
        progress: str | None = None,
        event_time: str | None = None,
        valid_until: str | None = None,
        importance: float | None = None,
        source: str = "user",
        source_turn_id: str | None = None,
        reason: str | None = None,
        record_user_mention: bool = False,
        action: str = "update",
        source_message_id: int | None = None,
        preserve_details: str | None = None,
    ) -> dict[str, Any]:
        """Change content / progress / time of one memory, keeping a revision record.

        source_message_id (phase 9.1): the user message this change is based on, appended to source_message_ids.
        Phase 9.1.1 (D-P91-1): a date-only event_time never replaces a known clock time of the same day. With
        preserve_details (the user's words of a model-written change) a new text that drops a date / clock time of the
        old one gets it back ("（原记录：下午15:00）"), and a text whose date / clock contradicts the stored event_time
        is refused (EventTimeMismatch) -- dashboard edits pass None and are taken as written."""
        from ai.memory_model import (ENDED_PROGRESS, EVENT_PROGRESS, EventTimeMismatch, default_valid_until,
                                     dropped_time_details, precise_time_kept, time_mismatch)

        current = self.get_event_memory(memory_id)
        if not current or current.get("status") == "deleted":
            raise ValueError(f"Event memory not found: {memory_id}")
        if progress is not None and progress not in EVENT_PROGRESS:
            raise ValueError(f"Invalid event progress: {progress}")
        now = self.now()
        new_content = content.strip() if content else current["content"]
        event_time = precise_time_kept(current.get("event_time"), event_time)
        kept_details: list[str] = []
        if preserve_details is not None and content:
            kept_details = dropped_time_details(current["content"], new_content, preserve_details, event_time)
            if kept_details:
                new_content = f"{new_content}（原记录：{'、'.join(kept_details)}）"
                reason = f"{reason or ''}；保留原有细节：{'、'.join(kept_details)}".lstrip("；")
            problem = time_mismatch(new_content, event_time or current.get("event_time"))
            if problem:
                raise EventTimeMismatch(problem)
        new_progress = progress or current.get("progress")
        new_kind = current.get("kind")
        if progress and progress not in ("na",) and new_kind in ("legacy", "background"):
            new_kind = "event"
        new_valid = valid_until or current.get("valid_until")
        if progress in ENDED_PROGRESS and progress != current.get("progress"):
            new_valid = valid_until or default_valid_until("event", progress, event_time or current.get("event_time"))
        new_importance = current["importance"]
        if importance is not None:
            new_importance = max(float(current["importance"]), float(importance))
        sources = [int(i) for i in current.get("source_message_ids") or [] if isinstance(i, int)]
        if source_message_id is not None and int(source_message_id) not in sources:
            sources = (sources + [int(source_message_id)])[-20:]
        self.execute(
            """
            UPDATE event_memories
            SET content = ?, progress = ?, kind = ?, event_time = COALESCE(?, event_time), valid_until = ?,
                source_message_ids = ?,
                importance = ?, status = CASE WHEN status = 'deleted' THEN status ELSE 'active' END,
                progress_updated_at = CASE WHEN ? != progress THEN ? ELSE progress_updated_at END,
                last_user_mention_at = CASE WHEN ? THEN ? ELSE last_user_mention_at END,
                mention_count = mention_count + CASE WHEN ? THEN 1 ELSE 0 END,
                updated_at = ?
            WHERE id = ?
            """,
            (
                new_content, new_progress, new_kind, event_time, new_valid, self.to_json(sources), new_importance,
                new_progress, now,
                1 if record_user_mention else 0, now,
                1 if record_user_mention else 0,
                now, memory_id,
            ),
        )
        if event_time and event_time != current.get("event_time"):
            # phase 9.1.1: the revision table has no time column; the change is kept in the reason, not lost
            reason = f"{reason or ''}；时间 {current.get('event_time') or '无'} → {event_time}".lstrip("；")
        self.add_memory_revision(
            "event_memories", memory_id, action,
            old_content=current["content"], new_content=new_content,
            old_progress=current.get("progress"), new_progress=new_progress,
            reason=reason, source=source, source_turn_id=source_turn_id,
        )
        memory = self.get_event_memory(memory_id)
        if kept_details:
            memory["details_kept"] = kept_details
        return memory


    def update_event_progress(
        self,
        memory_id: int,
        progress: str,
        content: str | None = None,
        reason: str | None = None,
        source: str = "user",
        source_turn_id: str | None = None,
        source_message_id: int | None = None,
        preserve_details: str | None = None,
    ) -> dict[str, Any]:
        return self.apply_event_update(
            memory_id, content=content, progress=progress, reason=reason, source=source,
            source_turn_id=source_turn_id, record_user_mention=(source == "user"), action="progress",
            source_message_id=source_message_id, preserve_details=preserve_details,
        )


    def correct_event_memory(
        self,
        memory_id: int,
        content: str,
        reason: str | None = None,
        progress: str | None = None,
        source_turn_id: str | None = None,
        source: str = "user_correction",
        source_message_id: int | None = None,
    ) -> dict[str, Any]:
        """The user said Violet remembered something wrong: replace it, keep the old text in revisions.

        source="user_confirmed" (phase 9.1): the correction quotes the user's own words, so the memory now counts as
        confirmed by the user (see confirmed_by_user)."""
        memory = self.apply_event_update(
            memory_id, content=content, progress=progress, reason=reason, source=source,
            source_turn_id=source_turn_id, record_user_mention=True, action="correct",
            source_message_id=source_message_id,
        )
        self.execute("UPDATE event_memories SET confidence = 1.0 WHERE id = ?", (memory_id,))
        return self.get_event_memory(memory_id)


    def retract_event_memory(self, memory_id: int, reason: str | None = None, source_turn_id: str | None = None,
                             source: str = "user_correction") -> dict[str, Any]:
        current = self.get_event_memory(memory_id)
        if not current:
            raise ValueError(f"Event memory not found: {memory_id}")
        self.execute("UPDATE event_memories SET status = 'deleted', updated_at = ? WHERE id = ?", (self.now(), memory_id))
        self.add_memory_revision(
            "event_memories", memory_id, "retract", old_content=current["content"], new_content=None,
            old_progress=current.get("progress"), new_progress=current.get("progress"),
            reason=reason, source=source, source_turn_id=source_turn_id,
        )
        return self.get_event_memory(memory_id)


    def record_user_mention(self, memory_id: int, importance: float | None = None) -> dict[str, Any]:
        """The user brought this memory up again. Importance only changes with explicit new information."""
        current = self.get_event_memory(memory_id)
        if not current:
            raise ValueError(f"Event memory not found: {memory_id}")
        new_importance = current["importance"]
        if importance is not None and float(importance) > float(current["importance"]):
            new_importance = float(importance)
        new_forget = max(float(current["forget_weight"]), new_importance + float(current["emotional_weight"]) * 0.5)
        now = self.now()
        self.execute(
            """
            UPDATE event_memories
            SET mention_count = mention_count + 1, last_user_mention_at = ?, importance = ?,
                forget_weight = ?, status = CASE WHEN status = 'deleted' THEN status ELSE 'active' END,
                updated_at = ?
            WHERE id = ?
            """,
            (now, new_importance, new_forget, now, memory_id),
        )
        return self.get_event_memory(memory_id)


    def mark_event_memory_recalled(self, memory_id: int, weight_bonus: float = 0.0) -> None:
        """Bookkeeping only: being retrieved does not make a memory more important.

        weight_bonus is kept for backward compatibility and defaults to 0.
        """
        self.execute(
            """
            UPDATE event_memories
            SET recall_count = recall_count + 1,
                forget_weight = forget_weight + ?,
                last_recalled_at = ?
            WHERE id = ?
            """,
            (float(weight_bonus), self.now(), memory_id),
        )


    def refresh_event_states(self) -> dict[str, int]:
        """Apply time: planned events whose time passed become 'unknown' (never 'done');
        active memories past valid_until become 'expired'."""
        now = self.now()
        rows = self.fetch_all(
            "SELECT id, event_time, valid_until, progress, status FROM event_memories WHERE status != 'deleted'"
        )
        from ai.memory_model import event_deadline, parse_time
        now_dt = parse_time(now)
        unknown_ids, expired_ids = [], []
        for row in rows:
            event_time = event_deadline(row.get("event_time"))     # a date-only time passes at the end of that day
            if row["progress"] == "planned" and event_time and event_time < now_dt:
                unknown_ids.append(row["id"])
            valid_until = parse_time(row.get("valid_until"))
            if row["status"] == "active" and valid_until and valid_until < now_dt:
                expired_ids.append(row["id"])
        for memory_id in unknown_ids:
            self.execute(
                "UPDATE event_memories SET progress = 'unknown', progress_updated_at = ? WHERE id = ? AND progress = 'planned'",
                (now, memory_id),
            )
            self.add_memory_revision("event_memories", memory_id, "progress", old_progress="planned",
                                     new_progress="unknown", reason="event time passed without news", source="system")
        for memory_id in expired_ids:
            self.execute("UPDATE event_memories SET status = 'expired' WHERE id = ? AND status = 'active'", (memory_id,))
        return {"progress_unknown": len(unknown_ids), "expired_by_validity": len(expired_ids)}


    def decay_event_memories(
        self,
        decay: float = 0.05,
        expire_below: float = 0.8,
        archive_below: float = 0.35,
        forget_below: float = 0.12,
        delete_below: float = 0.03,
        event_category_decay: float = 0.12,
    ) -> dict[str, int]:
        now = self.now()
        refreshed = self.refresh_event_states()
        # category='event' 的记忆遗忘更快；长期事实（kind='fact'）不随时间衰减
        self.execute(
            """
            UPDATE event_memories
            SET forget_weight = MAX(0, forget_weight - ?), updated_at = ?
            WHERE status IN ('active', 'expired', 'archived', 'forgotten')
              AND category = 'event' AND kind != 'fact'
            """,
            (float(event_category_decay), now),
        )
        self.execute(
            """
            UPDATE event_memories
            SET forget_weight = MAX(0, forget_weight - ?), updated_at = ?
            WHERE status IN ('active', 'expired', 'archived', 'forgotten')
              AND category != 'event' AND kind != 'fact'
            """,
            (float(decay), now),
        )
        expired = self.execute(
            """
            UPDATE event_memories
            SET status = 'expired', updated_at = ?
            WHERE status = 'active' AND forget_weight < ?
            """,
            (now, float(expire_below)),
        ).rowcount
        archived = self.execute(
            """
            UPDATE event_memories
            SET status = 'archived', updated_at = ?
            WHERE status = 'expired' AND forget_weight < ?
            """,
            (now, float(archive_below)),
        ).rowcount
        # Phase 9.1: an important or emotionally strong memory (importance or emotional_weight >= the threshold) stays
        # 'archived' (很久以前) at worst -- a shared experience is not shown as 印象很模糊 after five weeks.
        from ai.settings import env_float
        keep_clear = env_float("VIOLET_MEMORY_KEEP_CLEAR_WEIGHT", 3.0)
        forgotten = self.execute(
            """
            UPDATE event_memories
            SET status = 'forgotten', updated_at = ?
            WHERE status = 'archived' AND forget_weight < ? AND importance < ? AND emotional_weight < ?
            """,
            (now, float(forget_below), keep_clear, keep_clear),
        ).rowcount
        # Phase 9.1 (A1): time never deletes. 'forgotten' is the floor: still searchable, labelled 印象很模糊.
        # 'deleted' is reserved for a user / dashboard retraction, which always leaves a revision row; it used to
        # be reached here after ~2-4 weeks, indistinguishable from a deletion by the user. delete_below is
        # accepted for compatibility and ignored.
        return {"expired": expired + refreshed["expired_by_validity"], "archived": archived, "forgotten": forgotten,
                "deleted": 0, "progress_unknown": refreshed["progress_unknown"]}


    def set_event_memory_enabled(self, memory_id: int, enabled: bool) -> dict[str, Any] | None:
        self.execute("UPDATE event_memories SET use_in_context = ?, updated_at = ? WHERE id = ?",
                     (1 if enabled else 0, self.now(), memory_id))
        return self.get_event_memory(memory_id)


    def list_event_memories_by_ids(self, ids: Iterable[int]) -> list[dict[str, Any]]:
        ids = [int(i) for i in ids]
        if not ids:
            return []
        placeholders = ", ".join("?" for _ in ids)
        rows = self.fetch_all(f"SELECT * FROM event_memories WHERE id IN ({placeholders})", ids)
        return [self._decode_event_memory_row(row) for row in rows]


    def list_recent_event_memories(
        self,
        kinds: Iterable[str] | None = None,
        include_ended: bool = True,
        limit: int = 20,
        include_disabled: bool = False,
    ) -> list[dict[str, Any]]:
        """Most recently created/changed non-deleted memories (independent of decay weight)."""
        clauses = ["status != 'deleted'"]
        if not include_disabled:
            clauses.append("use_in_context = 1")
        params: list[Any] = []
        kinds = list(kinds or [])
        if kinds:
            clauses.append(f"kind IN ({', '.join('?' for _ in kinds)})")
            params.extend(kinds)
        if not include_ended:
            clauses.append("progress NOT IN ('done', 'cancelled')")
        rows = self.fetch_all(
            f"""
            SELECT * FROM event_memories WHERE {' AND '.join(clauses)}
            ORDER BY COALESCE(progress_updated_at, created_at) DESC, id DESC
            LIMIT ?
            """,
            (*params, limit),
        )
        return [self._decode_event_memory_row(row) for row in rows]


    def add_memory_revision(
        self,
        memory_table: str,
        memory_id: int,
        action: str,
        old_content: str | None = None,
        new_content: str | None = None,
        old_progress: str | None = None,
        new_progress: str | None = None,
        reason: str | None = None,
        source: str | None = None,
        source_turn_id: str | None = None,
    ) -> int:
        cursor = self.execute(
            """
            INSERT INTO memory_revisions
            (memory_table, memory_id, action, old_content, new_content, old_progress, new_progress,
             reason, source, source_turn_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (memory_table, memory_id, action, old_content, new_content, old_progress, new_progress,
             reason, source, source_turn_id, self.now()),
        )
        return int(cursor.lastrowid)


    def confirmed_by_user(self, memory_table: str, memory_id: int) -> bool:
        row = self.fetch_one(
            f"SELECT 1 FROM memory_revisions WHERE memory_table = ? AND memory_id = ? AND action != 'retract' "
            f"AND source IN ({', '.join('?' for _ in self.CONFIRMED_REVISION_SOURCES)}) LIMIT 1",
            (memory_table, int(memory_id), *self.CONFIRMED_REVISION_SOURCES))
        return row is not None


    def list_memory_revisions(self, memory_table: str, memory_id: int) -> list[dict[str, Any]]:
        return self.fetch_all(
            "SELECT * FROM memory_revisions WHERE memory_table = ? AND memory_id = ? ORDER BY id",
            (memory_table, memory_id),
        )

