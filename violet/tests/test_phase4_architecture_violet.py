"""Phase 4 architecture tests: channel-agnostic web/, slimmed 6-group settings,
real 14-day telemetry series, and backed-up legacy DB table cleanup."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

TOKEN = os.environ["VIOLET_ADMIN_TOKEN"]
SAME = {"Origin": "http://localhost"}


@pytest.fixture()
def env_guard(tmp_path, monkeypatch):
    import ai.control_config as cc

    saved = dict(os.environ)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("VIOLET_DATA_DIR", str(data_dir))
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    yield data_dir
    os.environ.clear()
    os.environ.update(saved)
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None


def test_web_create_app_boots_cleanly_without_wechat_client(env_guard, violetdb):
    from web import create_app

    app = create_app(client=None, violetdb=violetdb, admin_token=TOKEN, data_dir=str(env_guard))
    app.testing = True
    c = app.test_client()
    assert c.post("/auth/login", data={"token": TOKEN}, headers=SAME).status_code == 302

    st = c.get("/api/status").get_json()
    assert st["logged_in"] is False and st["enabled"] is False

    wx = c.get("/api/control/wechat").get_json()["data"]
    assert wx["enabled"] is False and wx["logged_in"] is False
    assert c.post("/api/control/wechat/login", json={}, headers=SAME).status_code == 400

    ov = c.get("/api/control/overview").get_json()["data"]
    assert "series_14d" in ov and len(ov["series_14d"]) == 14


def test_slimmed_control_config_six_groups_and_legacy_json_compat(env_guard):
    from ai.control_config import BY_KEY, COMMON_KEYS, GROUPS, ControlStore

    assert list(GROUPS.keys()) == ["models", "chat", "proactive", "world", "capabilities", "system"]
    assert COMMON_KEYS <= set(BY_KEY)
    for dead in ("VIOLET_ONBOARDING", "VIOLET_SEMANTIC_GUARD", "VIOLET_LIFE_GENERATION_MODE", "VIOLET_VOICE_ENABLED"):
        assert dead not in BY_KEY

    # Legacy settings.json containing removed keys loads and applies without error
    store = ControlStore(env_guard)
    store.dir.mkdir(parents=True, exist_ok=True)
    store.settings_path.write_text(
        json.dumps({"revision": 3, "values": {"VIOLET_ONBOARDING": True, "DEBOUNCE_NORMAL": 7.5}}),
        encoding="utf-8",
    )
    env: dict[str, str] = {}
    store.apply_to_environ(env)
    assert env == {"DEBOUNCE_NORMAL": "7.5"}


def test_usage_daily_series_aggregates_real_db_rows(violetdb):
    from ai import usage

    today = violetdb.now()[:10]
    violetdb.execute(
        "INSERT INTO llm_usage (created_at, source, model, prompt_tokens, completion_tokens, cached_tokens, turn_id) "
        "VALUES (?, 'ChatAgent', 'gpt-test', 1200, 300, 600, 't1')",
        (f"{today}T10:00:00+08:00",),
    )
    violetdb.add_user_message("text", "你好呀")
    violetdb.add_assistant_message("text", "在呢")
    violetdb.add_proactive_event(event_type="check_in", status="sent", decision={"ok": True}, sent_messages=["早安"])

    series = usage.daily_series(violetdb, days=14)
    assert len(series) == 14
    last = series[-1]
    assert last["day"] == today
    assert last["tokens"] == 1500 and last["cached"] == 600 and last["calls"] == 1
    assert last["messages"] >= 2 and last["proactive"] >= 1


def test_legacy_table_stats_and_backed_up_cleanup_via_api(env_guard, tmp_path):
    from database import VioletDatabase
    from db.maintenance import legacy_table_stats
    from web import create_app

    iso_db = VioletDatabase(tmp_path / "legacy.db")
    try:
        # Seed some real data + synthetic legacy tables (simulating an upgraded pre-rebuild violet.db)
        iso_db.add_user_message("text", "重要聊天记录不能丢")
        iso_db.execute("CREATE TABLE IF NOT EXISTS memes (id INTEGER PRIMARY KEY, term TEXT)")
        iso_db.execute("INSERT INTO memes (term) VALUES ('old_meme')")
        iso_db.execute("CREATE TABLE IF NOT EXISTS eve_imports (id INTEGER PRIMARY KEY, note TEXT)")
        iso_db.execute("INSERT INTO eve_imports (note) VALUES ('old_eve')")

        before = legacy_table_stats(iso_db)
        assert before["has_legacy"] is True
        assert before["scopes"]["main"]["memes"] == 1
        assert before["scopes"]["main"]["eve_imports"] == 1

        app = create_app(client=None, violetdb=iso_db, admin_token=TOKEN, data_dir=str(env_guard))
        app.testing = True
        c = app.test_client()
        assert c.post("/auth/login", data={"token": TOKEN}, headers=SAME).status_code == 302

        # Endpoint inspects legacy tables
        r_stat = c.get("/api/control/maintenance/legacy-tables").get_json()["data"]
        assert r_stat["has_legacy"] is True and r_stat["total_tables"] >= 2

        # Requires confirm=true
        assert c.post("/api/control/maintenance/cleanup-legacy", json={}, headers=SAME).status_code == 400

        # Confirmed cleanup backs up DB, drops legacy tables, preserves core data
        r_clean = c.post("/api/control/maintenance/cleanup-legacy", json={"confirm": True}, headers=SAME)
        assert r_clean.status_code == 200
        body = r_clean.get_json()["data"]
        assert body["cleaned"] is True
        assert "memes" in body["dropped"]["main"] and "eve_imports" in body["dropped"]["main"]
        assert len(body["backups"]) == 1
        backup_path = Path(body["backups"][0])
        assert backup_path.is_file()

        # Verify backup actually contains the dropped legacy table
        bconn = sqlite3.connect(backup_path)
        try:
            assert bconn.execute("SELECT COUNT(*) FROM memes").fetchone()[0] == 1
        finally:
            bconn.close()

        # Verify live DB no longer has legacy tables, and core message is untouched
        after = legacy_table_stats(iso_db)
        assert after["has_legacy"] is False
        msgs = iso_db.get_recent_messages(10)
        assert any(m["content"] == "重要聊天记录不能丢" for m in msgs)
    finally:
        iso_db.close()


def test_env_file_loaded_before_violetdb_and_logging(tmp_path):
    """Under systemd, only VIOLET_ENV_FILE is passed in the environment; importing ai.chat must load it
    BEFORE opening VioletDatabase so VIOLET_DB_PATH points into data/, never read-only app/violet.db."""
    import os
    import subprocess
    import sys

    data_dir = tmp_path / "data"
    log_dir = tmp_path / "logs"
    data_dir.mkdir()
    log_dir.mkdir()
    db_file = data_dir / "violet.db"
    log_file = log_dir / "main.log"
    env_file = tmp_path / "violet.env"
    env_file.write_text(
        f"VIOLET_DATA_DIR={data_dir}\n"
        f"VIOLET_DB_PATH={db_file}\n"
        f"VIOLET_LOG_FILE={log_file}\n",
        encoding="utf-8",
    )
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("VIOLET_")}
    clean_env["VIOLET_ENV_FILE"] = str(env_file)
    violet_root = Path(__file__).resolve().parents[1]
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            "import ai.chat as c; from pathlib import Path; print(Path(c.violetdb.db_path).resolve()); c.violetdb.close()",
        ],
        cwd=str(violet_root),
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert Path(res.stdout.strip()) == db_file.resolve()
    assert db_file.is_file()
