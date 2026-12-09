"""Regression tests for v0.7.89 persona tuning, quiet childhood anchor, daily shareable coverage,
chat.v4.txt natural pacing, legacy v1.2.0 hash migration, and < 3600 system prompt budget.

Offline only: uses temp data dirs; zero network calls.
"""

from __future__ import annotations

import copy
import json
import os
from datetime import date, timedelta, timezone

import pytest

from ai.settings import PROJECT_ROOT


@pytest.fixture()
def isolated_data(tmp_path, monkeypatch):
    import ai.control_config as cc

    saved = dict(os.environ)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("VIOLET_DATA_DIR", str(data_dir))
    monkeypatch.setenv("VIOLET_ENV_FILE", str(tmp_path / "missing.env"))
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    cc._CHECKED_INSTALLER_V1.clear()
    yield data_dir
    os.environ.clear()
    os.environ.update(saved)
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    cc._CHECKED_INSTALLER_V1.clear()


def _load_tpl(key: str) -> dict:
    return json.loads((PROJECT_ROOT / "persona" / "templates" / f"{key}.json").read_text(encoding="utf-8"))


def _all_daily_items(daily_obj: dict) -> list[dict]:
    out = []
    for spec in (daily_obj or {}).values():
        if isinstance(spec, dict):
            out.extend(spec.get("items") or [])
    return out


# ---------------------------------------------------------------------------
# 1. quiet.json (v1.3.0): childhood anchor, secrecy boundary, anti-melt restraint
# ---------------------------------------------------------------------------

def test_quiet_v130_childhood_anchor_and_notebook_seed():
    q = _load_tpl("quiet")
    assert q["version"] == "1.4.0"
    assert q["daily_quiet_probability"] == pytest.approx(0.25)

    # Childhood anchor in origin & backstory_late (unlocked at Stage 2+; comforted + played together; forgotten by user)
    origin = q["origin"]
    for kw in ("显赫家族", "小时候", "偷跑", "偶遇", "安慰", "陪她玩", "忘", "旧笔记本"):
        assert kw in origin, kw
    assert "雨伞" not in origin
    assert q["origin_early"] and "小时候" not in q["origin_early"] and "联姻" not in q["origin_early"]
    assert q["origin_unlock_stage"] == 2
    # Gender-neutral owner pronoun across quiet.json so _owner_who() flips cleanly without leaking "对他"
    assert "他" not in json.dumps(q, ensure_ascii=False)

    backstory_late_blob = "\n".join(q["backstory_late"])
    for kw in ("小时候", "安慰", "陪玩", "旧笔记本最前面"):
        assert kw in backstory_late_blob, kw
    assert "小时候" not in "\n".join(q["backstory"])

    # Second story seed (quiet_hidden_notebook) seamlessly ties into the forgotten childhood encounter
    nb_seed = next(s for s in q["story_seeds"] if s["key"] == "quiet_hidden_notebook")
    assert nb_seed["tone"] == "drama" and nb_seed["stage_min"] == 2
    for kw in ("旧笔记本最前面", "旧日期", "旧涂鸦", "便签", "小时候", "偷跑", "安慰", "玩了一会儿", "忘"):
        assert kw in nb_seed["premise"], kw
    assert "便签" in nb_seed["initial_hook"] and "旧日期" in nb_seed["initial_hook"]


def test_quiet_v130_early_stages_prevent_premature_melting_and_robotic_habits():
    q = _load_tpl("quiet")
    stages = q["stages"]
    assert len(stages) == 5
    assert [s["label"] for s in stages[:2]] == ["清冷克制", "不动声色"]
    assert [s["days"] for s in stages] == [0, 3, 8, 16, 28]

    s0 = stages[0]["text"]
    s1 = stages[1]["text"]
    # Stage 0 explicitly forbids melting / echoing cheesy lines on casual compliments & forbids riddler stonewalling
    for banned_phrase in ("我会当真的", "我会记很久", "因为是你", "你是认真的？"):
        assert banned_phrase in s0 and ("严禁回" in s0 or "绝不" in s0)
    assert "客套话不必说" in s0 and "你想多了" in s0
    assert "绝不神神秘秘卖关子" in s0 and "小时候" not in s0
    assert "不打太极敷衍" in s1 and "童年" not in s1

    # Examples & Stage 0 sample must NOT model premature melting, ellipsis spam, or robotic trailing periods
    sample0 = stages[0]["sample"]
    assert not sample0.startswith("……")
    for cheesy in ("我会当真的", "我会记很久", "因为是你", "你是认真的"):
        assert cheesy not in sample0
        assert all(cheesy not in ex for ex in q["examples"])
    assert not any(ex.startswith("……") for ex in q["examples"])
    assert not any(ex.endswith("。") for ex in q["examples"])
    assert any("图书馆" in ex and "你那边" in ex for ex in q["examples"])

    habits = "\n".join(q["communication_habits"])
    assert "两行" in habits and "句号" in habits and "绝不每句开头都加" in habits
    assert "刚忙完，现在闲着" in habits

    avoid = "\n".join(q["avoid"])
    assert "按现在的阶段来" in avoid and "执念与占有欲" in avoid
    assert "禁谜语人空转" in avoid


