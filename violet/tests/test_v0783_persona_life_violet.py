"""Regression tests for v0.7.83 persona, DailyLife, LifeEngine, social prompt, and template migration fixes.

Offline only: uses temp data dirs and FakeLLM; zero network calls.
"""

from __future__ import annotations

import copy
import json
import os
from datetime import date, datetime, timedelta, timezone

import pytest

from ai.settings import PROJECT_ROOT
from tests.fakes import FakeLLM, default_responders, install_fake_llm


@pytest.fixture()
def isolated_data(tmp_path, monkeypatch):
    import ai.control_config as cc
    from ai import memes

    saved = dict(os.environ)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("VIOLET_DATA_DIR", str(data_dir))
    monkeypatch.setenv("VIOLET_ENV_FILE", str(tmp_path / "missing.env"))
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    cc._CHECKED_INSTALLER_V1.clear()
    memes._INDEX.stamp = None
    yield data_dir
    os.environ.clear()
    os.environ.update(saved)
    cc._ORIGINALS.clear()
    cc._DEFAULT_STORE = None
    cc._CHECKED_INSTALLER_V1.clear()
    memes._INDEX.stamp = None


def _load_template(key: str) -> dict:
    return json.loads((PROJECT_ROOT / "persona" / "templates" / f"{key}.json").read_text(encoding="utf-8"))


def _all_daily_items(daily_obj: dict) -> list[dict]:
    items = []
    for spec in (daily_obj or {}).values():
        if isinstance(spec, dict):
            items.extend(spec.get("items") or [])
    return items


# ---------------------------------------------------------------------------
# 1. quiet.json complete tone, safety redline, daily, and interest overhaul
# ---------------------------------------------------------------------------

def test_quiet_template_tone_safety_daily_and_interests():
    q = _load_template("quiet")
    assert q["daily_quiet_probability"] == pytest.approx(0.45)

    # All 12 cozy/weather/knitting/Seed#2-spoiler items removed
    daily_items = _all_daily_items(q["daily"])
    daily_text = "\n".join(f"{i['done']} {i['doing']}" for i in daily_items)
    for banned in (
        "小雏菊", "浅灰毛线", "新开的拉面", "草莓牛奶", "洋甘菊", "听了会儿雨声",
        "在车站等车", "织了半截围巾", "绕毛线", "明天的便当", "旧票根", "放在枕边",
    ):
        assert banned not in daily_text, banned

    for slot in ("morning", "afternoon", "evening"):
        assert len(q["daily"][slot]["items"]) >= 8

    shareable = [i for i in daily_items if i.get("shareable")]
    assert 1 <= len(shareable) <= 3
    for item in shareable:
        assert not any(w in item["done"] for w in ("洗", "擦", "叠", "收拾", "雨", "毛线", "票根"))

    weekday_marked = [i for i in daily_items if i.get("weekdays_only")]
    assert len(weekday_marked) >= 4

    # Stage 0 / tone / voice overhaul without breaking safety redlines
    assert "腕戴旧发绳" not in q["identity"]["self_description"]
    assert "高冷" in q["relation"]["text"] and "冷漠疏离" in q["relation"]["text"]
    stage0 = q["stages"][0]["text"]
    assert "失落" in stage0 and "当真" in stage0 and "我收下了" in stage0 and "主动亲近" in stage0
    assert "耳尖发烫" in stage0 and "损友语气" in stage0
    assert "呀" not in q["stages"][0]["sample"]
    assert all("呀" not in ex for ex in q["examples"])
    assert any("当真" in ex for ex in q["examples"])

    avoid = "".join(q["avoid"])
    assert len(q["avoid"]) >= 4
    for redline in ("按现在的阶段来", "伤害自己", "疏远", "不查看、不删改", "道歉并停下来"):
        assert redline in avoid, redline

    # long_term_interests moved off knitting and fully covered by life_interests
    interest_keys = [i["key"] for i in q["long_term_interests"]]
    assert "knitting" not in interest_keys
    assert set(interest_keys) <= set(q["life_interests"])


