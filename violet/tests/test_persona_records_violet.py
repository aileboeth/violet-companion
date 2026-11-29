"""0.7.55: every persona has ONE set of records, whatever the main persona is (ai/memory_scope.template_scope,
persona_templates.store_owner / _records_for_switch)."""

from __future__ import annotations

import json

import pytest

from tests.test_chat_import_violet import SAME, _sample_payload, admin, env_guard, upload_payload  # noqa: F401


@pytest.fixture()
def clean_scopes(violetdb):
    """The violetdb fixture empties the persona files too (conftest)."""
    yield violetdb


def count(db, scope, table="messages"):
    from ai import memory_scope
    with memory_scope.use(scope):
        return db.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]


def import_chat(admin, channel="telegram", persona="dafeiyu"):
    raw = json.dumps(_sample_payload(), ensure_ascii=False).encode("utf-8")
    p = upload_payload(admin, raw, "chat.json").get_json()["data"]
    r = admin.post(f"/api/control/chat-import/{p['token']}/commit", headers=SAME, json={
        "confirm": True, "channel": channel, "messages": True, "memories": True, "persona": persona, "kind": "partner"})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["data"]


def test_persona_keeps_her_records_when_she_becomes_the_main_persona(admin, clean_scopes):
    from ai import memory_scope
    from ai import persona_templates as pt
    db = clean_scopes
    db.add_user_message("text", "Violet 时代的一句", channel="wechat")
    import_chat(admin)
    assert memory_scope.for_channel("telegram") == "dafeiyu" and count(db, "dafeiyu") == 4
    r = admin.post("/api/persona/switch", headers=SAME, json={"template": "dafeiyu", "memory": "keep", "confirm": True})
    assert r.status_code == 200 and r.get_json()["records"] == "own"
    assert memory_scope.for_channel("telegram") == "dafeiyu" and memory_scope.for_channel("wechat") == "dafeiyu"
    assert count(db, "dafeiyu") == 4 and count(db, "dafeiyu", "core_memories") == 2
    assert count(db, memory_scope.MAIN) == 1 and pt.store_owner() == "violet"
    assert memory_scope.label(memory_scope.MAIN).startswith("Violet") and "dafeiyu" in memory_scope.all_scopes()
    r = admin.post("/api/persona/switch", headers=SAME, json={"template": "violet", "memory": "keep", "confirm": True})
    assert r.get_json()["records"] == "own"
    assert memory_scope.for_channel("wechat") == memory_scope.MAIN and memory_scope.for_channel("telegram") == "dafeiyu"
    assert count(db, "dafeiyu") == 4 and count(db, memory_scope.MAIN) == 1


def test_a_server_already_in_the_broken_state_is_repaired_on_start(admin, clean_scopes):
    from ai import memory_scope
    from ai import persona_templates as pt
    db = clean_scopes
    import_chat(admin)
    info = json.loads((pt.control_dir() / "persona.json").read_text(encoding="utf-8")) \
        if (pt.control_dir() / "persona.json").is_file() else {}
    info.update(template="dafeiyu")
    info.pop("store", None)
    pt._write(pt.control_dir() / "persona.json", info)
    memory_scope.split_channels(db)
    assert pt.store_owner() == "violet"
    assert memory_scope.for_channel("telegram") == "dafeiyu" and count(db, "dafeiyu") == 4


def test_keep_takes_over_the_records_of_the_persona_she_replaces(admin, clean_scopes):
    from ai import memory_scope
    from ai import persona_templates as pt
    db = clean_scopes
    db.add_user_message("text", "主文件里的一句", channel="wechat")
    r = admin.post("/api/persona/switch", headers=SAME, json={"template": "gentle", "memory": "keep", "confirm": True})
    assert r.get_json()["records"] == "took_over" and pt.store_owner() == "gentle"
    assert memory_scope.for_channel("wechat") == memory_scope.MAIN and count(db, memory_scope.MAIN) == 1
    import_chat(admin, channel="wechat")
    pt.set_channel("wechat", None)
    admin.post("/api/persona/switch", headers=SAME, json={"template": "dafeiyu", "memory": "keep", "confirm": True})
    assert memory_scope.for_channel("wechat") == "dafeiyu"
    own_messages = count(db, "dafeiyu")
    r = admin.post("/api/persona/switch", headers=SAME, json={"template": "genki", "memory": "keep", "confirm": True})
    assert r.get_json()["records"] == "took_over" and r.get_json()["took_over"] == "dafeiyu"
    assert memory_scope.for_channel("wechat") == "genki" and count(db, "genki") == own_messages
    assert "dafeiyu" not in db.scope_files()


def test_clear_empties_only_the_new_persona_s_records(admin, clean_scopes):
    from ai import memory_scope
    db = clean_scopes
    import_chat(admin)
    db.add_user_message("text", "Violet 的一句", channel="wechat")
    r = admin.post("/api/persona/switch", headers=SAME, json={"template": "dafeiyu", "memory": "clear", "confirm": True})
    assert r.status_code == 200 and r.get_json()["archive"]
    assert count(db, "dafeiyu", "core_memories") == 0 and count(db, "dafeiyu", "event_memories") == 0
    assert count(db, memory_scope.MAIN) == 1


def test_persona_page_says_which_channels_use_each_persona(admin, clean_scopes):
    import_chat(admin)
    d = admin.get("/api/persona/templates", headers=SAME).get_json()
    assert d["used_by"]["dafeiyu"] == ["Telegram（还没添加）"] and d["used_by"]["violet"] == ["微信"]
    assert d["records"]["dafeiyu"] == 4
    assert any(c["id"] == "telegram" and c["template"] == "dafeiyu" for c in d["channels"])
