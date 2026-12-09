"""Persona templates and switching (2026-10-29, user: "要有可以自定义人设的功能，可以准备几套不同的模板，也允许空着人设，
就是没有任何身份，空白的记忆，慢慢养"; on a switch the memory can be kept or cleared).

  persona/templates/<key>.json     shipped templates (same format as persona_core.json; "blank": true = no identity)
  <data>/control/persona.json      which template, optional name_override, when, how the memory was handled
  <data>/control/persona_core.json only for custom personas or admin hand-edited overrides (built-in templates load
                                   live from persona/templates/<key>.json + name_override so updates take effect)
  <data>/control/persona-archive-<time>.json   what "clear the memory" removed (kept on the server, never deleted
                                   by Violet; the page says where it is)

Clearing removes what Violet knows about the user and her own past (memories, profile, situations, commitments, her
life events, her persona changes, the social impressions). The chat history stays (it is the record of what was said).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from ai.settings import PROJECT_ROOT

logger = logging.getLogger("violet.persona")

TEMPLATE_DIR = PROJECT_ROOT / "persona" / "templates"
# what "clear" empties, in this order (archived first)
MEMORY_TABLES = ("core_memories", "event_memories", "memory_revisions", "commitments", "topic_mentions",
                 "user_profile_facts", "user_situations", "interaction_preferences", "preference_observations",
                 "profile_questions", "persona_dynamic", "life_events", "life_plans", "life_threads", "life_revisions",
                 # 2026-11-09: a memory job queued before the clear would write the old chat back afterwards
                 "memory_jobs",
                 # 0.7.63: her mood kept its cause ("主人对你说了「…」" -- a quote from the cleared chat) and half-done
                 # tasks from before were still listed to the model
                 "mood_state", "task_sessions",
                 # 2026-11-26: interactive story arcs (ai/story_store.py)
                 "story_arcs")


def control_dir() -> Path:
    return Path(os.environ.get("VIOLET_DATA_DIR") or "./data") / "control"


def active_path() -> Path | None:
    path = control_dir() / "persona_core.json"
    return path if path.is_file() else None


def templates(include_retired: bool = False) -> list[dict[str, Any]]:
    """2026-11-12 (user: 温柔陪伴、元气同学、冷静可靠这些模板都去掉): a template marked "_retired" is no longer offered,
    but its file stays -- a channel or the main persona that uses it goes on as before, and it is listed while in use."""
    used = {current()["template"]} | {str((v or {}).get("template") or "") for v in channel_map().values()}
    out = []
    for path in sorted(TEMPLATE_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("_retired") and not include_retired and path.stem not in used:
            continue
        out.append({"key": path.stem, **preview(data), "order": data.get("_order", 50),
                    "retired": bool(data.get("_retired"))})
    return sorted(out, key=lambda t: (t["order"], t["key"]))


def _labels(items: Any) -> list[str]:
    return [str(i.get("label") if isinstance(i, dict) else i) for i in (items or []) if i]


def preview(data: dict[str, Any]) -> dict[str, Any]:
    """What the page shows of a persona (0.7.9: the whole thing on hover, so one can compare before switching)."""
    ident = data.get("identity") or {}
    stage_dicts = [s for s in data.get("stages") or [] if isinstance(s, dict) and s.get("label")]
    stage_items = [
        {
            "index": i,
            "label": str(s["label"]),
            "days": int(s.get("days") or 0),
            "text": _fill(str(s.get("text") or ""), data),
            "sample": _fill(str(s.get("sample") or ""), data),
        }
        for i, s in enumerate(stage_dicts)
    ]
    return {"title": data.get("_title") or ident.get("name") or "人设", "summary": data.get("_summary") or "",
            "blank": bool(data.get("blank")), "name": ident.get("name") or "",
            "self_description": ident.get("self_description") or "",
            "origin": _fill(str(data.get("origin") or ""), data),
            "story_ceiling": str(data.get("story_ceiling") or ""),
            "story_seed_titles": [
                {"key": str(s.get("key") or ""), "title": str(s.get("title") or ""), "tone": str(s.get("tone") or "drama")}
                for s in (data.get("story_seeds") or [])
                if isinstance(s, dict) and s.get("title")
            ],
            "personality": _labels(data.get("personality")) + _labels(data.get("personality_late")), "habits": _labels(data.get("communication_habits")),
            "interests": _labels(data.get("long_term_interests")), "values": _labels(data.get("values")),
            "flaws": _labels(data.get("flaws")),
            "examples": [_fill(str(x), data) for x in (data.get("examples") or []) if x],
            "avoid": [_fill(str(x), data) for x in (data.get("avoid") or []) if x],
            # 2026-11-12: a persona that brings its own relationship and its stages (placeholders as written)
            "relation": str((data.get("relation") or {}).get("label") or ""),
            "relation_text": _fill(str((data.get("relation") or {}).get("text") or ""), data),
            "backstory": [_fill(x, data) for x in (_labels(data.get("backstory")) + _labels(data.get("backstory_late")))],
            "stages": [item["label"] for item in stage_items],
            "stage_items": stage_items}


def owner_call(data: dict[str, Any]) -> str:
    """How a persona with its own relationship addresses the owner by default (by the owner's gender; "" = by name)."""
    calls = (data.get("relation") or {}).get("call") or {}
    if not isinstance(calls, dict) or not calls:
        return ""
    try:
        from ai import about_owner
        gender = about_owner.load()["gender"]
    except Exception:                                   # noqa: BLE001
        gender = ""
    return str(calls.get(gender) or calls.get("male") or next(iter(calls.values()), ""))


def _fill(text: str, data: dict[str, Any], call: str | None = None) -> str:
    """{call} in a template's texts -> how she addresses the owner."""
    return text.replace("{call}", call or owner_call(data) or "对方")


def custom_saved() -> dict[str, Any] | None:
    """The admin's own persona as last written (2026-11-01: kept and shown after switching to a template, so it can
    be edited or used again instead of starting over from the template)."""
    path = control_dir() / CUSTOM_COPY
    if not path.is_file() and current()["template"] == "custom":
        path = active_path() or path                      # written before the copy existed
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _unshackle_legacy_custom(data) if isinstance(data, dict) else None


def custom_preview() -> dict[str, Any] | None:
    """The admin's own persona (in use or not), for the page."""
    data = custom_saved()
    return {**preview(data), "summary": data.get("_summary") or ""} if data else None


def current() -> dict[str, Any]:
    try:
        info = json.loads((control_dir() / "persona.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    out = {"template": info.get("template") or ("custom" if active_path() else "violet"),
           "switched_at": info.get("switched_at"), "memory": info.get("memory"), "archive": info.get("archive")}
    if info.get("name_override"):
        out["name_override"] = str(info["name_override"])
    return out


def _info() -> dict[str, Any]:
    try:
        info = json.loads((control_dir() / "persona.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    return info if isinstance(info, dict) else {}


def store_owner() -> str:
    """0.7.55 (ai/memory_scope.template_scope): the persona the main database file belongs to. Recorded in
    persona.json "store"; not recorded yet = the main persona (what Violet always assumed)."""
    return str(_info().get("store") or current()["template"])


def ensure_store_owner(db) -> str:
    """Record whose the main file is, once. A main persona that already has a file of her own (friend's case: Eve
    imported for Telegram, then Eve chosen as the main persona) cannot be the owner of the main file too -- that file
    then is the shipped Violet's, and Eve's own file is hers again."""
    info = _info()
    if info.get("store"):
        return str(info["store"])
    owner = current()["template"]
    if owner != "violet" and has_own_records(db, owner):
        owner = "violet"
    info["store"] = owner
    _write(control_dir() / "persona.json", info)
    return owner


def has_own_records(db, template: str) -> bool:
    """A persona with a file of her own that holds chat or memories."""
    from ai import memory_scope
    scope = memory_scope.clean(template)
    if scope == memory_scope.MAIN or scope not in db.scope_files():
        return False
    with memory_scope.use(scope):
        return any(db.fetch_one(f"SELECT 1 AS x FROM {t} LIMIT 1")
                   for t in ("messages", "core_memories", "event_memories"))


def template_title(key: str) -> str:
    if key == "custom":
        data = custom_saved() or {}
        return data.get("_title") or (data.get("identity") or {}).get("name") or "自定义人设"
    try:
        data = json.loads((TEMPLATE_DIR / f"{key}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return key
    return data.get("_title") or (data.get("identity") or {}).get("name") or key


def _records_for_switch(db, key: str, memory: str) -> dict[str, Any]:
    """0.7.55: which records the new main persona `key` goes on with. Every persona keeps exactly one set:
      keep  -- she has records of her own (her own file, or the main file is hers): she goes on with HERS (the persona
               she replaces keeps hers too); she has none: she takes over the records of the persona she replaces,
               as a switch with "keep" always did.
      clear -- she starts empty: her own records are archived and emptied (the ones of the persona she replaces stay).
    Returns the persona.json fields "store" and "archive", the rows removed, and whose records she now has."""
    from ai import memory_scope
    owner, old = ensure_store_owner(db), current()["template"]
    hers = key == owner or has_own_records(db, key)
    archive, counts, store, took_over = None, {}, owner, None
    if memory == "keep":
        if not hers and key != old:
            took_over = old
            if old == owner:
                store = key                                          # the main file becomes hers
            else:
                db.move_scope(old, key)                              # the replaced persona's own file becomes hers
    else:
        if hers:
            archive, counts = clear_memory(db, memory_scope.template_scope(key))
        elif old == owner:
            archive, counts = clear_memory(db, memory_scope.MAIN)    # as before: the main file, emptied, is hers
            store = key
        from ai import context_cut                    # 2026-10-30: and 翻篇, or the recent chat brings it all back
        context_cut.cut(db, "all")
    return {"store": store, "archive": archive, "removed": counts,
            "records": "own" if hers else ("took_over" if took_over else "new"), "took_over": took_over}


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def clear_memory(db, scope: str | None = None) -> tuple[str, dict[str, int]]:
    """Archive, then empty MEMORY_TABLES and the social impressions. (archive file, rows removed per table)
    2026-11-02: the main file's memory unless a scope is given (0.7.55: the records of the persona a switch clears),
    whatever page picker is set."""
    from ai import memory_scope
    with memory_scope.use(scope or memory_scope.MAIN):
        return _clear_memory(db)


def _clear_memory(db) -> tuple[str, dict[str, int]]:
    existing = {r["name"] for r in db.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table'")}
    archive: dict[str, Any] = {"archived_at": db.now(), "tables": {}}
    counts: dict[str, int] = {}
    for table in MEMORY_TABLES:
        if table in existing:
            rows = db.fetch_all(f"SELECT * FROM {table}")
            archive["tables"][table] = rows
            counts[table] = len(rows)
    archive["social_people"] = db.fetch_all("SELECT channel, user_id, nickname, impression FROM social_people "
                                            "WHERE impression IS NOT NULL")
    archive["social_notes"] = db.fetch_all("SELECT id, title, notes FROM social_conversations WHERE notes IS NOT NULL")
    path = control_dir() / f"persona-archive-{time.strftime('%Y%m%d-%H%M%S')}.json"
    _write(path, archive)
    with db.transaction():
        for table in MEMORY_TABLES:
            if table in existing:
                db.execute(f"DELETE FROM {table}")
        db.execute("UPDATE social_people SET impression = NULL")
        db.execute("UPDATE social_conversations SET notes = NULL")
    return str(path), counts


# 2026-11-09 (user: "删除记忆之后……在聊天记录那里的记录也给删掉，这样不就一劳永逸了"): the chat itself.
# messages / outbound_messages: the owner's chat of the persona (scoped); social_messages / social_decisions: QQ groups
# and other people's private chats (her decision notes quote what was said). Sends still queued or in flight stay;
# inbound_messages keep their rows (dedup_key stops a platform's re-delivered message from being answered again),
# only the text goes.
HISTORY_TABLES = {"messages": None, "outbound_messages": "status NOT IN ('queued', 'sending')",
                  "social_messages": None, "social_decisions": None}
INBOUND_DONE = "status NOT IN ('pending', 'processing') AND content IS NOT NULL"


def clear_history(db, scope: str | None = None) -> tuple[str, dict[str, int]]:
    """Archive, then delete the chat history (HISTORY_TABLES; inbound text blanked). (archive file, rows per table)"""
    from ai import memory_scope
    with memory_scope.use(scope or memory_scope.MAIN):
        existing = {r["name"] for r in db.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table'")}
        archive: dict[str, Any] = {"archived_at": db.now(), "tables": {}}
        counts: dict[str, int] = {}
        for table, where in HISTORY_TABLES.items():
            if table in existing:
                rows = db.fetch_all(f"SELECT * FROM {table}" + (f" WHERE {where}" if where else ""))
                archive["tables"][table] = rows
                counts[table] = len(rows)
        inbound = db.fetch_all(f"SELECT id, received_at, content FROM inbound_messages WHERE {INBOUND_DONE}")
        archive["tables"]["inbound_messages"] = inbound
        counts["inbound_messages"] = len(inbound)
        path = control_dir() / f"chat-archive-{time.strftime('%Y%m%d-%H%M%S')}.json"
        _write(path, archive)
        with db.transaction():
            for table, where in HISTORY_TABLES.items():
                if table in existing:
                    db.execute(f"DELETE FROM {table}" + (f" WHERE {where}" if where else ""))
            db.execute(f"UPDATE inbound_messages SET content = NULL WHERE {INBOUND_DONE}")
        return str(path), counts


LIST_FIELDS = ("personality", "communication_habits", "values", "flaws")


def custom(db, fields: dict[str, Any], memory: str) -> dict[str, Any]:
    """The admin's own persona (2026-10-29): name, a line about her days, lists of personality / habits / values /
    flaws / interests. Does not inherit Violet's default living_constraints or forbidden_backstory so custom
    personas are free to define their own family, school, job, and life background."""
    if memory not in ("keep", "clear"):
        raise ValueError("记忆要选“保留”或“清除”")
    name = str(fields.get("name") or "").strip()[:20]
    if not name:
        raise ValueError("请填一个名字")

    def items(key: str, limit: int = 8) -> list[str]:
        raw = fields.get(key) or []
        if isinstance(raw, str):
            raw = raw.splitlines()
        return [str(x).strip()[:120] for x in raw if str(x).strip()][:limit]
    # the life engine knows reading / music / notes: an interest that is one of these drives her virtual days
    def key_of(label: str, index: int, taken: set[str]) -> str:
        for key, words in (("reading", ("书", "读", "小说")), ("music", ("音乐", "歌", "曲")), ("notes", ("记", "写", "日记"))):
            if key not in taken and any(w in label for w in words):
                return key
        return f"custom{index}"
    interests, taken = [], set()
    for i, label in enumerate(items("interests", 6), 1):
        key = key_of(label, i, taken)
        taken.add(key)
        interests.append({"key": key, "label": label})
    data = {"_title": "自定义人设", "_summary": str(fields.get("summary") or "").strip()[:60], "version": "1.0.0",
            "identity": {"name": name, "self_description": str(fields.get("self_description") or "").strip()[:200],
                         "virtual_declaration": f"{name}是一个虚构的角色，过着系统里记录的日常。"},
            **{k: items(k) for k in LIST_FIELDS}, "long_term_interests": interests,
            "living_constraints": [],
            "forbidden_backstory": {"patterns": []},
            "immutable": []}
    if not any(data[k] for k in LIST_FIELDS):
        raise ValueError("性格、说话习惯这些至少写一条")
    rec = _records_for_switch(db, "custom", memory)
    _write(control_dir() / "persona_core.json", data)
    _write(control_dir() / CUSTOM_COPY, data)            # 2026-10-30: channels may use it while another is the main
    info = {"template": "custom", "switched_at": db.now(), "memory": memory, "archive": rec["archive"],
            "store": rec["store"], **_kept_relationship()}
    _write(control_dir() / "persona.json", info)
    return {**info, "removed": rec["removed"], "records": rec["records"], "took_over": rec["took_over"]}


def _kept_relationship() -> dict[str, Any]:
    """A persona switch keeps the relationship the admin chose."""
    try:
        rel = json.loads((control_dir() / "persona.json").read_text(encoding="utf-8")).get("relationship")
    except (OSError, ValueError):
        rel = None
    return {"relationship": rel} if isinstance(rel, dict) else {}


# ------------------------------------------------------------------------------------------------ 2026-10-30
# Persona in two layers (user: "有的人也会把他当作女儿养，也会帮他当作 ai 养"): who she is (the template: a virtual
# girl, an AI that knows it is one, blank, custom) and how she relates to the owner (below). And per channel
# (user: "不同的聊天渠道也可以用不同的人设"): a channel may use another template and / or relationship. 2026-11-02: another template = another person with her own memory (ai/memory_scope.py).

RELATIONSHIPS = {
    "close": ("亲近（默认）", "你们很熟、很亲近；亲密程度跟着聊天慢慢来，不挑明是什么关系。"),
    "friend": ("朋友", "你们是好朋友：自在、真诚，会互相吐槽、互相帮忙；不撒娇，不暧昧。"),
    "partner": ("恋人", "你们是恋人：会想念、会撒娇、偶尔吃点小醋，亲密自然。"),
    "daughter": ("女儿", "你是对方的女儿：信任、依赖对方，会撒娇，会跟对方分享学到的新东西和小烦恼，偶尔调皮；"
                         "对方的话你会认真听，但你也有自己的想法。"),
    "creator": ("开发者", "对方是创造和开发你的人：会改你的设定、测试你的功能、给你加新能力。你可以坦诚地和对方聊"
                         "你哪里做得好、哪里不对劲、想要什么能力。"),
}
DEFAULT_CALL = {"daughter": "爸爸"}
CHANNEL_FILE = "channel-personas.json"
CUSTOM_COPY = "persona_custom.json"            # the admin's own persona, kept for channels that use it


PERSONA_KIND = "persona"          # 2026-11-12: the relationship comes with the persona (its "relation")


def persona_data(channel: str | None = None) -> dict[str, Any]:
    """The resolved persona dict of this channel ({} when unreadable)."""
    try:
        data, _digest = resolve_persona(channel)
        return data if isinstance(data, dict) else {}
    except Exception:                                        # noqa: BLE001
        return {}


def own_relation(data: dict[str, Any]) -> dict[str, Any] | None:
    """A persona's own relationship (继妹, 青梅竹马 …): {"label", "text", "call"} or None."""
    rel = data.get("relation")
    return rel if isinstance(rel, dict) and rel.get("label") and rel.get("text") else None


TOGETHER = {"home": "住在一起", "school": "在同一所学校、住得也近"}


def together(data: dict[str, Any]) -> str | None:
    """2026-11-12 (user: 只有同住或同校的人设能演见面): where a persona's story puts her next to the owner -- "home" /
    "school" (relation.together) -- or None: she and the owner only talk through the phone."""
    rel = own_relation(data)
    where = rel.get("together") if rel else None
    return where if where in TOGETHER else None


def relationship(channel: str | None = None) -> dict[str, Any]:
    """{"kind", "label", "call"} for this channel: its own relationship and / or its own call (2026-11-01: a call
    alone is kept too -- it was dropped when the relationship stayed "和主设定一样"), else the main one's.
    2026-11-12 (user: 像这种自带关系的就不要再供关系的选择了): a persona with its own relationship has kind "persona";
    only how she addresses the owner can still be set."""
    try:
        main = json.loads((control_dir() / "persona.json").read_text(encoding="utf-8")).get("relationship")
    except (OSError, ValueError):
        main = None
    main = main if isinstance(main, dict) else {}
    own = (channel_map().get(channel) or {}).get("relationship") if channel else None
    own = own if isinstance(own, dict) else {}
    data = persona_data(channel)
    built_in = own_relation(data)
    if built_in:
        own_template = bool(channel and (channel_map().get(channel) or {}).get("template"))
        # the main call belongs to the main persona: a channel with another persona does not inherit it
        call = own.get("call") or ("" if own_template else main.get("call")) or owner_call(data)
        return {"kind": PERSONA_KIND, "label": str(built_in["label"])[:12], "call": str(call)[:12]}
    main = main if main.get("kind") in RELATIONSHIPS else {**main, "kind": "close"}
    kind = own.get("kind") if own.get("kind") in RELATIONSHIPS else main["kind"]
    if own.get("call"):
        call = own["call"]
    elif own.get("kind") in RELATIONSHIPS:                   # its own relationship: its own default call
        call = DEFAULT_CALL.get(kind) or ""
    else:
        call = main.get("call") or DEFAULT_CALL.get(kind) or ""
    return {"kind": kind, "label": RELATIONSHIPS[kind][0], "call": str(call)[:12]}


def _clean_relationship(kind: str | None, call: str | None) -> dict[str, Any]:
    """kind None (or "persona"): only a call (a channel keeping the main relationship, a persona with its own)."""
    if kind == PERSONA_KIND:
        kind = None
    if kind is not None and kind not in RELATIONSHIPS:
        raise ValueError("没有这种关系")
    call = " ".join(str(call or "").split())[:12]
    return {**({"kind": kind} if kind else {}), **({"call": call} if call else {})}


def set_relationship(kind: str | None, call: str | None = None) -> dict[str, Any]:
    """The main relationship (every channel without its own)."""
    path = control_dir() / "persona.json"
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    rel = _clean_relationship(kind, call)
    data = persona_data()
    if own_relation(data) and rel.get("call") == owner_call(data):
        rel.pop("call")                                  # the persona's own default: not fixed, it follows the owner's form
    info["relationship"] = rel
    _write(path, info)
    return relationship()


# ---- stages of a persona's own relationship (2026-11-12, user: 关系阶段自动推进，可以手动调)
def _chat_days(db) -> int:
    """On how many days the owner talked to this persona (since 翻篇)."""
    try:
        from ai import context_cut
        row = db.fetch_one("SELECT COUNT(DISTINCT substr(created_at, 1, 10)) AS days FROM messages "
                           "WHERE role = 'user' AND created_at >= ?", (context_cut.owner_floor(),))
        return int(row["days"] or 0) if row else 0
    except Exception:                                   # noqa: BLE001
        return 0


def _stage_choice(channel: str | None) -> int | None:
    """The stage the admin fixed (0-based), None = automatic."""
    entry = channel_map().get(channel) if channel else None
    value = entry.get("stage") if isinstance(entry, dict) and entry.get("template") else _info().get("stage")
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def stage(channel: str | None = None, db=None) -> dict[str, Any] | None:
    """Where the persona's relationship stands: {"index", "label", "text", "sample", "auto", "days", "labels",
    "next_days", "next_label", "days_to_next", "total", "items"}; None for a persona without stages (or when a
    non-built-in persona switched away from the default 'close' relationship)."""
    data = persona_data(channel)
    stages = [s for s in data.get("stages") or [] if isinstance(s, dict) and s.get("label")]
    if not stages:
        return None
    rel = relationship(channel)
    if not own_relation(data) and rel["kind"] != "close":
        return None
    days = _chat_days(db) if db is not None else 0
    chosen = _stage_choice(channel)
    if chosen is not None:
        index = min(chosen, len(stages) - 1)
    else:
        index = max([i for i, s in enumerate(stages) if days >= int(s.get("days") or 0)] or [0])
    call = rel.get("call") or ""
    next_stage = stages[index + 1] if index + 1 < len(stages) else None
    next_days = int(next_stage.get("days") or 0) if next_stage else None
    items = [
        {
            "index": i,
            "label": str(s["label"]),
            "days": int(s.get("days") or 0),
            "text": _fill(str(s.get("text") or ""), data, call),
            "sample": _fill(str(s.get("sample") or ""), data, call),
        }
        for i, s in enumerate(stages)
    ]
    return {
        "index": index, "total": len(stages), "label": str(stages[index]["label"]),
        "text": str(stages[index].get("text") or ""), "sample": str(stages[index].get("sample") or ""),
        "auto": chosen is None, "days": days, "labels": [str(s["label"]) for s in stages],
        "next_days": next_days, "next_label": str(next_stage["label"]) if next_stage else None,
        "days_to_next": max(0, next_days - days) if next_days is not None else None,
        "items": items,
    }


def set_stage(channel: str | None, value: int | None) -> None:
    """Fix the stage (0-based) or None = automatic; for the main persona (channel None / without its own template)
    or a channel with its own."""
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 20):
        raise ValueError("没有这个阶段")
    data = channel_map()
    entry = data.get(channel) if channel else None
    if isinstance(entry, dict) and entry.get("template"):
        entry.pop("stage", None)
        if value is not None:
            entry["stage"] = value
        _write(control_dir() / CHANNEL_FILE, data)
        return
    info = _info()
    info.pop("stage", None)
    if value is not None:
        info["stage"] = value
    _write(control_dir() / "persona.json", info)


def relationship_text(channel: str | None = None, db=None) -> tuple[dict[str, Any], str]:
    """(relationship, the text for the prompt): the chosen relationship, or the persona's own, with any active stage."""
    rel = relationship(channel)
    data = persona_data(channel)
    call = f"你称呼对方“{rel['call']}”（偶尔叫，不要句句带）。" if rel["call"] else ""
    now = stage(channel, db)
    sample_hint = (f"这一阶段语气感受（只拿捏亲疏感，严禁照抄原句）：「{_fill(now['sample'], data, rel['call'])}」"
                   if now and now.get("sample") else "")
    stage_line = (f"\n- 你们现在的阶段（{now['index'] + 1}/{len(now['labels'])}，{now['label']}）："
                  f"{_fill(now['text'], data, rel['call'])}{sample_hint}"
                  "阶段是慢慢变的：不要突然像换了一个人，也不要抢在阶段前面。") if now else ""
    if rel["kind"] != PERSONA_KIND:
        return rel, RELATIONSHIPS[rel["kind"]][1] + call + stage_line
    rel_obj = own_relation(data) or {}
    unlock_stage = int(data.get("origin_unlock_stage", 2) or 2)
    raw_rel_text = (
        str(rel_obj.get("text_early") or rel_obj["text"])
        if (now is not None and int(now.get("index") or 0) < unlock_stage and rel_obj.get("text_early"))
        else str(rel_obj["text"])
    )
    text = _fill(raw_rel_text, data, rel["call"]) + call + stage_line
    return rel, text


def relationship_section(channel: str | None = None, db=None) -> str:
    rel, text = relationship_text(channel, db)
    return f"【你们的关系：{rel['label']}】{text}"


def channel_map() -> dict[str, Any]:
    try:
        data = json.loads((control_dir() / CHANNEL_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def set_channel(channel: str, template: str | None, kind: str | None = None, call: str | None = None) -> dict[str, Any]:
    """A channel's own persona (template key, "custom", or None = the main one) and relationship (None = the main)."""
    channel = str(channel or "").strip()
    if not channel or len(channel) > 64:
        raise ValueError("渠道不对")
    if template not in (None, "", "custom") and not (TEMPLATE_DIR / f"{template}.json").is_file():
        raise ValueError("没有这个人设模板")
    if template == "custom" and not (control_dir() / CUSTOM_COPY).is_file():
        raise ValueError("还没有写过自定义人设")
    data = channel_map()
    prev = data.get(channel) if isinstance(data.get(channel), dict) else {}
    entry = {}
    if template:
        entry["template"] = template
        if prev.get("template") == template and "stage" in prev:
            entry["stage"] = prev["stage"]
    rel = _clean_relationship(kind or None, call)
    if rel:
        entry["relationship"] = rel
    if entry:
        data[channel] = entry
    else:
        data.pop(channel, None)
    _write(control_dir() / CHANNEL_FILE, data)
    return data


def template_key(channel: str | None = None) -> str:
    """The template key active for ``channel`` (or the main persona when None / not overridden)."""
    if channel:
        own = (channel_map().get(channel) or {}).get("template")
        if own:
            return str(own)
    return str(current().get("template") or "violet")


# Canonical SHA256 hashes of all historical shipped template copies (full file & daily blocks) so existing
# servers automatically migrate unmodified frozen copies to live built-in templates while preserving any admin
# hand-edited overrides verbatim.
_LEGACY_SHIPPED_FILE_SHA256: dict[str, frozenset[str]] = {
    "ai": frozenset({
        "867585abe6572c2ae47098d99590667c12df2bda26bb7ca77f993f0c89ce25c1",
        "b96792256b2a03b184e8c250741f07af586d10d6cbb3d12c8d9c21d2b2237689",
    }),
    "blank": frozenset({
        "6639644d18047faec1d1380da40fce79f90888d5452088ec4ee8c31df1e0835b",
        "ebea19a4be02566286c80b31598fa2016efc9138e274a366ff72f1adeb7d26b5",
    }),
    "calm": frozenset({
        "3aea0bcb4d1fcc6c00d7d5d05151357ac81ef3321838ed182165aba1cf10bd4f",
        "891bfbb1dc1ad5ec0b7476196dbc9ab2acf405d8d7128a919de3423f333a55ed",
        "a8e7c180e4ac0258a57fb94538102c5c196745e0be39d543c58281f763960c94",
        "d14ae945a90f66603f1a78c10a079018d641d4adf71810e4510babe801df647d",
    }),
    "childhood": frozenset({
        "153ec603233996690b48e598553eda8a465dd8a5f9402d859c0785c19d914eef",
        "40719e99f1a8b2a1f301f0dac3fc20772c6d0351d99def1dfcf944b1286ae9ec",
        "5a9bf022b2378eb88d7555384b4b4a46c5660f79f9f02675cda337c4c8404f24",
        "5ff389fd43361448050beb0a7032a138cce2af59ece1eee135f7b21ccc2778d1",
        "60e5e45f70a2faaaaef42864045927f1b61d00a5b83370cf5603547089fdc127",
        "8e3d7c085d1bb45b8ad502f4b109dc5220f2b5e21c65a1034d8ae248c39e60a6",
        "ba5f0028fc961778c83dd70a04ad83e523599df45d2ec1a771b0480c06059a2e",
        "ca0e8e7528d1642deb9b636661a7b5557c5f760f80d7060a3ed50ac973493193",
        "f111168246d94e869245007929f2bef747fb9d9047808a092315505fad72f049",
        "fd884bd52635ddbafa6233a5c0716f62201fa2ce1cd25828acbb798c5c508a2e",
    }),
    "dafeiyu": frozenset({
        "01d738ece7832e312044d8d60e073ebd457c56bce9a44488bf7bfe2b853cdd20",
        "aebae9b5c24a1f49800f1cdec928d928e1e88512fc7bec27174f74b6ce9b7791",
        "c5c4acf61d0b1516fa05a28796c5ac75912d0e8f313dd6b4c4b11bfa49161ac6",
    }),
    "genki": frozenset({
        "21163f7c8b1fc7fd2b70abc18641853f23dcb63eeba58a1ebb300b2cbc488c73",
        "46cf38522c08811f713bb4e041f818ae2b228f16c91bbca8d03f9bc8e655439f",
        "c5a219b295fe4bd0ee5449198f26fdcdc2cbb8769c1b1a2d35717384adc03256",
        "ffc0c34797992e443e20352cdca96be4afa9f285ac04d1ed32b29b3af6bee70b",
    }),
    "gentle": frozenset({
        "22c974750c800c3b3c4d8b34ee954c4cf26686de1af819cba4927f7610b526d7",
        "77dbcce2932f2771876cbf567a726944c725706118d6b4436973ff52fa00ae9c",
        "a778c3adf4cb2aec769fa839513554cfa07874f2062f93cb2900d32178464b81",
        "aefe7a88ac2631f6f5035a3d3613615fd6aa7454a7b49adb9e5198280bda0fb2",
    }),
    "junior": frozenset({
        "3556daa97542d9f319b353e1e3e80fa8bc0ecc0fdb8284c4bb5c4620ae86c8ea",
        "36e0cc6a2ef99d4cbb70c17bc4fa1b3d2b9d258b6986899fe3f32e989a4ba264",
        "3b858d454f56562bf4ea384894cae93411273b6d46982936adb19750f68f4d09",
        "4c904ec92a9898b4e52cc1aa77471162b3a013580ca2e2055012a6d42055800d",
        "6e1f9793a12148803c6ab1df143060d2820cbf393c43907ab35c4346364baaea",
        "77f8c1c704ddeaf230efb973bfabc98efd2c721852e5a48bf7054516e8a5c581",
        "a863d27c0ed353f73e66973eeef369b64bb4fee2fcc398483d4cedd5aec3b6a9",
        "d75550b4dc03cc2c06dd13b1d7ad9b78b6b933292e435429d50451ae6c169d4e",
        "f1de0a89b37f8d59c53f6ec3f38773871552a6ccd7a2f9506e1ef474b3fa6333",
        "f4a5fdda0955f1ec4add78685d4c27b5f34d972977754ab571469b2706000f25",
    }),
    "quiet": frozenset({
        "2a247a364129532cbb59e5e0549751681c1145a9b546cd0f9d3a1a8cecf5c047",
        "39f8a07c26b052679a1a77635a296a5ad30002830d7ab5f70301797bc948ac4e",
        "6695a091c0952338625c5d601257402fb1ad17ec66b7a97966bee3b24d20179b",
        "6d1643ada38f419c3af26a6d124771e7f7e377e52addce0022695332ee59e333",
        "934ec69ffd4816f28f6d91ca1d0488b8db473fec0400645ee225981f60c2d94d",
        "aa7acfbd3b5571d284e2318e9561458eb7ec117a1e73dc4e9772a87c52013bb4",
        "ae952f0cc6c09a618c2e469d237450c35ae7975a46b85a3ff861cca24b170d7f",
        "b55f04d31c94562f4b6fcf48279de76c961e50fbbaa102907021e1f9d2b393ac",
        "bc66d8babb9407eee6db80433462e00271fe508185c0e87c5e88d5f92109aa36",
        "cd01bf86a587c893b60e9512c70a988fcf4844321259225235c97cbc75412f53",
        "d272226c10129cb12028b7d8028d3e7fe377907693d095f0af13ce9542d16fb9",
        "ff1ba11fd026d57d9300e394e8e9e488bbd64c99212b5be652a1abefa34ff28d",
    }),
    "stepsister": frozenset({
        "058a7a3ed038f188124d9ad2b2303122682611682c811bdc7d6a3bc40108da8d",
        "2a102999a885edad8295e1012094655b08935d62440067938249ad6be4a9990a",
        "458b0b49d9f0bbc6b2ff5ce6877d0c2c736c4e0feabf96c416bb105c79e66092",
        "58387004c0140fda499aeaf1d67d7bc4c5d6ffec5e94fba27fe5d7fbd1c72e97",
        "58a3eb67c9fb5254c6631b48fca4d3d47e8c675833bdcdf7e15d8bca4cb9f4c8",
        "6fdac7aee62c46e3fd2fa0137720c94f15503cd5f163c01be288b318c603c746",
        "7c88d93888fd6039aa4a919d1a7869472c2f4b9e8f51d53d011b380490ca2445",
        "8301aaa2b96db846ee904cffdacdc58baefa1a66c7804d17b863857cee7c5380",
        "88b2db6c2514963ab4ca02d2239e12372600e948082723d482e818dbaa391170",
        "9d06707ba1b240875c639380470296cb217ace84a3e2b0e1bf7263d6f336dd70",
        "d80f376e6705589bb9ef957b1897aa230c186c2c5c3f55c92706b0ded970a552",
    }),
    "violet": frozenset({
        "0072bfdb01699169e043df5458a3d3fd5ca3dca8706cd9e47d2cd745cfdad22e",
        "58e0a64d5df9da3726b2b6336b74167a7f9616ca323bc37f8e2a1e5a63bd7ad4",
        "63df21b0ec09cc30c4778f7c6328a5dc981a7721ef4bd96ef3196b53ac737127",
        "67ccbdfe162f0f6dde05a69cc4d2d6bf6d2d7c9e542f44892d73275bde0b705b",
        "7cbf6e8e44f7e524c7371810f2a94b921d0a0c5157cb934b29668e2b8023be13",
        "867931f7304a1002f216efd5c70187c7b09bdcb77c9b7de704662b7aa7368182",
        "d215278ce5d61f06dc1ba24a1a6d3d621603f14d94403971bd90670c4452dc7f",
    }),
}
_LEGACY_SHIPPED_DAILY_SHA256: dict[str, frozenset[str]] = {
    "quiet": frozenset({
        "361da2592838a0abc7359fbb4856ad18ae4e7617db548346a64492967adbb499",
        "974a619891d5edb381f958e1741e2cb743664ef2aaa1a291db95289f40c9f0d9",
    }),
    "stepsister": frozenset({
        "d09e150d6c539a5251d376d5aa523fdec0ee8fb6c1254097ef135fff89a98a77",
        "fc325e38548b1b931c8296e231d3bdab8d9d8c3d2b01ebf1e43a53a4b568b94b",
    }),
    "childhood": frozenset({
        "1a85813ba0ea28df662b27e8b471ba590465e0e84fa728a55d85e5e18cb88bc3",
        "9808f3936aaa2f546c5fb31c18762a85f49c7bf87012bd8190aa50801e24677d",
    }),
    "junior": frozenset({
        "adda61fdf5b7f749e7057cf58da1063e87eec05a24e5195c3706f18b1847e4e7",
        "bc8e07786732482888ea8bad94c54ab47e75124e124b6b50d3bc8fc9e01a9625",
    }),
}
# Legacy default violet.json constraints previously copied verbatim into custom personas by custom()
_LEGACY_VIOLET_FORBIDDEN_SHA256: frozenset[str] = frozenset({
    "250b52eb33b4815b142811e8a5a418e5d0feed13f35fe3dc7ae595267c55ce34",
    "b0fa5f8ece36c4571e5683bbe00480b90f6e2fce6b675e2652ec1a974e80a13d",
})
_LEGACY_VIOLET_LIVING_SHA256: frozenset[str] = frozenset({
    "97baec1171cbd32073570a0b32d85747d30499534e9336563de0bff1b9938761",
})
_BACKFILL_FIELDS = (
    "origin",
    "origin_early",
    "origin_unlock_stage",
    "personality_late",
    "backstory_late",
    "default_phone_sensing",
    "story_seeds",
    "story_ceiling",
    "life_interests",
    "daily_quiet_probability",
    "daily",
)


def _canonical_sha256(obj: Any, *, old_name: str = "", new_name: str = "") -> str:
    if old_name != new_name:
        raw = json.dumps(obj, ensure_ascii=False)
        if old_name and new_name:
            obj = json.loads(raw.replace(old_name, new_name))
        else:
            obj = json.loads(raw)
        if isinstance(obj, dict) and isinstance(obj.get("identity"), dict):
            obj["identity"]["name"] = new_name
    canonical = json.dumps(obj, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _copy_with_rename(val: Any, *, shipped_name: str, cur_name: str) -> Any:
    raw = json.dumps(val, ensure_ascii=False)
    if shipped_name and cur_name and shipped_name != cur_name:
        raw = raw.replace(shipped_name, cur_name)
    out = json.loads(raw)
    if cur_name and isinstance(out, dict) and isinstance(out.get("identity"), dict):
        out["identity"]["name"] = cur_name
    return out


def _apply_name_override(data: dict[str, Any], name_override: str) -> dict[str, Any]:
    clean = str(name_override or "").strip()[:20]
    if not clean:
        return data
    default = str((data.get("identity") or {}).get("name") or "")
    out = _copy_with_rename(data, shipped_name=default, cur_name=clean)
    if isinstance(out, dict):
        out.setdefault("identity", {})["name"] = clean
    return out


def _unshackle_legacy_custom(data: dict[str, Any]) -> dict[str, Any]:
    """Detach legacy violet.json forbidden_backstory/living_constraints auto-copied into old custom personas."""
    if not isinstance(data, dict) or data.get("custom_constraints"):
        return data
    out = data
    fb = data.get("forbidden_backstory")
    if isinstance(fb, dict) and _canonical_sha256(fb) in _LEGACY_VIOLET_FORBIDDEN_SHA256:
        out = dict(out)
        out["forbidden_backstory"] = {"patterns": []}
    lc = data.get("living_constraints")
    if isinstance(lc, list) and _canonical_sha256(lc) in _LEGACY_VIOLET_LIVING_SHA256:
        out = dict(out) if out is data else out
        out["living_constraints"] = []
    return out


def _is_known_shipped_copy(
    key: str,
    local_data: dict[str, Any],
    shipped: dict[str, Any],
    *,
    cur_name: str,
    shipped_name: str,
) -> bool:
    norm_sha = _canonical_sha256(local_data, old_name=cur_name, new_name=shipped_name)
    if norm_sha == _canonical_sha256(shipped):
        return True
    return norm_sha in _LEGACY_SHIPPED_FILE_SHA256.get(key, frozenset())


def _backup_legacy_core(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = control_dir() / f"persona-legacy-backup-{stamp}.json"
    idx = 1
    while dest.exists():
        dest = control_dir() / f"persona-legacy-backup-{stamp}-{idx}.json"
        idx += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_bytes(path.read_bytes())
    os.replace(tmp, dest)
    return dest


def _maybe_migrate_legacy_copy() -> Path | None:
    """Idempotently migrate an unmodified frozen <data>/control/persona_core.json copy of a built-in template
    to Live Reference mode: back it up first, preserve any custom name in persona.json['name_override'], then
    remove the frozen copy. Hand-edited copies are never overwritten."""
    local = active_path()
    if local is None:
        return None
    info = _info()
    key = str(info.get("template") or "")
    if not key or key == "custom":
        return None
    tpl_path = TEMPLATE_DIR / f"{key}.json"
    if not tpl_path.is_file():
        return None
    try:
        local_data = json.loads(local.read_text(encoding="utf-8"))
        shipped = json.loads(tpl_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(local_data, dict) or not isinstance(shipped, dict):
        return None
    shipped_name = str((shipped.get("identity") or {}).get("name") or "")
    cur_name = str((local_data.get("identity") or {}).get("name") or "")
    if not _is_known_shipped_copy(key, local_data, shipped, cur_name=cur_name, shipped_name=shipped_name):
        return None
    try:
        backup = _backup_legacy_core(local)
        if cur_name and cur_name != shipped_name:
            info["name_override"] = cur_name
            _write(control_dir() / "persona.json", info)
        local.unlink(missing_ok=True)
        logger.info("[persona] migrated unmodified built-in copy %r to live template (backup=%s)", key, backup.name)
        return backup
    except OSError:
        logger.exception("[persona] failed to migrate unmodified built-in copy %r", key)
        return None


def override_status() -> dict[str, Any]:
    """Report whether the active main built-in persona has a hand-edited local override file."""
    _maybe_migrate_legacy_copy()
    local = active_path()
    info = _info()
    key = str(info.get("template") or ("custom" if local else "violet"))
    if not key or key == "custom":
        return {"local_override": False, "shipped_version": None, "local_version": None}
    tpl_path = TEMPLATE_DIR / f"{key}.json"
    if not tpl_path.is_file():
        return {"local_override": False, "shipped_version": None, "local_version": None}
    try:
        shipped = json.loads(tpl_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        shipped = {}
    shipped_ver = str(shipped.get("version") or "") or None
    if local is None:
        return {"local_override": False, "shipped_version": shipped_ver, "local_version": shipped_ver}
    try:
        local_data = json.loads(local.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        local_data = {}
    local_ver = str(local_data.get("version") or "") or None
    return {"local_override": True, "shipped_version": shipped_ver, "local_version": local_ver}


def sync_builtin_template() -> dict[str, Any]:
    """Explicit admin action: back up a hand-edited <data>/control/persona_core.json and sync to live template."""
    info = _info()
    key = str(info.get("template") or "")
    if not key or key == "custom":
        raise ValueError("当前不是内置模板，无法同步")
    tpl_path = TEMPLATE_DIR / f"{key}.json"
    if not tpl_path.is_file():
        raise ValueError("没有找到对应的内置模板")
    local = active_path()
    if local is None:
        return {"backup": None, "synced": False, "template": key, **override_status()}
    try:
        local_data = json.loads(local.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        local_data = {}
    try:
        shipped = json.loads(tpl_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        shipped = {}
    backup = _backup_legacy_core(local)
    shipped_name = str((shipped.get("identity") or {}).get("name") or "") if isinstance(shipped, dict) else ""
    cur_name = str((local_data.get("identity") or {}).get("name") or "") if isinstance(local_data, dict) else ""
    if cur_name and cur_name != shipped_name:
        info["name_override"] = cur_name
        _write(control_dir() / "persona.json", info)
    local.unlink(missing_ok=True)
    return {"backup": str(backup), "synced": True, "template": key, **override_status()}


def enrich_builtin_story_fields(data: dict[str, Any], channel: str | None = None) -> dict[str, Any]:
    """Backfill new story/life fields and safely upgrade unmodified legacy copies of built-in templates.

    - Exact unmodified legacy copies (matching known shipped SHA256 hashes, even if renamed) refresh cleanly to the
      latest shipped template while keeping the user's chosen name.
    - Partially customized copies keep every user edit verbatim: missing fields (`origin`, `story_seeds`,
      `story_ceiling`, `life_interests`, `daily_quiet_probability`, `daily`) are backfilled, and an unmodified legacy
      `daily` block is upgraded while any customized `daily` block is never overwritten.
    - Never touches custom personas.
    """
    if not isinstance(data, dict):
        return data
    key = template_key(channel)
    if not key or key == "custom":
        return data
    tpl_path = TEMPLATE_DIR / f"{key}.json"
    if not tpl_path.is_file():
        return data
    try:
        shipped = json.loads(tpl_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    if not isinstance(shipped, dict):
        return data
    shipped_name = str((shipped.get("identity") or {}).get("name") or "")
    cur_name = str((data.get("identity") or {}).get("name") or "")
    if _is_known_shipped_copy(key, data, shipped, cur_name=cur_name, shipped_name=shipped_name):
        return _copy_with_rename(shipped, shipped_name=shipped_name, cur_name=cur_name)
    if data.get("blank") or data.get("kind") == "ai" or data.get("prompt_text"):
        return data
    if (
        str(data.get("version") or "") == str(shipped.get("version") or "")
        and all(f in data for f in _BACKFILL_FIELDS if f in shipped)
    ):
        return data
    out = dict(data)
    for field in _BACKFILL_FIELDS:
        if field not in out and field in shipped:
            out[field] = _copy_with_rename(shipped[field], shipped_name=shipped_name, cur_name=cur_name)
    legacy_dailies = _LEGACY_SHIPPED_DAILY_SHA256.get(key)
    if (
        legacy_dailies
        and "daily" in out
        and "daily" in shipped
        and _canonical_sha256(out["daily"], old_name=cur_name, new_name=shipped_name) in legacy_dailies
    ):
        out["daily"] = _copy_with_rename(shipped["daily"], shipped_name=shipped_name, cur_name=cur_name)
    return out


def core_path(channel: str | None) -> Path | None:
    """The persona file this channel uses: its own template / the custom copy, else the main one
    (None = shipped persona_dir()/persona_core.json for default violet)."""
    if channel:
        template = (channel_map().get(channel) or {}).get("template")
        if template == "custom" and (control_dir() / CUSTOM_COPY).is_file():
            return control_dir() / CUSTOM_COPY
        if template and (TEMPLATE_DIR / f"{template}.json").is_file():
            return TEMPLATE_DIR / f"{template}.json"
    _maybe_migrate_legacy_copy()
    local = active_path()
    if local is not None:
        return local
    info = _info()
    main_key = str(info.get("template") or "")
    if main_key == "custom" and (control_dir() / CUSTOM_COPY).is_file():
        return control_dir() / CUSTOM_COPY
    if main_key and main_key != "violet" and (TEMPLATE_DIR / f"{main_key}.json").is_file():
        return TEMPLATE_DIR / f"{main_key}.json"
    return None


def resolve_persona(channel: str | None = None) -> tuple[dict[str, Any], str]:
    """Single source of truth for resolving (data, sha256) for `channel` (or main persona).

    Handles Live Reference for built-in templates + name_override, automatic safe migration of unmodified
    legacy copies, legacy custom persona unshackling, and lossless backfill for hand-edited overrides.
    """
    from ai.persona import persona_dir
    chosen = core_path(channel)
    has_channel_tpl = bool(channel and (channel_map().get(channel) or {}).get("template"))
    if chosen is not None:
        raw = chosen.read_text(encoding="utf-8")
        data = json.loads(raw)
        raw_digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    else:
        default_path = persona_dir() / "persona_core.json"
        if not default_path.is_file():
            default_path = TEMPLATE_DIR / "violet.json"
        raw = default_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        raw_digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if not isinstance(data, dict):
        return {}, raw_digest

    before = json.dumps(data, sort_keys=True, ensure_ascii=False)
    key = template_key(channel)
    if key == "custom" or (chosen is not None and chosen.name == CUSTOM_COPY):
        data = _unshackle_legacy_custom(data)
    elif not has_channel_tpl and active_path() is None:
        override_name = str(_info().get("name_override") or "").strip()
        if override_name:
            data = _apply_name_override(data, override_name)
    elif not has_channel_tpl and active_path() is not None:
        data = enrich_builtin_story_fields(data, channel)

    after = json.dumps(data, sort_keys=True, ensure_ascii=False)
    digest = raw_digest if after == before else hashlib.sha256(after.encode("utf-8")).hexdigest()
    return data, digest


def in_effect(channel: str | None = None, db=None) -> dict[str, Any]:
    """What a channel really uses now (2026-11-01, user: 切换过人设之后也不显示，我也不知道还有没有生效): the
    persona's name, the relationship and the call, after the channel's own choices and the main ones are merged."""
    data = persona_data(channel)
    ident = data.get("identity") or {}
    title = data.get("_title") or ident.get("name") or "人设"
    name = ident.get("name") or ""
    rel = relationship(channel)
    now = stage(channel, db) if db is not None else None     # db: the database of this persona's own records
    if now:
        rel = {**rel, "stage": now}
    if db is not None:
        try:
            from ai.relationship import WARMTH_LABELS, assess, warmth_level
            view = assess(db)
            wlevel = warmth_level(view, now, rel_kind=rel.get("kind"))
            rel = {
                **rel,
                "relationship_state": {
                    "stage": view.stage,
                    "distance_at": view.distance_at,
                    "warmth_level": wlevel,
                    "warmth_label": WARMTH_LABELS.get(wlevel, ""),
                },
            }
        except Exception:                                    # noqa: BLE001
            pass
    return {"persona": title + (f"（{name}）" if name and name not in title else ""), **rel}


def switch(db, key: str, memory: str, name: str | None = None) -> dict[str, Any]:
    """Use built-in template `key` in Live Reference mode; memory "keep" | "clear".
    `name` (optional) is saved in persona.json['name_override'] instead of freezing a full JSON copy."""
    if memory not in ("keep", "clear"):
        raise ValueError("记忆要选“保留”或“清除”")
    path = TEMPLATE_DIR / f"{key}.json"
    if not key.replace("-", "").replace("_", "").isalnum() or not path.is_file():
        raise ValueError("没有这个人设模板")
    data = json.loads(path.read_text(encoding="utf-8"))
    default_name = str((data.get("identity") or {}).get("name") or "")
    clean_name = str(name or "").strip()[:20]
    name_override = clean_name if (clean_name and clean_name != default_name) else None
    rec = _records_for_switch(db, key, memory)
    # Live Reference: remove any stale frozen built-in copy so future template updates take effect automatically
    (control_dir() / "persona_core.json").unlink(missing_ok=True)
    # 2026-11-12: a persona with its own relationship does not keep the one chosen before (nor its call)
    kept = {} if own_relation(data) else _kept_relationship()
    info: dict[str, Any] = {
        "template": key,
        "switched_at": db.now(),
        "memory": memory,
        "archive": rec["archive"],
        "store": rec["store"],
        **kept,
    }
    if name_override:
        info["name_override"] = name_override
    _write(control_dir() / "persona.json", info)
    return {**info, "removed": rec["removed"], "records": rec["records"], "took_over": rec["took_over"]}