# ---------------------------------------------------------------------------
# 2. Cast templates, violet/persona_core sync, life_config, retired templates
# ---------------------------------------------------------------------------

def test_cast_and_retired_templates_daily_stage0_and_regex_sync():
    # stepsister
    ss = _load_template("stepsister")
    assert ss["stages"][0]["label"] != "客气同住"
    assert "把懂事做饭当盔甲" not in ss["origin"]
    assert "八年" in ss["stages"][0]["text"] and "外人" in ss["stages"][0]["text"]
    assert "做饭收拾是我分内的事" in ss["stages"][0]["text"] and "绝不当听话保姆" in ss["stages"][0]["text"]
    assert any("做饭收拾是我分内的事" in a and "冷半度" in a for a in ss["avoid"])
    assert ss["daily_quiet_probability"] == pytest.approx(0.35)
    ss_items = _all_daily_items(ss["daily"])
    ss_text = "\n".join(f"{i['done']} {i['doing']}" for i in ss_items)
    for removed in ("菜市场挑", "阳台上的花", "蜂蜜水", "公用自习室"):
        assert removed not in ss_text, removed
    assert 1 <= sum(1 for i in ss_items if i.get("shareable")) <= 3
    assert {i["key"] for i in ss["long_term_interests"]} <= set(ss["life_interests"])

    # childhood
    ch = _load_template("childhood")
    assert ch["daily_quiet_probability"] == pytest.approx(0.25)
    ch_items = _all_daily_items(ch["daily"])
    ch_text = "\n".join(i["done"] for i in ch_items)
    assert "跟家里通了十分钟电话" not in ch_text
    assert any("烂摊子" in i["done"] or "兜底" in i["done"] or "硬说自己不累" in i["done"] for i in ch_items)
    assert 1 <= sum(1 for i in ch_items if i.get("shareable")) <= 3
    assert {i["key"] for i in ch["long_term_interests"]} <= set(ch["life_interests"])

    # junior
    jr = _load_template("junior")
    assert jr["daily_quiet_probability"] == pytest.approx(0.25)
    jr_items = _all_daily_items(jr["daily"])
    jr_text = "\n".join(i["done"] for i in jr_items)
    assert "奶茶店排了二十分钟队" not in jr_text and "和纸胶带" not in jr_text
    for kw in ("实验", "课堂录音"):
        matched = [i for i in jr_items if kw in i["done"]]
        assert matched and all(i.get("weekdays_only") is True for i in matched), kw
    assert 1 <= sum(1 for i in jr_items if i.get("shareable")) <= 3
    assert {i["key"] for i in jr["long_term_interests"]} <= set(jr["life_interests"])

    # violet / persona_core regex sync & life_config shareable discipline
    violet_tpl = _load_template("violet")
    core = json.loads((PROJECT_ROOT / "persona" / "persona_core.json").read_text(encoding="utf-8"))
    assert core["forbidden_backstory"]["patterns"] == violet_tpl["forbidden_backstory"]["patterns"]
    assert any("去?(上班|下班|加班|出差|实习)" in p for p in core["forbidden_backstory"]["patterns"])

    lc = json.loads((PROJECT_ROOT / "persona" / "life_config.json").read_text(encoding="utf-8"))
    assert lc["daily"]["items_per_day"] == [1, 2]
    lc_items = _all_daily_items(lc["daily"]["slots"])
    lc_shareable = [i for i in lc_items if i.get("shareable")]
    assert 2 <= len(lc_shareable) <= 3
    for item in lc_shareable:
        assert not any(chore in item["done"] for chore in ("洗", "擦", "换了干净的床单", "收拾房间", "码齐"))

    # retired templates calm / gentle / genki
    for key in ("calm", "gentle", "genki"):
        tpl = _load_template(key)
        assert isinstance(tpl.get("daily"), dict) and set(tpl["daily"]) == {"morning", "afternoon", "evening"}
        assert tpl.get("daily_quiet_probability") is not None
        assert isinstance(tpl.get("life_interests"), dict) and tpl["life_interests"]
    genki = _load_template("genki")
    assert "同学" not in genki["_title"] and "同班" not in genki["_summary"]


