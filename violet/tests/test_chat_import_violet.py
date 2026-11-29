"""Tests for generic standard-format chat history & memory import (ai/chat_import.py)."""

from __future__ import annotations

import io
import json
import os

import pytest

from tests.fakes import FakeILinkClient
from tests.test_control_center_p901 import TOKEN, login, make_app

SAME = {"Origin": "http://localhost"}


@pytest.fixture()
def env_guard(tmp_path, monkeypatch):
    import ai.control_config as cc
    saved = dict(os.environ)
    data = tmp_path / "data"
    monkeypatch.setenv("VIOLET_DATA_DIR", str(data))
    monkeypatch.setenv("VIOLET_ENV_FILE", str(tmp_path / "missing.env"))
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    yield data
    os.environ.clear()
    os.environ.update(saved)
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None


@pytest.fixture()
def admin(env_guard, violetdb, monkeypatch):
    app = make_app(env_guard, violetdb, monkeypatch=monkeypatch)
    c, _ = login(app, TOKEN)
    return c


def _sample_payload() -> dict:
    return {
        "format": "violet-chat-export",
        "version": 1,
        "messages": [
            {"role": "user", "content": "早上好呀", "timestamp": "2026-11-01T08:30:00+08:00"},
            {"role": "assistant", "content": "早安，今天有课吗", "timestamp": "2026-11-01T08:31:00+08:00"},
            {"role": "user", "content": "上午两节高数", "timestamp": "2026-11-01T08:32:00+08:00"},
            {"role": "assistant", "content": "加油，下课记得吃午饭", "timestamp": "2026-11-01T08:33:00+08:00"},
        ],
        "memories": [
            {"kind": "core", "content": "用户在读计算机专业", "timestamp": "2026-11-01T09:00:00+08:00"},
            {"kind": "core", "content": "用户喜欢打羽毛球", "timestamp": "2026-11-01T09:01:00+08:00"},
            {"kind": "fact", "content": "上午有高数课", "timestamp": "2026-11-01T09:02:00+08:00"},
        ],
    }


def upload_payload(admin, raw: bytes, filename: str = "chat.json"):
    return admin.post(
        "/api/control/chat-import/upload",
        data=raw,
        headers={**SAME, "X-Filename": filename},
        content_type="application/octet-stream",
    )


def test_template_endpoint_returns_standard_format(admin):
    r = admin.get("/api/control/chat-import/template")
    assert r.status_code == 200
    data = r.get_json()["data"]
    assert data["format"] == "violet-chat-export" and data["version"] == 1
    assert len(data["template"]["messages"]) >= 2

    dl = admin.get("/api/control/chat-import/template?download=1")
    assert dl.status_code == 200 and "attachment" in dl.headers.get("Content-Disposition", "")
    parsed = json.loads(dl.data.decode("utf-8"))
    assert parsed["format"] == "violet-chat-export"


def test_standard_json_upload_preview_commit_and_dedup(admin, violetdb):
    raw = json.dumps(_sample_payload(), ensure_ascii=False).encode("utf-8")
    r = upload_payload(admin, raw, "history.json")
    assert r.status_code == 200, r.get_json()
    prev = r.get_json()["data"]
    assert prev["format"] == "violet-chat-export"
    assert prev["counts"]["messages"] == 4
    assert prev["counts"]["user_messages"] == 2
    assert prev["counts"]["assistant_messages"] == 2
    assert prev["counts"]["memories"] == 3
    # Preview must NOT leak raw message text
    assert "早上好呀" not in json.dumps(prev, ensure_ascii=False)

    # Confirm required
    r_no = admin.post(f"/api/control/chat-import/{prev['token']}/commit", headers=SAME, json={"channel": "napcat"})
    assert r_no.status_code == 400

    # Commit succeeds
    r_ok = admin.post(
        f"/api/control/chat-import/{prev['token']}/commit",
        headers=SAME,
        json={"confirm": True, "channel": "napcat", "messages": True, "memories": True},
    )
    assert r_ok.status_code == 200, r_ok.get_json()
    res = r_ok.get_json()["data"]
    assert res["imported_messages"] == 4 and res["duplicate_messages"] == 0
    assert res["imported_memories"] == 3 and res["duplicate_memories"] == 0

    # Re-uploading and committing same payload deduplicates 100%
    prev2 = upload_payload(admin, raw, "history.json").get_json()["data"]
    res2 = admin.post(
        f"/api/control/chat-import/{prev2['token']}/commit",
        headers=SAME,
        json={"confirm": True, "channel": "napcat", "messages": True, "memories": True},
    ).get_json()["data"]
    assert res2["imported_messages"] == 0 and res2["duplicate_messages"] == 4
    assert res2["imported_memories"] == 0 and res2["duplicate_memories"] == 3


def test_jsonl_and_violet_export_formats_supported(admin, violetdb):
    jsonl = "\n".join([
        json.dumps({"role": "user", "content": "第一句", "timestamp": "2026-11-02T10:00:00+08:00"}, ensure_ascii=False),
        json.dumps({"role": "assistant", "content": "第二句", "created_at": "2026-11-02T10:01:00+08:00"}, ensure_ascii=False),
        json.dumps({"role": "system", "content": "应被忽略"}, ensure_ascii=False),
    ]).encode("utf-8")
    r = upload_payload(admin, jsonl, "log.jsonl")
    assert r.status_code == 200
    prev = r.get_json()["data"]
    assert prev["format"] == "jsonl"
    assert prev["counts"]["messages"] == 2 and prev["counts"]["skipped_messages"] == 1

    # Violet's own exported chat JSON format (exported_at + created_at)
    exported = json.dumps({
        "exported_at": "2026-11-03T12:00:00+08:00",
        "messages": [
            {"role": "user", "content": "导出再导入", "created_at": "2026-11-03T11:00:00+08:00"},
        ],
    }, ensure_ascii=False).encode("utf-8")
    r2 = upload_payload(admin, exported, "violet-chat-2026-11-03.json")
    assert r2.status_code == 200
    assert r2.get_json()["data"]["format"] == "violet-export"
    assert r2.get_json()["data"]["counts"]["messages"] == 1


def test_validation_rejects_bad_format_version_oversize_and_invalid_json(monkeypatch):
    from ai import chat_import

    with pytest.raises(chat_import.ChatImportError):
        chat_import.parse_payload(b"not-json", "bad.json")
    with pytest.raises(chat_import.ChatImportError):
        chat_import.parse_payload(json.dumps({"format": "other-app", "version": 1, "messages": []}).encode())
    with pytest.raises(chat_import.ChatImportError):
        chat_import.parse_payload(json.dumps({"format": "violet-chat-export", "version": 99, "messages": []}).encode())
    with pytest.raises(chat_import.ChatImportError):
        chat_import.parse_payload(json.dumps({"format": "violet-chat-export", "version": 1, "messages": []}).encode())

    monkeypatch.setattr(chat_import, "MAX_UPLOAD", 128)
    with pytest.raises(chat_import.ChatImportError):
        chat_import.stage(io.BytesIO(b"x" * 256), "big.json")