# ---------------------------------------------------------------------------
# 2. Cast differentiation & lightweight anchors (never copy quiet's forgotten-encounter plot)
# ---------------------------------------------------------------------------

def test_cast_differentiation_anchors_and_violet_pure_initial():
    ss = _load_tpl("stepsister")
    ch = _load_tpl("childhood")
    jr = _load_tpl("junior")
    vi = _load_tpl("violet")

    assert ss["version"] == "1.4.0"
    assert ch["version"] == "1.4.0"
    assert jr["version"] == "1.4.0"

    # Distinct grounded anchors per cast member
    assert any("刚搬来第一晚" in b and "拖鞋" in b and "台灯" in b for b in ss["backstory"])
    assert any("冰棍" in b and "统一口径" in b for b in ch["backstory"])
    assert any("笨拙方案" in b and "逐页认真看完" in b for b in jr["backstory"])

    # None of the other personas copy quiet's "forgotten childhood encounter" motif
    for key, tpl in (("stepsister", ss), ("childhood", ch), ("junior", jr), ("violet", vi)):
        blob = json.dumps(tpl, ensure_ascii=False)
        assert "旧笔记本最前面" not in blob, key
        assert "偷跑出来躲着" not in blob, key
        assert "早已忘光" not in blob and "早忘了" not in blob, key

    # Default violet stays pure initial acquaintance without injected backstory or built-in relation
    assert "relation" not in vi and "backstory" not in vi
    assert vi["stages"][0]["label"] == "初识慢热"

    # Cast early stages also guard against misreading casual compliments as confessions, and examples omit stiff periods
    for key, tpl in (("stepsister", ss), ("childhood", ch), ("junior", jr)):
        assert "不莫名当真" in tpl["stages"][1]["text"] or "不莫名当成表白" in tpl["stages"][1]["text"], key
        assert not any(ex.endswith("。") for ex in tpl["examples"]), key


# ---------------------------------------------------------------------------
# 3. Daily shareable coverage (>= 10/24 across all 3 slots) + drama arc resilience
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key", ("quiet", "stepsister", "childhood", "junior"))
def test_anime_personas_daily_shareable_coverage_and_drama_resilience(key, isolated_data, violetdb, monkeypatch):
    from ai import persona_templates as pt
    from ai.daily_life import DailyLife, _UPBEAT_OUTING_RE

    tpl = _load_tpl(key)
    daily = tpl["daily"]
    all_items = _all_daily_items(daily)
    assert len(all_items) == 24

    total_shareable = 0
    total_calm_shareable = 0
    for slot in ("morning", "afternoon", "evening"):
        items = daily[slot]["items"]
        shareable = [i for i in items if i.get("shareable")]
        assert len(shareable) >= 3, (key, slot, len(shareable))
        total_shareable += len(shareable)
        calm_shareable = [
            i for i in shareable
            if str(i.get("mood") or "").lower() != "upbeat"
            and not i.get("outing")
            and not _UPBEAT_OUTING_RE.search(f"{i.get('done', '')} {i.get('doing', '')}")
        ]
        assert len(calm_shareable) >= 2, (key, slot, len(calm_shareable))
        total_calm_shareable += len(calm_shareable)

    assert 10 <= total_shareable <= 14, (key, total_shareable)
    assert total_calm_shareable >= total_shareable // 2, (key, total_calm_shareable, total_shareable)

    # During an active drama story arc, DailyLife must still yield shareable calm indoor items (no starvation)
    monkeypatch.setenv("VIOLET_DAILY_LIFE", "1")
    pt.switch(violetdb, key, "keep")
    now_iso = "2026-12-01T20:00:00+08:00"
    violetdb.execute(
        "INSERT INTO story_arcs (arc_key, title, tone, status, premise, last_advanced_at, created_at, updated_at) "
        "VALUES (?, '测试剧情危机', 'drama', 'active', '测试危机', ?, ?, ?)",
        (f"drama-{key}", now_iso, now_iso, now_iso),
    )
    dl = DailyLife(violetdb)
    dl.daily = {**dl.daily, "quiet_day_probability": 0.0}
    tz = timezone(timedelta(hours=8))
    planned = [item for offset in range(20) for item in dl.plan_for(date(2026, 12, 1) + timedelta(days=offset), tz)]
    assert planned, key
    assert any(item["shareable"] for item in planned), f"{key} produced 0 shareable items during active drama arc"


# ---------------------------------------------------------------------------
# 4. Legacy v1.2.0 SHA-256 registration & lossless auto-migration
# ---------------------------------------------------------------------------