# ---------------------------------------------------------------------------
# 3. chat.v4.txt tone expansion & stage-direction ban
# ---------------------------------------------------------------------------

def test_chat_v4_prompt_tone_and_no_stage_directions():
    v4 = (PROJECT_ROOT / "persona" / "chat_prompt_versions" / "chat.v4.txt").read_text(encoding="utf-8")
    assert "挺好的" in v4 and "我就收下了" in v4 and "随时找我" in v4
    assert "潜台词" in v4 and "停顿" in v4
    assert "小说旁白式动作描写" in v4 and "低头攥着发绳" in v4 and "按灭屏幕" in v4
    # Still concise
    assert len(v4) < 720, len(v4)


# ---------------------------------------------------------------------------
# 4. DailyLife warmth invariance, quiet probability, repeat window, weekends, drama arc, shareable JSON
# ---------------------------------------------------------------------------

def test_daily_life_warmth_invariance_quiet_prob_and_shareable_storage(isolated_data, violetdb, monkeypatch):
    from ai import persona_templates as pt
    from ai.daily_life import DailyLife
    from ai.relationship import proactive_pace

    monkeypatch.setenv("VIOLET_DAILY_LIFE", "1")
    tz = timezone(timedelta(hours=8))

    # proactive_pace preserves all keys with non-inflating daily settings across all levels 0..3
    for lvl in range(4):
        pace = proactive_pace(lvl)
        assert set(pace) >= {
            "interval_scale", "after_user_scale", "delay_scale",
            "daily_min_items", "allow_quiet_day", "max_daily_offers",
        }
        assert pace["daily_min_items"] == 1
        assert pace["allow_quiet_day"] is True
        assert pace["max_daily_offers"] == 1

    # Stage change mid-conversation must NEVER retroactively mutate plan_for(day)
    pt.switch(violetdb, "quiet", "keep")
    dl = DailyLife(violetdb)
    test_days = [date(2026, 11, 1) + timedelta(days=i) for i in range(20)]

    pt.set_stage(None, 0)
    plans_s0 = {d: [(i["slot"], i["done"], i["start"].isoformat()) for i in dl.plan_for(d, tz)] for d in test_days}
    pt.set_stage(None, 3)
    plans_s3 = {d: [(i["slot"], i["done"], i["start"].isoformat()) for i in dl.plan_for(d, tz)] for d in test_days}
    assert plans_s0 == plans_s3
    assert all(len(v) <= 2 for v in plans_s0.values())

    # Per-persona daily_quiet_probability: quiet (0.45) produces more quiet days than junior (0.25) over 120 days
    sample_days = [date(2026, 1, 1) + timedelta(days=i) for i in range(120)]
    pt.switch(violetdb, "quiet", "keep")
    quiet_empty = sum(1 for d in sample_days if not DailyLife(violetdb).plan_for(d, tz))
    pt.switch(violetdb, "junior", "keep")
    junior_empty = sum(1 for d in sample_days if not DailyLife(violetdb).plan_for(d, tz))
    assert quiet_empty > junior_empty >= 10

    # _store() ALWAYS writes boolean "shareable" in source_detail JSON
    now = datetime(2026, 11, 20, 21, 30, tzinfo=tz)
    monkeypatch.setattr(violetdb, "now", lambda: now.isoformat())
    dl_store = DailyLife(violetdb)
    row_true = dl_store._store({
        "slot": "evening", "label": "晚上", "done": "测试可分享项", "doing": "在测试",
        "shareable": True, "start": datetime(2026, 11, 20, 19, 0, tzinfo=tz), "minutes": 45,
        "uid": "daily:2026-11-20:share_true",
    }, now)
    row_false = dl_store._store({
        "slot": "morning", "label": "上午", "done": "测试普通项", "doing": "在测试普通",
        "start": datetime(2026, 11, 20, 9, 0, tzinfo=tz), "minutes": 45,
        "uid": "daily:2026-11-20:share_false",
    }, now)
    assert row_true is not None and json.loads(row_true["source_detail"])["shareable"] is True
    assert row_false is not None and json.loads(row_false["source_detail"])["shareable"] is False


