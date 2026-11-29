"""Standard-format chat history (and optional memory) importer for Violet.

Supported formats (UTF-8):
1. Canonical Violet JSON (`.json`):
   {
     "format": "violet-chat-export",
     "version": 1,
     "messages": [
       {"role": "user" | "assistant", "content": "...", "timestamp": "2026-11-01T09:15:00+08:00"}
     ],
     "memories": [
       {"content": "...", "kind": "fact" | "event" | "core", "timestamp": "2026-11-01T09:20:00+08:00"}
     ]
   }
2. Violet Control Center chat export JSON (contains "exported_at" + "messages" with "created_at").
3. JSON Lines (`.jsonl`): one message JSON object per line (`role`, `content`, optional `timestamp`/`created_at`).

Workflow: stage(stream, filename) -> preview(token, db) -> commit(token, db, channel=..., ...).
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO

FORMAT_ID = "violet-chat-export"
FORMAT_VERSION = 1
MAX_UPLOAD = 20 * 1024 * 1024          # 20 MB
MAX_MESSAGES = 50_000
MAX_MEMORIES = 5_000
MAX_CONTENT_CHARS = 10_000
STAGE_TTL = 1800                       # 30 minutes
MAX_STAGED = 8

_TZ_DEFAULT = timezone(timedelta(hours=8))
_VALID_ROLES = {"user", "assistant"}
_VALID_MEM_KINDS = {"fact", "event", "core", "background"}

_lock = threading.Lock()
_staged: dict[str, dict[str, Any]] = {}


class ChatImportError(ValueError):
    """User-facing validation or staging error."""


def sample_template() -> dict[str, Any]:
    """Canonical downloadable template demonstrating the required import format."""
    return {
        "format": FORMAT_ID,
        "version": FORMAT_VERSION,
        "messages": [
            {
                "role": "user",
                "content": "早上好，今天天气挺不错的",
                "timestamp": "2026-11-01T09:00:00+08:00",
            },
            {
                "role": "assistant",
                "content": "早呀，出门记得带件薄外套",
                "timestamp": "2026-11-01T09:01:00+08:00",
            },
        ],
        "memories": [
            {
                "kind": "fact",
                "content": "用户喜欢在周末去书店看书",
                "timestamp": "2026-11-01T09:05:00+08:00",
            }
        ],
    }


def _normalize_timestamp(raw: Any, fallback: datetime) -> str:
    if isinstance(raw, (int, float)) and raw > 0:
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=_TZ_DEFAULT).isoformat(timespec="seconds")
        except (OSError, OverflowError, ValueError):
            pass
    text = str(raw or "").strip()
    if text:
        cand = text.replace("Z", "+00:00") if text.endswith("Z") else text
        try:
            dt = datetime.fromisoformat(cand)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_TZ_DEFAULT)
            return dt.isoformat(timespec="seconds")
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(text, fmt).replace(tzinfo=_TZ_DEFAULT)
                    return dt.isoformat(timespec="seconds")
                except ValueError:
                    continue
    return fallback.isoformat(timespec="seconds")


def _parse_messages(raw_list: Any) -> tuple[list[dict[str, str]], int]:
    if not isinstance(raw_list, list):
        raise ChatImportError("messages 字段必须是数组")
    if len(raw_list) > MAX_MESSAGES:
        raise ChatImportError(f"单次最多导入 {MAX_MESSAGES} 条消息（当前 {len(raw_list)} 条）")
    base = datetime.now(_TZ_DEFAULT) - timedelta(seconds=max(len(raw_list), 1) * 10)
    parsed: list[dict[str, str]] = []
    skipped = 0
    for idx, item in enumerate(raw_list):
        if not isinstance(item, dict):
            skipped += 1
            continue
        role = str(item.get("role") or "").strip().lower()
        if role not in _VALID_ROLES:
            skipped += 1
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            skipped += 1
            continue
        if len(content) > MAX_CONTENT_CHARS:
            content = content[:MAX_CONTENT_CHARS]
        ts_raw = item.get("timestamp") if item.get("timestamp") is not None else item.get("created_at")
        ts = _normalize_timestamp(ts_raw, base + timedelta(seconds=idx * 10))
        parsed.append({"role": role, "content": content, "timestamp": ts})
    parsed.sort(key=lambda m: m["timestamp"])
    return parsed, skipped


def _parse_memories(raw_list: Any) -> tuple[list[dict[str, str]], int]:
    if raw_list is None:
        return [], 0
    if not isinstance(raw_list, list):
        raise ChatImportError("memories 字段必须是数组")
    if len(raw_list) > MAX_MEMORIES:
        raise ChatImportError(f"单次最多导入 {MAX_MEMORIES} 条记忆（当前 {len(raw_list)} 条）")
    now = datetime.now(_TZ_DEFAULT)
    parsed: list[dict[str, str]] = []
    skipped = 0
    for idx, item in enumerate(raw_list):
        if not isinstance(item, dict):
            skipped += 1
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            skipped += 1
            continue
        kind = str(item.get("kind") or "fact").strip().lower()
        if kind not in _VALID_MEM_KINDS:
            kind = "fact"
        ts_raw = item.get("timestamp") if item.get("timestamp") is not None else item.get("created_at")
        ts = _normalize_timestamp(ts_raw, now + timedelta(seconds=idx))
        parsed.append({"kind": kind, "content": content[:2000], "timestamp": ts})
    return parsed, skipped


def parse_payload(raw_bytes: bytes, filename: str = "") -> dict[str, Any]:
    """Validate and parse standard JSON or JSONL payload into normalized messages & memories."""
    if not raw_bytes:
        raise ChatImportError("上传文件为空")
    try:
        text = raw_bytes.decode("utf-8-sig").strip()
    except UnicodeDecodeError as exc:
        raise ChatImportError("文件必须是 UTF-8 编码的 JSON 或 JSONL") from exc
    if not text:
        raise ChatImportError("文件内容为空")

    ext = Path(filename or "").suffix.lower()
    if ext == ".jsonl" or (not text.startswith("{") and not text.startswith("[")):
        rows: list[Any] = []
        for lineno, line in enumerate(text.splitlines(), 1):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except ValueError as exc:
                raise ChatImportError(f"JSONL 第 {lineno} 行解析失败：{exc}") from exc
            rows.append(obj)
        messages, skipped_msgs = _parse_messages(rows)
        memories, skipped_mems = [], 0
        detected = "jsonl"
    else:
        try:
            doc = json.loads(text)
        except ValueError as exc:
            raise ChatImportError(f"JSON 解析失败：{exc}") from exc
        if isinstance(doc, list):
            messages, skipped_msgs = _parse_messages(doc)
            memories, skipped_mems = [], 0
            detected = "json-array"
        elif isinstance(doc, dict):
            fmt = doc.get("format")
            if fmt is not None and fmt != FORMAT_ID:
                raise ChatImportError(f"不支持的文件格式 format={fmt!r}，请使用 {FORMAT_ID!r}")
            ver = doc.get("version")
            if ver is not None and ver != FORMAT_VERSION:
                raise ChatImportError(f"不支持的格式版本 version={ver!r}，当前支持版本 {FORMAT_VERSION}")
            if "messages" not in doc and "memories" not in doc:
                raise ChatImportError("JSON 对象必须包含 messages 或 memories 字段")
            messages, skipped_msgs = _parse_messages(doc.get("messages") or [])
            memories, skipped_mems = _parse_memories(doc.get("memories"))
            detected = FORMAT_ID if fmt == FORMAT_ID else ("violet-export" if "exported_at" in doc else "json")
        else:
            raise ChatImportError("顶层内容必须是 JSON 对象或数组")

    if not messages and not memories:
        raise ChatImportError("没有解析到任何有效的消息或记忆（role 必须为 user 或 assistant，且 content 非空）")

    return {
        "detected_format": detected,
        "messages": messages,
        "memories": memories,
        "skipped_messages": skipped_msgs,
        "skipped_memories": skipped_mems,
    }


def _gc_locked(now: float) -> None:
    expired = [k for k, v in _staged.items() if now - v["created_at"] > STAGE_TTL]
    for k in expired:
        _staged.pop(k, None)
    while len(_staged) >= MAX_STAGED:
        oldest = min(_staged, key=lambda k: _staged[k]["created_at"])
        _staged.pop(oldest, None)


def stage(stream: BinaryIO, filename: str = "") -> str:
    """Read upload stream up to MAX_UPLOAD, validate, and stage in memory with an opaque token."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_UPLOAD:
            raise ChatImportError(f"上传文件超过大小上限（{MAX_UPLOAD // (1024 * 1024)} MB）")
        chunks.append(chunk)
    parsed = parse_payload(b"".join(chunks), filename=filename)
    token = secrets.token_urlsafe(24)
    now = time.time()
    with _lock:
        _gc_locked(now)
        _staged[token] = {"created_at": now, "filename": (filename or "import.json")[:120], **parsed}
    return token