def test_legacy_v120_hashes_registered_and_daily_migrates_losslessly(isolated_data, violetdb):
    from ai import persona_templates as pt
    from ai.persona import PersonaCore

    expected_v120_file_hashes = {
        "quiet": "d272226c10129cb12028b7d8028d3e7fe377907693d095f0af13ce9542d16fb9",
        "stepsister": "58a3eb67c9fb5254c6631b48fca4d3d47e8c675833bdcdf7e15d8bca4cb9f4c8",
        "childhood": "5ff389fd43361448050beb0a7032a138cce2af59ece1eee135f7b21ccc2778d1",
        "junior": "a863d27c0ed353f73e66973eeef369b64bb4fee2fcc398483d4cedd5aec3b6a9",
    }
    expected_v120_daily_hashes = {
        "quiet": "361da2592838a0abc7359fbb4856ad18ae4e7617db548346a64492967adbb499",
        "stepsister": "d09e150d6c539a5251d376d5aa523fdec0ee8fb6c1254097ef135fff89a98a77",
        "childhood": "1a85813ba0ea28df662b27e8b471ba590465e0e84fa728a55d85e5e18cb88bc3",
        "junior": "adda61fdf5b7f749e7057cf58da1063e87eec05a24e5195c3706f18b1847e4e7",
    }
    for key, fsha in expected_v120_file_hashes.items():
        assert fsha in pt._LEGACY_SHIPPED_FILE_SHA256[key], key
        assert expected_v120_daily_hashes[key] in pt._LEGACY_SHIPPED_DAILY_SHA256[key], key

    # Simulate a hand-edited v1.2.0 quiet.json copy whose `daily` block is still the unmodified v1.2.0 3-shareable daily
    v120_quiet_daily = copy.deepcopy(_load_tpl("quiet")["daily"])
    for slot_items in v120_quiet_daily.values():
        for item in slot_items["items"]:
            if item["done"] not in {
                "下午在图书馆最里面的单人座看了一下午书",
                "在书店最里面的架子前站了会儿，挑了一本很冷门的旧书",
                "晚上关着大灯只开台灯，安静看了一部老电影",
            }:
                item.pop("shareable", None)
    assert pt._canonical_sha256(v120_quiet_daily) == expected_v120_daily_hashes["quiet"]

    pt.switch(violetdb, "quiet", "keep", name="小唯")
    hand_edited = copy.deepcopy(PersonaCore.load().data)
    hand_edited["version"] = "1.2.0"
    hand_edited["personality"] = ["管理员手改过的专属性格"]
    hand_edited["daily"] = v120_quiet_daily
    (pt.control_dir() / "persona_core.json").write_text(json.dumps(hand_edited, ensure_ascii=False), encoding="utf-8")

    upgraded = PersonaCore.load().data
    assert upgraded["personality"] == ["管理员手改过的专属性格"]
    assert upgraded["identity"]["name"] == "小唯"
    assert sum(1 for i in _all_daily_items(upgraded["daily"]) if i.get("shareable")) == 12


# ---------------------------------------------------------------------------
# 5. chat.v4.txt natural pacing, anti-robotic format, sticker reminder & budget
# ---------------------------------------------------------------------------

def test_chat_v4_prompt_natural_pacing_and_sticker_reminder():
    v4 = (PROJECT_ROOT / "persona" / "chat_prompt_versions" / "chat.v4.txt").read_text(encoding="utf-8")
    assert "干啥呢" in v4 and "具体近况" in v4
    assert "[[表情:N]]" in v4 and "表情包" in v4
    assert "两行" in v4 and "句号" in v4 and "机器腔" in v4
    assert len(v4) < 720, len(v4)


# ---------------------------------------------------------------------------
# 6. Strict < 3,600 char system prompt gate across all 5 core personas & all stages
# ---------------------------------------------------------------------------

def test_all_five_core_personas_system_prompt_under_3600_across_all_stages(isolated_data, violetdb, monkeypatch):
    from ai import persona_templates as pt
    from ai.agents import ChatAgent
    from ai.agents.base_agent import _CALL_CONTEXT
    from ai.tool_manager import Catalog, abilities_note, direct_note

    monkeypatch.delenv("CHAT_LLM_PROMPT", raising=False)
    agent = ChatAgent()
    ctx = {"direct_tools": [], "tool_note": direct_note([]), "abilities_note": abilities_note(Catalog(), [])}

    for key in ("violet", "quiet", "stepsister", "childhood", "junior"):
        tpl = _load_tpl(key)
        pt.switch(violetdb, key, "keep")
        for st_idx in range(len(tpl.get("stages") or [])):
            pt.set_stage(None, st_idx)
            tok = _CALL_CONTEXT.set(dict(ctx))
            try:
                sys_prompt = agent.build_context_messages("今天有点累")[0]["content"]
            finally:
                _CALL_CONTEXT.reset(tok)
            assert len(sys_prompt) < 3600, f"{key} stage {st_idx} bloated to {len(sys_prompt)} chars"
        pt.set_stage(None, None)