def test_daily_life_ensure_today_backfill_no_consecutive_duplicate_and_weekend_filter(
    isolated_data, violetdb, monkeypatch
):
    from ai import persona_templates as pt
    from ai.daily_life import DailyLife

    monkeypatch.setenv("VIOLET_DAILY_LIFE", "1")
    tz = timezone(timedelta(hours=8))

    # Build a tiny 2-item single-slot custom config so consecutive days MUST rely on repeat_window_days
    tiny_cfg = {
        "daily": {
            "enabled": True,
            "seed_salt": "dedup-test",
            "quiet_day_probability": 0.0,
            "items_per_day": [1, 1],
            "duration_minutes": 45,
            "backfill_days": 2,
            "repeat_window_days": 5,
            "slots": {
                "morning": {
                    "label": "上午",
                    "hours": [8, 10],
                    "items": [
                        {"done": "A事项：做了早饭", "doing": "在做早饭"},
                        {"done": "B事项：整理桌面", "doing": "在整理桌面"},
                        {"done": "C事项：擦了杯子", "doing": "在擦杯子"},
                    ],
                }
            },
        }
    }
    # Use default violet (no persona daily override)
    pt.switch(violetdb, "violet", "keep")
    now = datetime(2026, 11, 22, 22, 0, tzinfo=tz)
    monkeypatch.setattr(violetdb, "now", lambda: now.isoformat())
    dl = DailyLife(violetdb, config=tiny_cfg)
    dl.ensure_today(now)
    dl.recent(now)

    rows = violetdb.fetch_all(
        "SELECT substr(occurred_at, 1, 10) AS d, content FROM life_events WHERE source = 'life_daily' ORDER BY occurred_at"
    )
    assert len(rows) == 3
    assert len({r["content"] for r in rows}) == 3, rows

    # Even if future day (11-26) is stored first and 11-25 is planned afterwards, bidirectional window avoids duplicate
    violetdb.execute("DELETE FROM life_events WHERE source = 'life_daily'")
    dl._store({
        "slot": "morning", "label": "上午", "done": "A事项：做了早饭", "doing": "在做早饭",
        "start": datetime(2026, 11, 26, 9, 0, tzinfo=tz), "minutes": 45, "uid": "daily:2026-11-26:morning",
    }, datetime(2026, 11, 26, 22, 0, tzinfo=tz))
    plan_25 = dl.plan_for(date(2026, 11, 25), tz)
    assert plan_25 and plan_25[0]["done"] != "A事项：做了早饭"

    # Weekend filtering across all 4 school personas: zero weekday-only or class/lab/bento/handout leaks
    forbidden_weekend_tokens = ("课堂", "讲义", "实验", "自习室", "便当", "小组作业", "车站等车", "早读", "早八", "高数", "专业课", "体育课", "社团活动室")
    start_sat = date(2026, 10, 10)
    assert start_sat.weekday() == 5
    for key in ("quiet", "stepsister", "childhood", "junior"):
        pt.switch(violetdb, key, "keep")
        dl_p = DailyLife(violetdb)
        dl_p.daily = {**dl_p.daily, "quiet_day_probability": 0.0}
        for w in range(8):
            for offset in (0, 1):
                d = start_sat + timedelta(days=w * 7 + offset)
                for item in dl_p.plan_for(d, tz):
                    text = f"{item['done']} {item['doing']}"
                    assert not any(tok in text for tok in forbidden_weekend_tokens), (key, d, item)


