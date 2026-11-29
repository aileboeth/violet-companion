"""VioletDatabase schema operations."""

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


class SchemaMixin:
    _EVENT_MEMORY_COLUMNS = (
        ("kind", "TEXT NOT NULL DEFAULT 'legacy'"),
        ("progress", "TEXT NOT NULL DEFAULT 'unknown'"),
        ("event_time", "TEXT"),
        ("event_key", "TEXT"),
        ("source_turn_id", "TEXT"),
        ("progress_updated_at", "TEXT"),
        ("last_user_mention_at", "TEXT"),
        ("confidence", "REAL NOT NULL DEFAULT 1.0"),
        # Phase 3: the user can forbid a memory from being used in model context.
        ("use_in_context", "INTEGER NOT NULL DEFAULT 1"),
        # Phase 9.2.1: how settled a future event is -- NULL (older rows / not said), plan, conditional (with the
        # condition, still open), wish. A conditional or wished event is never "planned" until the user settles it.
        ("intent_level", "TEXT"),
        ("intent_condition", "TEXT"),
    )


    def _ensure_column(self, table: str, column: str, ddl: str) -> bool:
        """True when the column was added now."""
        existing = {row[1] for row in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in existing:
            self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            return True
        return False


    def _initialize_schema_locked(self) -> None:
        self._create_tables_locked()
        for column, ddl in self._EVENT_MEMORY_COLUMNS:
            self._ensure_column("event_memories", column, ddl)
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_event_memories_event_key ON event_memories(event_key)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_event_memories_source_turn ON event_memories(source_turn_id)")
        # Phase 9.4 (real run cys-p94-sched-r1): what each attempt of a memory job really wrote and why it stopped
        # (JSON; NULL on older rows = nothing recorded). The status column keeps its meaning.
        self._ensure_column("memory_jobs", "progress", "TEXT")
        # Phase 9.4.1: the timetable (ai/schedule/schema.py; mirrored in migrations/phase94_up.sql)
        from ai.schedule import schema as schedule_schema
        schedule_schema.apply(self.conn)
        # Phase 10: which chat channel a message came from / went to (NULL on older rows = WeChat, the only channel
        # there was), the platform sender, and the owner's bound accounts (migrations/phase10_up.sql)
        for table in ("messages", "inbound_messages", "outbound_messages"):
            self._ensure_column(table, "channel", "TEXT")
        for table in ("inbound_messages", "outbound_messages"):
            self._ensure_column(table, "peer_id", "TEXT")
        # 2026-10-30: which bound account a message of the owner's chat came from / went to (the history page lists
        # them by QQ name and number; an account made an admin takes its messages along). Older rows: from the inbox /
        # outbox, once.
        if self._ensure_column("messages", "peer_id", "TEXT"):
            self.conn.execute("UPDATE messages SET peer_id = (SELECT i.peer_id FROM inbound_messages i WHERE "
                              "i.stored_message_id = messages.id AND i.peer_id IS NOT NULL LIMIT 1) WHERE peer_id IS NULL")
            self.conn.execute("UPDATE messages SET peer_id = (SELECT o.peer_id FROM outbound_messages o WHERE "
                              "o.message_id = messages.id AND o.peer_id IS NOT NULL LIMIT 1) WHERE peer_id IS NULL")
        # 2026-11-11: what she looked up with tools after one of the owner's messages (ai/chat.tool_notes_from), kept
        # with that message so the next turns still see it
        self._ensure_column("messages", "tool_notes", "TEXT")
        from ai.channels.identity import SCHEMA as channel_schema
        self.conn.executescript(channel_schema)
        # 2026-10-29: Violet's social life (QQ groups, other people) in its own tables -- ai/social/store.py
        from ai.social.store import SCHEMA as social_schema
        self.conn.executescript(social_schema)
        # 2026-10-30: how she talks in a group / with a person (the social decision's remember.style)
        self._ensure_column("social_people", "style", "TEXT")
        self._ensure_column("social_conversations", "style", "TEXT")
        # 2026-11-10: a QQ group's owner / admins are marked in her chat log (SocialStore.add_message)
        self._ensure_column("social_messages", "sender_role", "TEXT")
        # 0.7.9: her sticker collection (ai/stickers.py)
        from ai.stickers import SCHEMA as sticker_schema, migrate_legacy_marks
        self.conn.executescript(sticker_schema)
        self._ensure_column("stickers", "auto_flag", "TEXT")
        self._ensure_column("stickers", "admin_override", "INTEGER NOT NULL DEFAULT 0")
        migrate_legacy_marks(self.conn)
        # 2026-10-30: tokens of every model call (ai/usage.py)
        from ai.usage import SCHEMA as usage_schema
        self.conn.executescript(usage_schema)
        # 2026-10-30: what waits for the owner's approval (ai/permissions.py)
        from ai.permissions import SCHEMA as approval_schema
        self.conn.executescript(approval_schema)
        # 2026-10-30: her own mood (ai/mood.py)
        from ai.mood import SCHEMA as mood_schema
        self.conn.executescript(mood_schema)
        # 2026-11-26 (phase 2): upfront multi-act adaptable outline & next-turn director brief on story_arcs
        self._ensure_column("story_arcs", "outline", "TEXT NOT NULL DEFAULT '{}'")
        self._ensure_column("story_arcs", "current_act", "INTEGER NOT NULL DEFAULT 1")
        self._ensure_column("story_arcs", "next_turn_brief", "TEXT NOT NULL DEFAULT ''")
        self.conn.commit()


    def _create_tables_locked(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                direction TEXT NOT NULL CHECK (direction IN ('incoming', 'outgoing')),
                message_type TEXT NOT NULL CHECK (message_type IN ('text', 'image', 'file', 'voice', 'video')),
                content TEXT,
                media_id TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS message_stats (
                key TEXT PRIMARY KEY,
                value INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            INSERT OR IGNORE INTO message_stats (key, value, updated_at)
            VALUES ('received_count', 0, datetime('now'));

            INSERT OR IGNORE INTO message_stats (key, value, updated_at)
            VALUES ('sent_count', 0, datetime('now'));

            CREATE INDEX IF NOT EXISTS idx_messages_created_at ON messages(created_at);
            CREATE INDEX IF NOT EXISTS idx_messages_role ON messages(role);
            CREATE INDEX IF NOT EXISTS idx_messages_type ON messages(message_type);
            CREATE INDEX IF NOT EXISTS idx_messages_media_id ON messages(media_id);

            CREATE TABLE IF NOT EXISTS task_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL CHECK (status IN ('pending_info', 'completed', 'failed', 'cancelled')),
                task_name TEXT NOT NULL,
                task_description TEXT NOT NULL,
                task_info TEXT,
                last_question TEXT,
                result TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_message_at TEXT,
                completed_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_task_sessions_status ON task_sessions(status);
            CREATE INDEX IF NOT EXISTS idx_task_sessions_updated_at ON task_sessions(updated_at);
            CREATE INDEX IF NOT EXISTS idx_task_sessions_last_message_at ON task_sessions(last_message_at);

            CREATE TABLE IF NOT EXISTS event_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'general',
                happened_at TEXT,
                valid_until TEXT,
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'expired', 'archived', 'forgotten', 'deleted')),
                importance REAL NOT NULL DEFAULT 1.0,
                emotional_weight REAL NOT NULL DEFAULT 1.0,
                recall_count INTEGER NOT NULL DEFAULT 1,
                mention_count INTEGER NOT NULL DEFAULT 1,
                forget_weight REAL NOT NULL DEFAULT 1.0,
                source_message_ids TEXT,
                last_recalled_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_event_memories_status ON event_memories(status);
            CREATE INDEX IF NOT EXISTS idx_event_memories_category ON event_memories(category);
            CREATE INDEX IF NOT EXISTS idx_event_memories_happened_at ON event_memories(happened_at);
            CREATE INDEX IF NOT EXISTS idx_event_memories_valid_until ON event_memories(valid_until);
            CREATE INDEX IF NOT EXISTS idx_event_memories_forget_weight ON event_memories(forget_weight);

            CREATE TABLE IF NOT EXISTS core_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                memory_key TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL,
                content TEXT NOT NULL,
                priority INTEGER NOT NULL DEFAULT 3,
                confidence REAL NOT NULL DEFAULT 1.0,
                source TEXT NOT NULL DEFAULT 'memory_agent',
                mention_count INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_core_memories_category ON core_memories(category);
            CREATE INDEX IF NOT EXISTS idx_core_memories_priority ON core_memories(priority);

            CREATE TABLE IF NOT EXISTS proactive_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('planned', 'skipped', 'sent', 'task_started', 'failed')),
                action_type TEXT NOT NULL DEFAULT 'none',
                reason TEXT,
                decision TEXT,
                task_id INTEGER,
                sent_messages TEXT,
                metadata TEXT,
                scheduled_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_proactive_events_created_at ON proactive_events(created_at);
            CREATE INDEX IF NOT EXISTS idx_proactive_events_status ON proactive_events(status);
            CREATE INDEX IF NOT EXISTS idx_proactive_events_event_type ON proactive_events(event_type);

            CREATE TABLE IF NOT EXISTS proactive_settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TEXT NOT NULL
            );

            -- Durable inbox: one row per received WeChat item, written before the
            -- poll cursor is committed. dedup_key makes redelivery idempotent.
            CREATE TABLE IF NOT EXISTS inbound_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dedup_key TEXT NOT NULL UNIQUE,
                wx_message_id TEXT,
                item_index INTEGER NOT NULL DEFAULT 0,
                item_type INTEGER,
                content TEXT,
                status TEXT NOT NULL,
                turn_id TEXT,
                stored_message_id INTEGER,
                attempts INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                received_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_inbound_messages_status ON inbound_messages(status);
            CREATE INDEX IF NOT EXISTS idx_inbound_messages_received_at ON inbound_messages(received_at);

            -- Outbox: every outgoing message attempt with an explicit final status.
            CREATE TABLE IF NOT EXISTS outbound_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_id TEXT NOT NULL UNIQUE,
                origin TEXT NOT NULL,
                turn_id TEXT,
                proactive_event_id INTEGER,
                message_type TEXT NOT NULL,
                content TEXT,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                message_id INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                sent_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_outbound_messages_status ON outbound_messages(status);
            CREATE INDEX IF NOT EXISTS idx_outbound_messages_created_at ON outbound_messages(created_at);

            -- Phase 2: audit trail for memory changes (progress, corrections, retractions).
            CREATE TABLE IF NOT EXISTS memory_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                memory_table TEXT NOT NULL,
                memory_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                old_content TEXT,
                new_content TEXT,
                old_progress TEXT,
                new_progress TEXT,
                reason TEXT,
                source TEXT,
                source_turn_id TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_memory_revisions_memory ON memory_revisions(memory_table, memory_id);

            -- Phase 2: explicit reminders / follow-ups the user asked for.
            CREATE TABLE IF NOT EXISTS commitments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                content TEXT NOT NULL,
                due_at TEXT NOT NULL,
                status TEXT NOT NULL,
                evidence TEXT,
                source_turn_id TEXT,
                created_by TEXT NOT NULL DEFAULT 'user',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT,
                last_error TEXT,
                proactive_event_id INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                delivered_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_commitments_status_due ON commitments(status, due_at);

            -- Phase 2: what Violet brought up on her own, and how the user responded.
            CREATE TABLE IF NOT EXISTS topic_mentions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_key TEXT NOT NULL,
                memory_id INTEGER,
                source TEXT NOT NULL,
                proactive_event_id INTEGER,
                user_engaged INTEGER,
                created_at TEXT NOT NULL,
                evaluated_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_topic_mentions_topic ON topic_mentions(topic_key, created_at);
            CREATE INDEX IF NOT EXISTS idx_topic_mentions_memory ON topic_mentions(memory_id, created_at);

            -- Phase 2: background memory consolidation, one job per user turn.
            CREATE TABLE IF NOT EXISTS memory_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                turn_id TEXT NOT NULL UNIQUE,
                user_message TEXT NOT NULL,
                user_message_id INTEGER,
                assistant_reply TEXT,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_memory_jobs_status ON memory_jobs(status, next_attempt_at);

            -- Phase 3: structured user profile (stable facts about the user).
            CREATE TABLE IF NOT EXISTS user_profile_facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fact_key TEXT NOT NULL,
                category TEXT NOT NULL,
                value TEXT NOT NULL,
                origin TEXT NOT NULL,
                source TEXT NOT NULL,
                source_ref TEXT,
                source_message_id INTEGER,
                source_turn_id TEXT,
                evidence TEXT,
                confidence REAL NOT NULL DEFAULT 1.0,
                stated_at TEXT,
                confirmed_at TEXT,
                valid_from TEXT,
                valid_until TEXT,
                sensitivity TEXT NOT NULL DEFAULT 'normal',
                status TEXT NOT NULL,
                use_in_context INTEGER NOT NULL DEFAULT 1,
                supersedes_id INTEGER,
                superseded_by INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_profile_facts_key ON user_profile_facts(fact_key, status);
            CREATE INDEX IF NOT EXISTS idx_profile_facts_source_ref ON user_profile_facts(source_ref);

            -- Phase 3: short-lived situations ("today at home"), never mixed with facts.
            CREATE TABLE IF NOT EXISTS user_situations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                value TEXT NOT NULL,
                source TEXT NOT NULL,
                evidence TEXT,
                source_turn_id TEXT,
                confidence REAL NOT NULL DEFAULT 1.0,
                observed_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                sensitivity TEXT NOT NULL DEFAULT 'normal',
                status TEXT NOT NULL,
                use_in_context INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_user_situations_kind ON user_situations(kind, status);

            -- Phase 3: how the user likes to be talked to (explicit beats implicit).
            CREATE TABLE IF NOT EXISTS interaction_preferences (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pref_key TEXT NOT NULL,
                value TEXT NOT NULL,
                origin TEXT NOT NULL,
                evidence TEXT,
                source_turn_id TEXT,
                confidence REAL NOT NULL DEFAULT 1.0,
                observations INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_interaction_preferences_key ON interaction_preferences(pref_key, status);

            CREATE TABLE IF NOT EXISTS preference_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pref_key TEXT NOT NULL,
                value TEXT NOT NULL,
                source TEXT NOT NULL,
                turn_id TEXT,
                observed_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_preference_observations_key ON preference_observations(pref_key, observed_at);

            -- Phase 3: optional get-to-know-you questions and their outcome.
            CREATE TABLE IF NOT EXISTS profile_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fact_key TEXT NOT NULL,
                outcome TEXT NOT NULL,
                turn_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_profile_questions_key ON profile_questions(fact_key, outcome);

            -- Phase 4: loaded versions of the hand-edited persona core (audit only).
            CREATE TABLE IF NOT EXISTS persona_core_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version TEXT NOT NULL,
                sha256 TEXT NOT NULL UNIQUE,
                content TEXT NOT NULL,
                loaded_at TEXT NOT NULL
            );

            -- Phase 4: slowly changing preferences / temporary interests / opinions of Violet.
            CREATE TABLE IF NOT EXISTS persona_dynamic (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                aspect_key TEXT NOT NULL,
                category TEXT NOT NULL,
                value TEXT NOT NULL,
                previous_value TEXT,
                reason TEXT NOT NULL,
                related_event_ids TEXT,
                evidence_kind TEXT NOT NULL,
                status TEXT NOT NULL,
                requires_review INTEGER NOT NULL DEFAULT 0,
                valid_until TEXT,
                decided_by TEXT,
                decided_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_persona_dynamic_aspect ON persona_dynamic(aspect_key, status);

            -- Phase 4: Violet's virtual life. Thread / plan / event statuses are separate vocabularies.
            CREATE TABLE IF NOT EXISTS life_threads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                thread_key TEXT NOT NULL UNIQUE,
                interest_key TEXT NOT NULL,
                title TEXT NOT NULL,
                item TEXT,
                status TEXT NOT NULL,
                progress_steps INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                last_progress_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_life_threads_status ON life_threads(status);

            CREATE TABLE IF NOT EXISTS life_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                thread_id INTEGER NOT NULL,
                content TEXT NOT NULL,
                planned_for TEXT NOT NULL,
                status TEXT NOT NULL,
                source TEXT NOT NULL,
                resolution_event_id INTEGER,
                resolved_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_life_plans_status ON life_plans(status, planned_for);

            CREATE TABLE IF NOT EXISTS life_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid TEXT NOT NULL UNIQUE,
                thread_id INTEGER,
                plan_id INTEGER,
                event_type TEXT NOT NULL,
                content TEXT NOT NULL,
                planned_at TEXT,
                occurred_at TEXT NOT NULL,
                duration_minutes INTEGER NOT NULL DEFAULT 60,
                status TEXT NOT NULL,
                source TEXT NOT NULL,
                source_detail TEXT,
                related_event_id INTEGER,
                is_virtual INTEGER NOT NULL DEFAULT 1,
                shared_with_user_at TEXT,
                share_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_life_events_occurred ON life_events(occurred_at);
            CREATE INDEX IF NOT EXISTS idx_life_events_thread ON life_events(thread_id, occurred_at);

            CREATE TABLE IF NOT EXISTS life_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity TEXT NOT NULL,
                entity_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                old_value TEXT,
                new_value TEXT,
                reason TEXT,
                actor TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_life_revisions_entity ON life_revisions(entity, entity_id);

            -- One row per local day: the life engine never runs twice for the same day (restart-safe).
            CREATE TABLE IF NOT EXISTS life_engine_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_key TEXT NOT NULL UNIQUE,
                outcome TEXT NOT NULL,
                detail TEXT,
                ran_at TEXT NOT NULL
            );

            -- 2026-11-26: interactive multi-turn story arcs (per persona scope, at most one active at a time).
            CREATE TABLE IF NOT EXISTS story_arcs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                arc_key TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'seed',
                title TEXT NOT NULL,
                tone TEXT NOT NULL DEFAULT 'drama',
                stage_min INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'seeded',
                premise TEXT NOT NULL DEFAULT '',
                he_direction TEXT NOT NULL DEFAULT '',
                outline TEXT NOT NULL DEFAULT '{}',
                current_act INTEGER NOT NULL DEFAULT 1,
                next_turn_brief TEXT NOT NULL DEFAULT '',
                canon_beats TEXT NOT NULL DEFAULT '[]',
                revealed_beats TEXT NOT NULL DEFAULT '[]',
                open_hook TEXT NOT NULL DEFAULT '',
                user_role TEXT NOT NULL DEFAULT '',
                resolved_summary TEXT,
                proactive_shared_step TEXT,
                turns_engaged INTEGER NOT NULL DEFAULT 0,
                turns_ignored INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                last_advanced_at TEXT NOT NULL,
                cooldown_until TEXT,
                resolved_at TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_story_arcs_status ON story_arcs(status, updated_at);

            -- Consistency problems that need a human (never silently "fixed" by inventing facts).
            CREATE TABLE IF NOT EXISTS consistency_flags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity TEXT NOT NULL,
                entity_ref TEXT,
                check_name TEXT NOT NULL,
                detail TEXT,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                resolved_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_consistency_flags_status ON consistency_flags(status);

            -- Phase 5A: background LLM helper calls (life proposer, semantic guard). No prompt text stored.
            CREATE TABLE IF NOT EXISTS aux_llm_calls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                purpose TEXT NOT NULL,
                model TEXT NOT NULL,
                status TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                attempt INTEGER NOT NULL DEFAULT 1,
                latency_ms INTEGER,
                error TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_aux_llm_calls_purpose ON aux_llm_calls(purpose, created_at);

            -- Phase 5A: life engine switches set from the dashboard (e.g. paused).
            CREATE TABLE IF NOT EXISTS life_settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TEXT NOT NULL
            );

            -- Phase 5B: external information from the web. Isolated from user memories and Violet's life;
            -- untrusted by default; one row per URL (sources are never merged into one claim).
            CREATE TABLE IF NOT EXISTS web_findings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL UNIQUE,
                domain TEXT NOT NULL,
                title TEXT NOT NULL,
                query TEXT,
                summary TEXT,
                source_kind TEXT NOT NULL,
                provider TEXT,
                origin TEXT NOT NULL,
                interest_key TEXT,
                published_at TEXT,
                published_verified INTEGER NOT NULL DEFAULT 0,
                trust TEXT NOT NULL DEFAULT 'untrusted',
                injection_removed INTEGER NOT NULL DEFAULT 0,
                fetched_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                used_in_chat_at TEXT,
                used_count INTEGER NOT NULL DEFAULT 0,
                shared_with_user_at TEXT,
                share_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_web_findings_domain ON web_findings(domain, status);
            CREATE INDEX IF NOT EXISTS idx_web_findings_fetched ON web_findings(fetched_at);

            -- Phase 5B: per-domain switch (disabled domains are never searched into findings or fetched).
            CREATE TABLE IF NOT EXISTS web_sources (
                domain TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                trust TEXT,
                reason TEXT,
                updated_at TEXT NOT NULL
            );

            -- Phase 5B: every search / fetch attempt (budgets, failures, dashboard). URLs are stored redacted.
            CREATE TABLE IF NOT EXISTS web_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                origin TEXT NOT NULL,
                target TEXT,
                provider TEXT,
                status TEXT NOT NULL,
                error_code TEXT,
                result_count INTEGER NOT NULL DEFAULT 0,
                bytes INTEGER NOT NULL DEFAULT 0,
                latency_ms INTEGER,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_web_requests_created ON web_requests(kind, created_at);

            -- Phase 6: every image file Violet received or produced. Files live under the media root
            -- (VIOLET_MEDIA_DIR, git-ignored); storage_path is relative and generated by code.
            CREATE TABLE IF NOT EXISTS media_assets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                asset_uid TEXT NOT NULL UNIQUE,
                task_id TEXT,
                provider_id TEXT,
                model_id TEXT,
                direction TEXT NOT NULL,
                media_kind TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                storage_path TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                width INTEGER,
                height INTEGER,
                file_size INTEGER NOT NULL,
                source_inbound_id INTEGER,
                source_message_id INTEGER,
                source_asset_id INTEGER,
                life_event_id INTEGER,
                scene_kind TEXT,
                generated_prompt TEXT,
                caption TEXT,
                ai_generated INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                send_status TEXT NOT NULL DEFAULT 'not_sent',
                send_error TEXT,
                sent_at TEXT,
                deleted_reason TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                expires_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_media_assets_task ON media_assets(task_id);
            CREATE INDEX IF NOT EXISTS idx_media_assets_status ON media_assets(status, expires_at);

            -- Phase 6: standard image tasks (idempotent by idempotency_key).
            CREATE TABLE IF NOT EXISTS image_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL UNIQUE,
                idempotency_key TEXT UNIQUE,
                turn_key TEXT,
                kind TEXT NOT NULL,
                origin TEXT NOT NULL,
                status TEXT NOT NULL,
                requested_model TEXT,
                entry_id TEXT,
                prompt TEXT,
                params TEXT,
                scene TEXT,
                input_asset_ids TEXT,
                output_asset_ids TEXT,
                result_text TEXT,
                attempts TEXT,
                error_code TEXT,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_image_tasks_turn ON image_tasks(turn_key);

            -- Phase 6: every provider call (budgets, costs, failures, latency).
            CREATE TABLE IF NOT EXISTS image_calls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                entry_id TEXT NOT NULL,
                provider_id TEXT NOT NULL,
                model_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                accepted TEXT,
                images INTEGER NOT NULL DEFAULT 0,
                est_cost REAL,
                actual_cost REAL,
                latency_ms INTEGER,
                error_code TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_image_calls_entry ON image_calls(entry_id, created_at);

            -- Phase 6: dashboard overrides of the provider config (enable / disable / priority).
            CREATE TABLE IF NOT EXISTS image_model_settings (
                entry_id TEXT PRIMARY KEY,
                enabled INTEGER,
                priority INTEGER,
                updated_at TEXT NOT NULL
            );

            -- Phase 6: capability checks against the real API (a pass counts only for the same config hash).
            CREATE TABLE IF NOT EXISTS image_capability_checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_id TEXT NOT NULL,
                capability TEXT NOT NULL,
                passed INTEGER NOT NULL,
                detail TEXT,
                config_hash TEXT NOT NULL,
                actor TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            -- Phase 6: history of Violet's visual profile (persona/visual_profile.json).
            CREATE TABLE IF NOT EXISTS visual_profile_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                content TEXT NOT NULL,
                actor TEXT NOT NULL,
                note TEXT,
                created_at TEXT NOT NULL
            );

            -- Phase 3: audit trail of personal-data changes. Never stores the values.
            CREATE TABLE IF NOT EXISTS profile_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity TEXT NOT NULL,
                entity_id INTEGER,
                action TEXT NOT NULL,
                actor TEXT NOT NULL,
                fact_key TEXT,
                detail TEXT,
                created_at TEXT NOT NULL
            );

            """
        )
        self.conn.commit()

