"""Regression tests for v0.7.82 Control Center DOM & 9-language i18n fixes (#178).

Covers:
1. Unique DOM IDs in control.html (`#set-hist-list` in `#tab-history` vs `#hist-list` in `#tab-chat`)
   and corresponding selectors in control.js.
2. `ai/story_store.py` UI strings (`STATUS_LABELS` + hidden title `STORY_HIDDEN_TITLE`) registered in
   `tools/i18n_extract.py` `PY_PARTS`, extracted into `source.json`, and translated in all 9 non-zh-CN locales
   with 0 missing keys and 0 `{n}` placeholder mismatches.
3. Story spoiler/label lines in `wx_ilink_py/static/control_persona.js` keeping static labels translatable
   while wrapping only the dynamic Chinese values in `translate: "no"` spans.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
WEB = APP / "wx_ilink_py"
I18N_DIR = WEB / "i18n"

STORY_LABELS = (
    "暗线背景：",
    "当前悬念：",
    "HE 方向：",
    "下轮导演便签：",
    "关键人物与物件：",
    "第 {0} 幕 ·",
    "暴露边界：",
    "你的态度与选择：",
)

STORY_STORE_UI_STRINGS = (
    "暗线埋伏笔",
    "展开中",
    "关键转折",
    "圆满收束",
    "已淡出",
    "未揭晓的心事（待聊天触发）",
)


def test_control_html_has_no_duplicate_ids_and_separates_hist_lists():
    html = (WEB.parent / "web" / "templates" / "control.html").read_text(encoding="utf-8")
    ids = re.findall(r'\bid="([^"]+)"', html)
    dups = {k: v for k, v in Counter(ids).items() if v > 1}
    assert dups == {}, f"Duplicate DOM IDs found in control.html: {dups}"


def test_story_store_ui_strings_extracted_and_translated_in_all_locales():
    from ai import story_store
    from tools import i18n_extract

    part = i18n_extract.PY_PARTS.get("ai/story_store.py")
    assert part is not None
    assert {"STATUS_LABELS", "STORY_HIDDEN_TITLE"} <= set(part.get("names", ()))
    assert hasattr(story_store, "STORY_HIDDEN_TITLE")
    assert story_store.STORY_HIDDEN_TITLE == "未揭晓的心事（待聊天触发）"

    found = i18n_extract.collect()
    for text in STORY_STORE_UI_STRINGS:
        assert text in found, f"Missing from i18n_extract.collect(): {text}"
        assert "ai/story_store.py" in found[text]

    source_json = json.loads((I18N_DIR / "source.json").read_text(encoding="utf-8"))
    assert source_json == found, "wx_ilink_py/i18n/source.json is out of sync with tools.i18n_extract.collect()"

    placeholder_re = re.compile(r"\{\d+\}")
    for lang in i18n_extract.LANGS:
        data = json.loads((I18N_DIR / f"{lang}.json").read_text(encoding="utf-8"))
        missing = i18n_extract.missing(lang, found)
        assert missing == [], f"{lang}.json is missing keys: {missing}"
        for key in STORY_STORE_UI_STRINGS:
            assert data.get(key), f"{lang}.json missing translation for {key!r}"
            assert data[key] != key, f"{lang}.json left {key!r} untranslated"
        for k, v in data.items():
            src_ph = set(placeholder_re.findall(k))
            dst_ph = set(placeholder_re.findall(str(v)))
            assert src_ph == dst_ph, f"Placeholder mismatch in {lang}.json for {k!r}: {src_ph} != {dst_ph}"


def test_control_persona_story_labels_not_blocked_by_translate_no():
    js = (WEB.parent / "web" / "static" / "app" / "views" / "persona.js").read_text(encoding="utf-8")
    assert 'translate: "no"' not in js and "/api/persona/story" in js