def test_daily_life_filters_upbeat_and_outing_items_during_active_drama_arc(isolated_data, violetdb, monkeypatch):
    from ai import persona_templates as pt
    from ai.daily_life import DailyLife

    monkeypatch.setenv("VIOLET_DAILY_LIFE", "1")
    tz = timezone(timedelta(hours=8))
    pt.switch(violetdb, "childhood", "keep")

    now_iso = "2026-11-21T20:00:00+08:00"
    violetdb.execute(
        "INSERT INTO story_arcs (arc_key, title, tone, status, premise, last_advanced_at, created_at, updated_at) "
        "VALUES ('crisis-1', '后街老店与家里的风波', 'drama', 'climax', '家里铺子遇到危机', ?, ?, ?)",
        (now_iso, now_iso, now_iso),
    )

    dl = DailyLife(violetdb)
    dl.daily = {**dl.daily, "quiet_day_probability": 0.0}
    forbidden_during_crisis = ("夜市", "球场打了会儿羽毛球", "老店吃了碗米线", "打游戏终于翻盘", "辣条")
    for offset in range(25):
        d = date(2026, 11, 1) + timedelta(days=offset)
        for item in dl.plan_for(d, tz):
            assert not any(tok in item["done"] for tok in forbidden_during_crisis), (d, item)

    # Resolved arc no longer restricts upbeat/outing items
    violetdb.execute("UPDATE story_arcs SET status = 'resolved' WHERE arc_key = 'crisis-1'")
    seen_all = [item["done"] for offset in range(40) for item in dl.plan_for(date(2026, 11, 1) + timedelta(days=offset), tz)]
    assert any(any(tok in done for tok in forbidden_during_crisis) for done in seen_all)


# ---------------------------------------------------------------------------
# 5. LifeEngine per-persona life_interests & install/persona RNG salting
# ---------------------------------------------------------------------------

def test_life_engine_per_persona_life_interests_and_seeded_uniqueness(isolated_data, violetdb, monkeypatch):
    from ai import persona_templates as pt
    from ai.daily_life import life_terms
    from ai.life_engine import LifeEngine
    from ai.life_store import LifeStore
    from ai.persona import life_config

    monkeypatch.setenv("VIOLET_LIFE_ENGINE", "1")
    tz = timezone(timedelta(hours=8))

    for key, expected_keys in (
        ("quiet", {"notes", "quiet_reading", "recommended"}),
        ("stepsister", {"cooking", "tidying", "photos", "drama"}),
        ("childhood", {"games", "sports", "old_movies", "old_things"}),
        ("junior", {"club", "notes", "practice", "tutorials"}),
    ):
        for table in ("life_threads", "life_plans", "life_events", "life_revisions", "life_engine_runs"):
            violetdb.execute(f"DELETE FROM {table}")
        pt.switch(violetdb, key, "keep")
        cfg = copy.deepcopy(life_config())
        cfg["daily_event_probability"] = 1.0
        cfg["new_thread_probability"] = 1.0
        cfg["weekly_max_events"] = 7
        engine = LifeEngine(violetdb, config=cfg)
        for d_idx in range(1, 7):
            engine.run_day(datetime(2026, 11, d_idx, 22, 0, tzinfo=tz))
        threads = LifeStore(violetdb).threads()
        assert threads, f"{key} produced zero LifeEngine threads"
        assert {t["interest_key"] for t in threads} <= expected_keys

    # life_terms recognizes active persona's life_interests items
    pt.switch(violetdb, "stepsister", "keep")
    assert "焦糖布丁" in life_terms("照着配方试做了一次焦糖布丁")


# ---------------------------------------------------------------------------
# 6. Personality-neutral describe(), GROUP_RULES outer mask, dynamic persona name
# ---------------------------------------------------------------------------

