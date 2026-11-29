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