def check_token(token: str) -> dict[str, Any]:
    now = time.time()
    with _lock:
        _gc_locked(now)
        entry = _staged.get(token)
        if entry is None:
            raise ChatImportError("导入预览已过期或不存在，请重新上传文件")
        return entry


def preview(token: str, db) -> dict[str, Any]:
    """Return metadata & counts only (never leaks message text)."""
    entry = check_token(token)
    msgs = entry["messages"]
    mems = entry["memories"]
    return {
        "token": token,
        "filename": entry["filename"],
        "format": entry["detected_format"],
        "counts": {
            "messages": len(msgs),
            "user_messages": sum(1 for m in msgs if m["role"] == "user"),
            "assistant_messages": sum(1 for m in msgs if m["role"] == "assistant"),
            "memories": len(mems),
            "skipped_messages": entry["skipped_messages"],
            "skipped_memories": entry["skipped_memories"],
        },
        "time_range": {
            "from": msgs[0]["timestamp"] if msgs else None,
            "to": msgs[-1]["timestamp"] if msgs else None,
        },
    }


def commit(
    token: str,
    db,
    *,
    channel: str | None = None,
    messages: bool = True,
    memories: bool = True,
) -> dict[str, Any]:
    """Insert staged messages & memories into the active/target channel scope, deduplicating existing rows."""
    from ai import memory_scope

    entry = check_token(token)
    scope = memory_scope.for_channel(channel) if channel else memory_scope.current()
    target_channel = channel or "import"

    imported_msgs = 0
    duplicate_msgs = 0
    imported_mems = 0
    duplicate_mems = 0

    with memory_scope.use(scope):
        if messages and entry["messages"]:
            existing = {
                (r["role"], str(r["created_at"])[:19], r["content"])
                for r in db.fetch_all("SELECT role, created_at, content FROM messages")
            }
            for m in entry["messages"]:
                key = (m["role"], m["timestamp"][:19], m["content"])
                if key in existing:
                    duplicate_msgs += 1
                    continue
                direction = "incoming" if m["role"] == "user" else "outgoing"
                db.add_message(
                    m["role"],
                    direction,
                    "text",
                    m["content"],
                    created_at=m["timestamp"],
                    channel=target_channel,
                )
                existing.add(key)
                imported_msgs += 1

        if memories and entry["memories"]:
            existing_events = {
                r["content"]
                for r in db.fetch_all("SELECT content FROM event_memories")
            }
            existing_core = {
                r["content"]
                for r in db.fetch_all("SELECT content FROM core_memories")
            }
            for mem in entry["memories"]:
                content = mem["content"]
                kind = mem["kind"]
                if kind == "core":
                    if content in existing_core:
                        duplicate_mems += 1
                        continue
                    db.add_core_memory(f"import_{imported_mems + 1}", "imported", content)
                    existing_core.add(content)
                    imported_mems += 1
                else:
                    if content in existing_events:
                        duplicate_mems += 1
                        continue
                    db.add_event_memory(content, category=kind, kind=kind)
                    existing_events.add(content)
                    imported_mems += 1

    with _lock:
        _staged.pop(token, None)

    return {
        "imported_messages": imported_msgs,
        "duplicate_messages": duplicate_msgs,
        "imported_memories": imported_mems,
        "duplicate_memories": duplicate_mems,
        "scope": scope,
        "channel": target_channel,
    }