def test_neutral_relationship_describe_social_group_rules_and_dynamic_persona_names(isolated_data, violetdb, monkeypatch):
    from ai import persona_templates as pt
    from ai.life_proposer_llm import LLMProposer
    from ai.persona import PersonaCore, PersonaDynamics, life_config
    from ai.relationship import RelationshipView, describe
    from ai.semantic_guard import SemanticGuard
    from ai.social import prompts as social_prompts

    # relationship.describe() is personality-neutral at warmth 0
    desc0 = describe(RelationshipView(stage="new"))
    assert "温柔、有点害羞" not in desc0
    assert "按你的性格自然相处" in desc0

    # GROUP_RULES & PRIVATE_RULES strengthen outer-cold / timid personas while keeping backward-compat phrases
    assert "爱接话的普通群友" in social_prompts.GROUP_RULES
    assert "安静内向" in social_prompts.GROUP_RULES
    assert "外冷疏离" in social_prompts.GROUP_RULES and "怕生怯懦" in social_prompts.GROUP_RULES
    assert "你们玩得开心" in social_prompts.GROUP_RULES
    assert "外冷疏离" in social_prompts.PRIVATE_RULES

    # Active persona name replaces hardcoded "Violet" in PersonaDynamics, LLMProposer, and SemanticGuard
    pt.switch(violetdb, "quiet", "keep")
    core = PersonaCore.load()
    assert core.data["identity"]["name"] == "朝雾唯"

    dyn = PersonaDynamics(violetdb)
    dyn.propose("opinion.books", "opinion", "最近更爱看冷门旧书", "聊到书店", evidence_kind="conversation")
    rendered_dyn = dyn.render()
    assert "【朝雾唯 最近慢慢形成的变化" in rendered_dyn and "Violet" not in rendered_dyn

    proposer = LLMProposer(life_config(), violetdb, core)
    msgs_prop = proposer._messages({"title": "读《雪国》", "item": "雪国"}, [])
    assert "朝雾唯" in msgs_prop[0]["content"] and "Violet" not in msgs_prop[0]["content"]

    monkeypatch.setenv("VIOLET_SEMANTIC_GUARD", "on")
    monkeypatch.setenv("VIOLET_SEMANTIC_GUARD_MODEL", "fake-sem")
    fake = install_fake_llm(monkeypatch, FakeLLM({
        **default_responders(),
        "fake-sem": lambda kw: json.dumps({"results": [{"line_index": 0, "verdict": "not_a_claim", "evidence_event_ids": [], "reason": "ok"}]}),
    }))
    from types import SimpleNamespace
    sg = SemanticGuard(violetdb)
    sg.review([SimpleNamespace(check="unrecorded_experience", line="我昨天去了海边", semantic=None)])
    sem_call = fake.calls_for("fake-sem")[0]
    assert "朝雾唯" in sem_call["messages"][0]["content"] and "Violet" not in sem_call["messages"][0]["content"]


# ---------------------------------------------------------------------------
# 7. Safe template migration for existing installs (unmodified vs customized)
# ---------------------------------------------------------------------------

