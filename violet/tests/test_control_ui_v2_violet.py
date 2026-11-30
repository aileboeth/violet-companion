"""Control Center 2.0 frontend & security contract tests."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_JS_DIR = ROOT / "web" / "static" / "app"
TOKEN = os.environ["VIOLET_ADMIN_TOKEN"]
SAME = {"Origin": "http://localhost"}


def test_control_ui_v2_no_forbidden_sinks_and_all_8_motion_modules_present():
    js_files = sorted(APP_JS_DIR.rglob("*.js"))
    assert len(js_files) >= 18
    forbidden = (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
        "localStorage",
        "sessionStorage",
    )
    for path in js_files:
        text = path.read_text(encoding="utf-8")
        for sink in forbidden:
            assert sink not in text, f"{path.name} contains forbidden sink {sink!r}"

    motion_dir = APP_JS_DIR / "motion"
    for mod in ("spring.js", "tilt.js", "morph.js", "shared.js", "odometer.js", "chart.js", "sheet.js", "cascade.js", "press.js"):
        assert (motion_dir / mod).is_file(), f"missing motion module: {mod}"


def test_control_page_serves_v2_shell_inlined_css_and_bilingual_script(tmp_path, monkeypatch, violetdb):
    from web import create_app

    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    app = create_app(client=None, violetdb=violetdb, admin_token=TOKEN, data_dir=str(tmp_path / "data"))
    app.testing = True
    c = app.test_client()
    assert c.post("/auth/login", data={"token": TOKEN}, headers=SAME).status_code == 302

    # Default zh-CN page
    r_zh = c.get("/control")
    assert r_zh.status_code == 200
    html_zh = r_zh.get_data(as_text=True)
    assert '<script type="module" src="/static/app/main.js"></script>' in html_zh
    assert "@property --v-conic-angle" in html_zh  # CSS inlined cleanly
    assert "/control/i18n.js" not in html_zh

    # English cookie -> loads /control/i18n.js?lang=en
    c.set_cookie("violet_lang", "en")
    r_en = c.get("/control")
    assert r_en.status_code == 200
    assert "/control/i18n.js?lang=en" in r_en.get_data(as_text=True)

    # Static ESM entrypoint & motion module are served cleanly
    assert c.get("/static/app/main.js").status_code == 200
    assert c.get("/static/app/motion/chart.js").status_code == 200


def test_control_ui_v2_bugfix_contracts():
    """Guard against regressions of v0.7.84 Control Center 2.0 UI/API schema bugs."""
    css = (APP_JS_DIR / "app.css").read_text(encoding="utf-8")
    # 2-col grids stretch equal-height cards; no top-jagged align-items: start
    assert ".v-grid-2 { grid-template-columns: repeat(2, minmax(0, 1fr)); }" in css
    assert ".v-card-foot" in css

    sheet = (APP_JS_DIR / "motion" / "sheet.js").read_text(encoding="utf-8")
    assert 'initialSnap = "expanded"' in sheet
    assert "paddingBottom" in sheet

    persona = (APP_JS_DIR / "views" / "persona.js").read_text(encoding="utf-8")
    assert "tplData.current.template" in persona

    channels = (APP_JS_DIR / "views" / "channels.js").read_text(encoding="utf-8")
    assert "login.logged_in" in channels
    assert "wechatMerged" in channels
    assert 'get(`/api/control/qq/screen' in channels
    assert "shotMeta.x" in channels and "shotMeta.y" in channels
    assert "reloadChannels" not in channels  # never tear down Channels page while QQ screen is open
    assert "contextmenu" in channels

    memory = (APP_JS_DIR / "views" / "memory.js").read_text(encoding="utf-8")
    assert "downloadFile" in memory
    assert "t.state" in memory
    assert "X-Filename" in memory
    assert "/api/control/chat-import/template?download=1" in memory

    media = (APP_JS_DIR / "views" / "media.js").read_text(encoding="utf-8")
    assert "describe: true" in media
    assert "readAsDataURL" in media
    assert 'put("/api/images/visual-profile", { patch' in media

    models = (APP_JS_DIR / "views" / "models.js").read_text(encoding="utf-8")
    assert "health.device_connected" in models
    assert "relay.device_url" in models

    # Sub-tab views using staging nodes must never reload into detached clear(host)
    for view_name in ("media.js", "memory.js", "system.js"):
        src = (APP_JS_DIR / "views" / view_name).read_text(encoding="utf-8")
        assert "clear(host)" not in src or view_name == "media.js" and src.count("clear(host)") == 1
        assert "renderStickers(clear(" not in src
        assert "renderImages(clear(" not in src
        assert "renderMemoryLayers(clear(" not in src
        assert "renderHistoryAndImport(clear(" not in src
        assert "renderRemindersAndSchedule(clear(" not in src
        assert "renderSettingsEditor(clear(" not in src
        assert "renderMaintenance(clear(" not in src