def test_template_migration_upgrades_unmodified_copies_without_overwriting_custom_edits(isolated_data, violetdb):
    from ai import persona_templates as pt
    from ai.persona import PersonaCore

    # Construct a legacy v1.0.0 copy of quiet.json (matching v0.7.82 before overhaul)
    legacy_daily = {
        "morning": {
            "label": "上午", "hours": [8, 11],
            "items": [
                {"done": "早上在车站等车，看了会儿书", "doing": "在车站等车"},
                {"done": "上课的时候把笔记写得很整齐", "doing": "在上课"},
                {"done": "在便利店买了一盒草莓牛奶", "doing": "在便利店"},
                {"done": "早早到了教室，坐在靠窗的角落擦了擦桌面", "doing": "在教室靠窗的位置坐着"},
                {"done": "出门前检查了一遍包里的两把折叠伞", "doing": "在收拾出门的包"},
                {"done": "给借来的书包了一层干净的透明书皮", "doing": "在给书包书皮"},
                {"done": "路过花店时停下来看了一会儿白色的小雏菊", "doing": "路过花店看花"},
                {"done": "早上起来煮了一小碗白粥，安安静静吃完了", "doing": "在吃早饭"},
            ],
        },
        "afternoon": {
            "label": "下午", "hours": [13, 17],
            "items": [
                {"done": "下午在图书馆最里面的位置看了一下午书", "doing": "在图书馆看书"},
                {"done": "织了半截围巾，颜色有点挑不好", "doing": "在织围巾"},
                {"done": "一个人去吃了家新开的拉面", "doing": "在吃拉面"},
                {"done": "把书桌上的便签重新贴了一遍", "doing": "在整理书桌上的便签"},
                {"done": "去手工店挑了两团软软的浅灰毛线", "doing": "在手工店挑毛线"},
                {"done": "把夹在书页里的旧票根重新压平收好了", "doing": "在整理书签和票根"},
                {"done": "坐在树荫下的长椅上听了一会儿歌", "doing": "坐在长椅上听歌"},
                {"done": "把课堂讲义按日期一页页装进了文件夹", "doing": "在整理课堂讲义"},
            ],
        },
        "evening": {
            "label": "晚上", "hours": [18, 21],
            "items": [
                {"done": "晚上看了一部安静的电影", "doing": "在看一部电影"},
                {"done": "试着做了明天的便当", "doing": "在做明天的便当"},
                {"done": "在本子上写了几行日记", "doing": "在写日记"},
                {"done": "在窗边听了会儿雨声", "doing": "在窗边听雨"},
                {"done": "把毛线团重新绕好，织完了剩下的几行", "doing": "在绕毛线织东西"},
                {"done": "泡了一杯温热的洋甘菊茶，捧着杯子暖手", "doing": "在泡花草茶"},
                {"done": "把便当盒洗干净擦干，整整齐齐收进橱柜", "doing": "在洗便当盒"},
                {"done": "睡前把明天的衣服叠好放在枕边", "doing": "在叠明天要穿的衣服"},
            ],
        },
    }

    # Case 1: Partially edited copy (user edited personality, left legacy daily unmodified) -> keeps edit, upgrades daily + backfills
    pt.switch(violetdb, "quiet", "keep", name="小唯")
    core_file = pt.control_dir() / "persona_core.json"
    partial = json.loads(core_file.read_text(encoding="utf-8"))
    partial["version"] = "1.0.0"
    partial["personality"] = ["用户自定义的性格"]
    partial["daily"] = copy.deepcopy(legacy_daily)
    partial.pop("life_interests", None)
    partial.pop("daily_quiet_probability", None)
    core_file.write_text(json.dumps(partial, ensure_ascii=False), encoding="utf-8")

    loaded = PersonaCore.load().data
    assert loaded["personality"] == ["用户自定义的性格"]
    assert loaded["identity"]["name"] == "小唯"
    assert "小雏菊" not in json.dumps(loaded["daily"], ensure_ascii=False)
    assert loaded["daily_quiet_probability"] == pytest.approx(0.45)
    assert "quiet_reading" in loaded["life_interests"]

    # Case 2: User customized daily -> NEVER overwrite user's daily, still backfill missing life_interests/quiet_prob
    custom_daily = copy.deepcopy(legacy_daily)
    custom_daily["morning"]["items"][0]["done"] = "用户亲手写的专属日常"
    partial["daily"] = custom_daily
    core_file.write_text(json.dumps(partial, ensure_ascii=False), encoding="utf-8")

    loaded2 = PersonaCore.load().data
    assert loaded2["daily"]["morning"]["items"][0]["done"] == "用户亲手写的专属日常"
    assert loaded2["daily_quiet_probability"] == pytest.approx(0.45)
    assert "quiet_reading" in loaded2["life_interests"]


# ---------------------------------------------------------------------------
# 8. System prompt character budget (< 3650 chars across all 5 main personas)
# ---------------------------------------------------------------------------

def test_system_prompt_char_budget_across_all_five_personas(isolated_data, violetdb, monkeypatch):
    from ai import persona_templates as pt
    from ai.agents import ChatAgent
    from ai.agents.base_agent import _CALL_CONTEXT
    from ai.tool_manager import Catalog, abilities_note, direct_note

    monkeypatch.delenv("CHAT_LLM_PROMPT", raising=False)
    agent = ChatAgent()
    ctx = {"direct_tools": [], "tool_note": direct_note([]), "abilities_note": abilities_note(Catalog(), [])}
    for key in ("violet", "quiet", "stepsister", "childhood", "junior"):
        pt.switch(violetdb, key, "keep")
        tok = _CALL_CONTEXT.set(dict(ctx))
        try:
            sys_prompt = agent.build_context_messages("今天有点累")[0]["content"]
        finally:
            _CALL_CONTEXT.reset(tok)
        assert len(sys_prompt) < 3650, f"{key} system prompt bloated to {len(sys_prompt)} chars"
