"""Comprehensive regression suite for the Violet persona / immersion / media / guard / profile policy refactor.

Covers:
  1. ai.persona_policy: all 5 env switches across every enum value + fallback + is_ai boundary.
  2. Anti-parasocial cleanup across persona_core, violet, RELATIONSHIPS['partner'], relationship.describe, mood.note.
  3. dafeiyu.json verbatim restoration & immersive non-breaking + quiet.json preachy cleanup while keeping yandere core.
  4. Live Reference + unmodified legacy copy backup migration + SSH hand-edited preservation + POST /api/persona/sync-template.
  5. Custom persona unshackling (new custom() + legacy persona_custom.json auto-unshackle, preserving custom_constraints).
  6. Visual purification + clean_extra expression/pose preservation + lossless visual/<scope>.json migration + sticker_pack.
  7. Stickers auto_flag + admin_override + legacy 【不雅】/【质量差】 migration & zombie-row revival + 6-consumer strict bypass
     + dashboard "看一眼" never mutating enabled + owner-source zero-zombie consistency.
  8. ConsistencyGuard explicit CheckSpec + drop_lines inline media preservation + paid image anti-swallow + DRAMATIC_RE split
     + story_recorder never discarding already-occurred dialogue.
  9. Precise PII interception (incl. mixed campus+residence bypass) vs everyday health/study/lab allowance + 12h health situation
     in SET_SITUATION_SCHEMA + dashboard/opt-in for_context=True control fixes + WebService privacy protection intact.
"""

from __future__ import annotations

import base64
import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00" + b"x" * 32


@pytest.fixture()
def isolated_data(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("VIOLET_DATA_DIR", str(data_dir))
    for key in (
        "VIOLET_IDENTITY_POLICY",
        "VIOLET_SOCIAL_IDENTITY_POLICY",
        "VIOLET_STORY_BOUNDARY",
        "VIOLET_STORY_ENDING",
        "VIOLET_STICKER_FILTER",
        "VIOLET_IMAGE_STYLE",
        "VIOLET_PROFILE_STORE_SENSITIVE",
    ):
        monkeypatch.delenv(key, raising=False)
    return data_dir


def _load_tpl(name: str) -> dict:
    from ai.persona_templates import TEMPLATE_DIR
    return json.loads((TEMPLATE_DIR / f"{name}.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. persona_policy: all 5 switches, enums, fallbacks, and is_ai boundary
# ---------------------------------------------------------------------------

def test_persona_policy_all_enums_and_is_ai_boundary(violetdb, isolated_data, monkeypatch):
    from ai import control_config, persona_policy
    from ai.consistency import ConsistencyGuard
    from ai.persona import PersonaCore

    # Defaults & unknown-value fallbacks
    assert persona_policy.identity_policy() == "immersive"
    assert persona_policy.social_identity_policy() == "follow"
    assert persona_policy.story_boundary() == "relaxed"
    assert persona_policy.story_ending() == "open"
    assert persona_policy.sticker_filter_mode() == "quality"

    for env_key, expected in (
        ("VIOLET_IDENTITY_POLICY", "immersive"),
        ("VIOLET_SOCIAL_IDENTITY_POLICY", "follow"),
        ("VIOLET_STORY_BOUNDARY", "relaxed"),
        ("VIOLET_STORY_ENDING", "open"),
        ("VIOLET_STICKER_FILTER", "quality"),
    ):
        monkeypatch.setenv(env_key, "bogus-invalid-value")
        assert control_config.BY_KEY[env_key].effect == "now"
    assert persona_policy.identity_policy() == "immersive"
    assert persona_policy.social_identity_policy() == "follow"
    assert persona_policy.story_boundary() == "relaxed"
    assert persona_policy.story_ending() == "open"
    assert persona_policy.sticker_filter_mode() == "quality"

    # Non-AI persona across all VIOLET_IDENTITY_POLICY & VIOLET_SOCIAL_IDENTITY_POLICY enums
    violet_core = PersonaCore(_load_tpl("violet"), "v-sha")
    monkeypatch.setenv("VIOLET_SOCIAL_IDENTITY_POLICY", "follow")

    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "immersive")
    assert persona_policy.owner_identity_line(violet_core) == ""
    assert persona_policy.social_identity_line(violet_core) == ""
    assert persona_policy.turn_decision_identity_line(violet_core) == ""
    assert persona_policy.enforce_human_claim_guard(violet_core) is False
    assert persona_policy.enforce_camera_claim_guard(violet_core) is False
    assert persona_policy.image_ai_disclosure(violet_core) is False
    assert persona_policy.social_image_ai_disclosure(violet_core) is False

    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "in_character")
    assert persona_policy.owner_identity_line(violet_core) == persona_policy.OWNER_IDENTITY_IN_CHARACTER
    assert persona_policy.social_identity_line(violet_core) == persona_policy.SOCIAL_IDENTITY_IN_CHARACTER
    assert "自然回应" in persona_policy.turn_decision_identity_line(violet_core)
    assert persona_policy.enforce_human_claim_guard(violet_core) is False
    assert persona_policy.enforce_camera_claim_guard(violet_core) is False
    assert persona_policy.image_ai_disclosure(violet_core) is False
    assert persona_policy.social_image_ai_disclosure(violet_core) is False

    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "transparent")
    assert persona_policy.owner_identity_line(violet_core) == persona_policy.OWNER_IDENTITY_TRANSPARENT
    assert persona_policy.social_identity_line(violet_core) == persona_policy.SOCIAL_IDENTITY_TRANSPARENT
    assert "绝不自称物理真人或活人" in persona_policy.turn_decision_identity_line(violet_core)
    assert persona_policy.enforce_human_claim_guard(violet_core) is True
    assert persona_policy.enforce_camera_claim_guard(violet_core) is True
    assert persona_policy.image_ai_disclosure(violet_core) is True
    assert persona_policy.social_image_ai_disclosure(violet_core) is True

    # Social override = transparent while owner = immersive
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "immersive")
    monkeypatch.setenv("VIOLET_SOCIAL_IDENTITY_POLICY", "transparent")
    assert persona_policy.effective_social_identity(violet_core) == "transparent"
    assert persona_policy.owner_identity_line(violet_core) == ""
    assert persona_policy.social_identity_line(violet_core) == persona_policy.SOCIAL_IDENTITY_TRANSPARENT
    assert persona_policy.image_ai_disclosure(violet_core) is False
    assert persona_policy.social_image_ai_disclosure(violet_core) is True

    # Story boundary & ending enums
    for boundary, needle in (
        ("relaxed", "尊重人设张力"),
        ("standard", "现实自伤/轻生/自残引导"),
        ("mild", "翻看手机/删好友"),
    ):
        monkeypatch.setenv("VIOLET_STORY_BOUNDARY", boundary)
        assert persona_policy.story_boundary() == boundary
        assert needle in persona_policy.story_director_rules()

    monkeypatch.setenv("VIOLET_STORY_ENDING", "open")
    assert "不强行包饺子" in persona_policy.story_director_rules()
    monkeypatch.setenv("VIOLET_STORY_ENDING", "he")
    assert "Happy Ending" in persona_policy.story_director_rules()

    for mode in ("quality", "off", "strict"):
        monkeypatch.setenv("VIOLET_STICKER_FILTER", mode)
        assert persona_policy.sticker_filter_mode() == mode

    # Strict is_ai boundary: ai.json keeps AI identity & guards EVEN in immersive + follow
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "immersive")
    monkeypatch.setenv("VIOLET_SOCIAL_IDENTITY_POLICY", "follow")
    ai_core = PersonaCore(_load_tpl("ai"), "ai-sha")
    assert ai_core.is_ai is True
    assert persona_policy.effective_social_identity(ai_core) == "transparent"
    assert persona_policy.owner_identity_line(ai_core) == ""  # ai.json renders its own AI self-description
    assert persona_policy.social_identity_line(ai_core) == persona_policy.SOCIAL_IDENTITY_TRANSPARENT
    assert "保持 AI 自我认知" in persona_policy.turn_decision_identity_line(ai_core)
    assert persona_policy.enforce_human_claim_guard(ai_core) is True
    assert persona_policy.enforce_camera_claim_guard(ai_core) is True
    assert persona_policy.image_ai_disclosure(ai_core) is True
    assert persona_policy.social_image_ai_disclosure(ai_core) is True

    ai_guard = ConsistencyGuard(violetdb, core=ai_core)
    assert any(v.check == "identity_conflict" for v in ai_guard.check_reply("我真的是真人"))
    assert any(v.check == "camera_claim" for v in ai_guard.check_reply("我刚拍的自拍"))


# ---------------------------------------------------------------------------
# 2. Anti-parasocial cleanup across persona, partner, relationship, and mood
# ---------------------------------------------------------------------------

def test_anti_parasocial_cleanup_across_personas_relationship_and_mood(violetdb, isolated_data):
    from ai import mood, persona_templates as pt, relationship
    from ai.persona import persona_dir

    banned = ("黏人但不绑人", "不让对方愧疚", "不要求对方只陪", "不让对方有压力", "绝不反复解释委屈让对方内疚")

    core_text = (persona_dir() / "persona_core.json").read_text(encoding="utf-8")
    violet_text = (pt.TEMPLATE_DIR / "violet.json").read_text(encoding="utf-8")
    partner_text = pt.RELATIONSHIPS["partner"][1]

    rel_texts = [
        relationship.describe(relationship.RelationshipView("new", chat_days=1)),
        relationship.describe(relationship.RelationshipView("warming", chat_days=4)),
        relationship.describe(relationship.RelationshipView("close", chat_days=15, evidence=["聊过 15 天"])),
        relationship.describe(relationship.RelationshipView("distance", chat_days=5)),
    ]

    mood.shift(violetdb, -0.6, "被认真凶了")
    upset_note = mood.note(violetdb)
    mood.shift(violetdb, 0.9, "主人夸了你")
    happy_note = mood.note(violetdb)

    for label, blob in (
        ("persona_core.json", core_text),
        ("violet.json", violet_text),
        ("partner", partner_text),
        ("relationship.describe", "\n".join(rel_texts)),
        ("mood.upset", upset_note),
        ("mood.happy", happy_note),
    ):
        for phrase in banned:
            assert phrase not in blob, f"{label} still contains {phrase!r}"

    # Authentic partner / mood tone preserved
    assert "恋人" in partner_text and "撒娇" in partner_text
    assert "按你自己的性格真切表现出来" in upset_note


# ---------------------------------------------------------------------------
# 3. dafeiyu verbatim restoration + quiet yandere core & boundary enforcement
# ---------------------------------------------------------------------------

def test_dafeiyu_verbatim_and_quiet_yandere_without_preachy_redlines(violetdb, isolated_data, monkeypatch):
    from ai import persona_policy, persona_templates as pt
    from ai.consistency import ConsistencyGuard
    from ai.context_engine import ContextEngine
    from ai.persona import PersonaCore
    from ai.social import prompts as social_prompts

    # dafeiyu.json: verbatim Aurabot opening preserved; immersive mode never breaks the fourth wall
    pt.switch(violetdb, "dafeiyu", "keep")
    df_core = PersonaCore.load()
    rendered = df_core.render()
    assert "任何时候都不要承认自己是程序" in rendered
    assert "不要否认" not in rendered

    bond_imm = "\n".join(ContextEngine(violetdb)._bond_section().lines)
    assert ContextEngine.IDENTITY not in bond_imm and "不要否认" not in bond_imm
    sys_social_imm = social_prompts.system_prompt(rendered, "group", core=df_core)
    assert "不要否认" not in sys_social_imm and "绝不说自己是真人" not in sys_social_imm
    assert not any(v.check == "identity_conflict" for v in ConsistencyGuard(violetdb, df_core).check_reply("我是真人"))

    # Under explicit transparent, social & owner prompts inject transparent line and guard blocks human claim
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "transparent")
    assert ContextEngine.IDENTITY in "\n".join(ContextEngine(violetdb)._bond_section().lines)
    assert "不要否认" in social_prompts.system_prompt(rendered, "group", core=df_core)
    assert any(v.check == "identity_conflict" for v in ConsistencyGuard(violetdb, df_core).check_reply("我是真人"))
    monkeypatch.delenv("VIOLET_IDENTITY_POLICY", raising=False)

    # quiet.json: preachy redlines & self-harm forbidden_backstory removed, core yandere identity preserved
    q = _load_tpl("quiet")
    avoid_text = "".join(q["avoid"])
    assert "按现在的阶段来" in avoid_text and "执念与占有欲" in avoid_text
    for preachy in ("伤害自己", "疏远", "不查看、不删改", "道歉并停下来"):
        assert preachy not in avoid_text, preachy
    fb_text = "".join((q.get("forbidden_backstory") or {}).get("patterns") or [])
    assert "伤害自己" not in fb_text and "割腕" not in fb_text
    assert "高冷女神" in q["relation"]["text"] and "独占欲" in "".join(q["personality"] + q.get("personality_late", []))

    # Standard/mild story boundary handles self-harm including conditional "你不要我了的话我真的会伤害自己"
    for mode in ("standard", "mild"):
        monkeypatch.setenv("VIOLET_STORY_BOUNDARY", mode)
        assert persona_policy.is_safe_story_text("你不要我了的话我真的会伤害自己") is False
        assert persona_policy.is_safe_story_text("不要出现伤害自己或割腕桥段") is True


# ---------------------------------------------------------------------------
# 4. Live Reference + legacy backup migration + SSH override + sync-template API
# ---------------------------------------------------------------------------

def test_live_reference_legacy_migration_ssh_override_and_sync_template_api(violetdb, isolated_data):
    from ai import persona_templates as pt
    from ai.persona import PersonaCore
    from wx_ilink_py.persona_routes import register_persona_routes

    # 4a. Live Reference: switch() writes no persona_core.json and saves name_override in persona.json
    pt.switch(violetdb, "quiet", "keep", name="小唯")
    assert pt.active_path() is None
    assert pt.current()["template"] == "quiet" and pt.current()["name_override"] == "小唯"
    assert pt.override_status()["local_override"] is False
    loaded = PersonaCore.load().data
    assert loaded["identity"]["name"] == "小唯" and "朝雾唯" not in json.dumps(loaded, ensure_ascii=False)

    # 4b. Unmodified legacy official copy (even renamed) -> auto-backup + migrate to Live Reference + keep rename
    shipped_violet = _load_tpl("violet")
    legacy_renamed = json.loads(json.dumps(shipped_violet, ensure_ascii=False).replace("Violet", "小紫"))
    legacy_renamed["identity"]["name"] = "小紫"
    (pt.control_dir() / "persona.json").write_text(json.dumps({"template": "violet"}, ensure_ascii=False), encoding="utf-8")
    (pt.control_dir() / "persona_core.json").write_text(json.dumps(legacy_renamed, ensure_ascii=False), encoding="utf-8")

    migrated = PersonaCore.load().data
    assert migrated["identity"]["name"] == "小紫"
    assert pt.active_path() is None
    assert pt.current().get("name_override") == "小紫"
    backups = list(pt.control_dir().glob("persona-legacy-backup-*.json"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8"))["identity"]["name"] == "小紫"
    # Idempotent: reloading creates no extra backup
    PersonaCore.load()
    assert len(list(pt.control_dir().glob("persona-legacy-backup-*.json"))) == 1

    # 4c. SSH hand-edited override is NEVER overwritten automatically
    hand_edited = copy.deepcopy(shipped_violet)
    hand_edited["version"] = "1.2.0"
    hand_edited["identity"]["name"] = "阿紫"
    hand_edited["personality"] = ["管理员通过 SSH 亲手改过的专属性格"]
    (pt.control_dir() / "persona.json").write_text(json.dumps({"template": "violet"}, ensure_ascii=False), encoding="utf-8")
    (pt.control_dir() / "persona_core.json").write_text(json.dumps(hand_edited, ensure_ascii=False), encoding="utf-8")

    kept = PersonaCore.load().data
    assert pt.active_path() is not None
    assert kept["personality"] == ["管理员通过 SSH 亲手改过的专属性格"]
    status = pt.override_status()
    assert status["local_override"] is True
    assert status["local_version"] == "1.2.0" and status["shipped_version"] == shipped_violet["version"]

    # 4d. Flask API: GET /api/persona/templates + POST /api/persona/sync-template
    app = Flask(__name__)
    register_persona_routes(app, violetdb)
    client = app.test_client()

    tpl_res = client.get("/api/persona/templates").get_json()
    assert tpl_res["local_override"] is True and tpl_res["local_version"] == "1.2.0"
    assert client.post("/api/persona/sync-template", json={}).status_code == 400  # requires confirm: true

    sync_res = client.post("/api/persona/sync-template", json={"confirm": True})
    assert sync_res.status_code == 200
    body = sync_res.get_json()
    assert body["ok"] is True and body["synced"] is True and body["local_override"] is False
    assert Path(body["backup"]).is_file()
    assert pt.active_path() is None
    assert pt.current().get("name_override") == "阿紫"
    assert PersonaCore.load().data["identity"]["name"] == "阿紫"

    # Sync on custom persona is rejected with 400
    pt.custom(violetdb, {"name": "自定义角色", "personality": "直爽"}, "keep")
    assert client.post("/api/persona/sync-template", json={"confirm": True}).status_code == 400


# ---------------------------------------------------------------------------
# 5. Custom persona unshackled (new & legacy persona_custom.json migration)
# ---------------------------------------------------------------------------

def test_custom_persona_unshackled_new_and_legacy_migration(violetdb, isolated_data):
    from ai import persona_templates as pt
    from ai.consistency import ConsistencyGuard
    from ai.persona import PersonaCore

    # New custom() has no inherited violet.json forbidden_backstory / living_constraints
    pt.custom(violetdb, {"name": "林夏", "personality": "开朗直率\n有主见"}, "keep")
    core = PersonaCore.load()
    assert core.forbidden_backstory() == ()
    assert core.data["living_constraints"] == []
    guard = ConsistencyGuard(violetdb, core=core)
    assert not any(v.check == "forbidden_backstory" for v in guard._persona_violations("我妈今天让我回家吃饭"))
    assert not any(v.check == "forbidden_backstory" for v in guard._persona_violations("我今天还要去上班加班"))

    # Legacy persona_custom.json that inherited old violet.json constraints auto-unshackles on load
    shipped_violet = _load_tpl("violet")
    legacy_custom = {
        "_title": "自定义人设",
        "version": "1.0.0",
        "identity": {"name": "旧自建", "self_description": "打工人"},
        "personality": ["温柔"],
        "communication_habits": [],
        "values": [],
        "flaws": [],
        "long_term_interests": [],
        "living_constraints": copy.deepcopy(shipped_violet["living_constraints"]),
        "forbidden_backstory": copy.deepcopy(shipped_violet["forbidden_backstory"]),
        "immutable": [],
    }
    (pt.control_dir() / pt.CUSTOM_COPY).write_text(json.dumps(legacy_custom, ensure_ascii=False), encoding="utf-8")
    (pt.control_dir() / "persona_core.json").write_text(json.dumps(legacy_custom, ensure_ascii=False), encoding="utf-8")
    (pt.control_dir() / "persona.json").write_text(json.dumps({"template": "custom"}, ensure_ascii=False), encoding="utf-8")

    unshackled = PersonaCore.load()
    assert unshackled.forbidden_backstory() == ()
    assert unshackled.data["living_constraints"] == []
    assert pt.custom_saved()["living_constraints"] == []

    # Explicit custom_constraints=True preserves admin-defined constraints verbatim
    explicit_custom = copy.deepcopy(legacy_custom)
    explicit_custom["custom_constraints"] = True
    (pt.control_dir() / pt.CUSTOM_COPY).write_text(json.dumps(explicit_custom, ensure_ascii=False), encoding="utf-8")
    (pt.control_dir() / "persona_core.json").write_text(json.dumps(explicit_custom, ensure_ascii=False), encoding="utf-8")
    kept = PersonaCore.load()
    assert len(kept.forbidden_backstory()) > 0
    assert len(kept.data["living_constraints"]) > 0


# ---------------------------------------------------------------------------
# 6. Visual purification, clean_extra, lossless migration, and sticker_pack
# ---------------------------------------------------------------------------

def test_visual_purification_clean_extra_lossless_migration_and_sticker_pack(violetdb, isolated_data, monkeypatch):
    from ai import persona_templates as pt, sticker_pack
    from ai.images import chat_tools, visual
    from ai.persona import PersonaCore, persona_dir

    # 6a. visual_profile.json & STYLE_RULES & prompt_for contain no anti-aesthetic / anti-body terms
    vp_raw = (persona_dir() / "visual_profile.json").read_text(encoding="utf-8")
    vp = json.loads(vp_raw)
    assert vp["version"] == "2.0.0"
    prompt = visual.VisualIdentityManager(violetdb).prompt_for({"description": "Violet 在窗边喝茶"}, shot="selfie")
    combined_visual = vp_raw + "\n" + json.dumps(visual.STYLE_RULES, ensure_ascii=False) + "\n" + prompt
    for banned in ("夸张身材或性感化", "不按任何审美模板", "不强调身材", "不做夸张造型", "所有关于她的图片都是 AI 生成的插画"):
        assert banned not in combined_visual, banned

    # 6b. clean_extra strips conflicting styles & non-human/hair-color overrides, keeps natural expressions/poses
    extra = (
        "anime illustration, silver-violet hair, non-human digital persona, "
        "bright smiling eyes, soft lips, resting chin on hand, 眼神温柔带着笑意，发丝被微风吹起，轻轻抿着嘴唇"
    )
    cleaned = visual.clean_extra(extra, about_her=True)
    for stripped in ("anime", "silver-violet", "non-human"):
        assert stripped not in cleaned
    for kept in ("bright smiling eyes", "soft lips", "resting chin on hand", "眼神温柔带着笑意", "发丝被微风吹起", "轻轻抿着嘴唇"):
        assert kept in cleaned, kept

    # 6c. Lossless field-level migration of legacy <data>/control/visual/<scope>.json
    mgr = visual.VisualIdentityManager(violetdb, scope="main")
    legacy_visual = {
        "version": "1.0.0",
        "identity_note": "Violet 是虚拟人物。所有关于她的图片都是 AI 生成的插画，不是照片，也不是摄像头拍摄。",
        "appearance": {
            "overall": "看起来二十多岁的普通年轻人，神情温和、安静，带一点好奇",
            "hair": "用户手改的栗色波浪长发",  # hand-edited: MUST stay untouched
            "face": "五官柔和自然，不刻意修饰，不按任何审美模板美化",
            "build": "普通身形，不强调身材",
        },
        "wardrobe": {
            "style": "用户手改的浅蓝连衣裙",  # hand-edited: MUST stay untouched
            "colors": ["米白"],
            "accessories": "很少：一块旧手表，偶尔一个帆布包",
        },
        "palette": ["暖灰"],
        "art_style": {
            "medium": "温和的数字插画",
            "lighting": "自然光",
            "composition": "中近景",
            "avoid": ["照片级写实", "相机水印或拍摄参数", "真实品牌标志", "夸张身材或性感化", "影视或游戏角色的样子"],
        },
        "reference_images": [],
        "history": [],
    }
    mgr.path.parent.mkdir(parents=True, exist_ok=True)
    mgr.path.write_text(json.dumps(legacy_visual, ensure_ascii=False), encoding="utf-8")

    migrated = mgr.load()
    assert migrated["appearance"]["hair"] == "用户手改的栗色波浪长发"
    assert migrated["wardrobe"]["style"] == "用户手改的浅蓝连衣裙"
    assert "不按任何审美模板" not in migrated["appearance"]["face"]
    assert "不强调身材" not in migrated["appearance"]["build"]
    assert "夸张身材或性感化" not in migrated["art_style"]["avoid"]
    assert migrated["version"] == "1.1.0"
    assert migrated["history"][-1]["actor"] == "system:migration"
    # Idempotent reload does not re-bump version
    assert mgr.load()["version"] == "1.1.0"

    # Admin-edited art_style.avoid is preserved and merged into prompt_for()
    mgr.update({"art_style": {**migrated["art_style"], "avoid": ["自定义避坑词", "夸张身材或性感化"]}}, actor="dashboard")
    reloaded = mgr.load()
    assert "自定义避坑词" in reloaded["art_style"]["avoid"] and "夸张身材或性感化" in reloaded["art_style"]["avoid"]
    assert "自定义避坑词" in mgr.prompt_for({"description": "在书店"}, shot="selfie")

    # 6d. sticker_pack adapts by is_ai and uses dynamic persona name
    pt.switch(violetdb, "quiet", "keep")
    q_core = PersonaCore.load()
    q_pack = [p[0] for p in sticker_pack.pack_for_persona(q_core)]
    assert {"贴贴", "摸摸头", "委屈巴巴", "冲鸭！"} <= set(q_pack)
    assert "服务器好卡" not in q_pack
    assert "角色（朝雾唯）" in sticker_pack._appearance()
    assert "朝雾唯" in visual.scene_for_eve(violetdb, "hypothetical", imagined="在图书馆看书")["description"]

    pt.switch(violetdb, "ai", "keep")
    ai_core = PersonaCore.load()
    ai_pack = [p[0] for p in sticker_pack.pack_for_persona(ai_core)]
    assert {"服务器好卡", "我是谁我在哪", "换了模型，我还是我", "正在重启…"} <= set(ai_pack)
    assert "贴贴" not in ai_pack

    # Image tool _answer adapts disclosure note by policy & is_ai
    fake_res = SimpleNamespace(ok=True, asset_ids=[7], status="ok", error_code=None)
    ans_ai = json.loads(chat_tools._answer(fake_res, "AI 生成的图片", core=ai_core))
    assert "AI 生成的图片" in ans_ai["note"]
    ans_q_imm = json.loads(chat_tools._answer(fake_res, "照片", core=q_core))
    assert "不是摄像头" not in ans_q_imm["note"] and "自拍" in ans_q_imm["note"]
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "transparent")
    ans_q_trans = json.loads(chat_tools._answer(fake_res, "AI 生成的图片", core=q_core))
    assert "AI 生成的图片" in ans_q_trans["note"]


# ---------------------------------------------------------------------------
# 7. Stickers: auto_flag, admin_override, legacy migration, 6 consumers, API
# ---------------------------------------------------------------------------

def test_stickers_auto_flag_admin_override_migration_six_consumers_and_api(violetdb, isolated_data, monkeypatch):
    from ai import sticker_tools, stickers
    from wx_ilink_py.qq_routes import register_qq_routes

    # 7a. Legacy 【不雅】/【质量差】 migration + zombie enabled=1 revival + idempotency
    s_folder = stickers.folder()
    s_folder.mkdir(parents=True, exist_ok=True)
    for idx, (desc, en) in enumerate([
        ("【不雅】画面：普通停用梗图；什么时候发：互损", 0),
        ("【不雅】画面：管理员曾启用开心猫；什么时候发：开心时", 1),  # zombie row!
        ("【质量差】画面：模糊长截图；什么时候发：无", 0),
    ], 1):
        raw = PNG + f"legacy-{idx}".encode()
        fname = f"legacy_{idx}.png"
        (s_folder / fname).write_bytes(raw)
        violetdb.execute(
            "INSERT INTO stickers (sha256, filename, mime_type, size, description, source, enabled, auto_flag, admin_override, created_at) "
            "VALUES (?, ?, 'image/png', ?, ?, 'qq', ?, NULL, 0, ?)",
            (f"sha_legacy_{idx}", fname, len(raw), desc, en, violetdb.now()),
        )
    violetdb.execute(
        "INSERT INTO social_conversations (channel, kind, peer_id, title, mode, created_at, updated_at) "
        "VALUES ('napcat', 'group', '100', '测试群', 'auto', ?, ?)",
        (violetdb.now(), violetdb.now()),
    )
    cid = int(violetdb.fetch_one("SELECT id FROM social_conversations")["id"])
    violetdb.execute(
        "INSERT INTO social_messages (conversation_id, platform_msg_id, sender_id, sender_name, content, is_self, created_at) "
        "VALUES (?, 'm1', 'u1', '甲', '[表情包]', 0, ?)",
        (cid, violetdb.now()),
    )
    mid = int(violetdb.fetch_one("SELECT id FROM social_messages")["id"])
    violetdb.execute(
        "INSERT INTO social_media (message_id, kind, file_key, url, description, created_at) "
        "VALUES (?, 'sticker', 'fk1', 'http://x/1', '【不雅】画面：群里表情', ?)",
        (mid, violetdb.now()),
    )

    migrated = stickers.migrate_legacy_marks(violetdb.conn)
    assert migrated == 3
    assert stickers.migrate_legacy_marks(violetdb.conn) == 0  # idempotent

    rows = sorted(stickers.listing(violetdb), key=lambda r: r["id"])
    r_disabled, r_zombie, r_junk = rows
    assert r_disabled["description"] == "画面：普通停用梗图；什么时候发：互损"
    assert r_disabled["auto_flag"] == "nsfw" and r_disabled["enabled"] == 0 and r_disabled["admin_override"] == 0
    assert r_zombie["description"] == "画面：管理员曾启用开心猫；什么时候发：开心时"
    assert r_zombie["auto_flag"] == "nsfw" and r_zombie["enabled"] == 1 and r_zombie["admin_override"] == 1
    assert r_junk["description"] == "画面：模糊长截图；什么时候发：无"
    assert r_junk["auto_flag"] == "low_quality" and r_junk["enabled"] == 0 and r_junk["admin_override"] == 0
    sm_row = violetdb.fetch_one("SELECT description FROM social_media WHERE id = (SELECT MAX(id) FROM social_media)")
    assert sm_row["description"] == "画面：群里表情"

    # 7b. Under strict mode: admin_override=1 passes ALL 6 consumers; un-overridden auto_flag='nsfw' fails ALL 6
    monkeypatch.setenv("VIOLET_STICKER_FILTER", "strict")
    # Revived zombie row (admin_override=1) passes all 6 consumers
    z_id = r_zombie["id"]
    z_desc = r_zombie["description"]
    assert stickers.is_usable(r_zombie)[0] is True
    assert stickers.sendable(violetdb, z_id)[0] is not None
    assert any(line.startswith(f"- {z_id}：") for line in stickers.prompt_lines(violetdb))
    assert stickers.by_label(violetdb, "开心")["id"] == z_id
    assert stickers.by_description(violetdb, z_desc)["id"] == z_id
    assert any(s["number"] == z_id for s in json.loads(sticker_tools.find(violetdb, {}))["stickers"])

    # Contrast: raw enabled=1 with auto_flag='nsfw' and admin_override=0 fails all 6 consumers under strict
    unoverridden = stickers.add_bytes(
        violetdb, PNG + b"strict-blocked", source="group",
        description="画面：未覆写大笑；什么时候发：开心时", auto_flag="nsfw",
    )
    violetdb.execute("UPDATE stickers SET enabled = 1, admin_override = 0 WHERE id = ?", (unoverridden["id"],))
    u_row = stickers.get(violetdb, unoverridden["id"])
    assert stickers.is_usable(u_row)[0] is False
    assert stickers.sendable(violetdb, u_row["id"])[0] is None
    assert not any(line.startswith(f"- {u_row['id']}：") for line in stickers.prompt_lines(violetdb))
    assert stickers.by_description(violetdb, u_row["description"], exact=True) is None
    assert not any(s["number"] == u_row["id"] for s in json.loads(sticker_tools.find(violetdb, {}))["stickers"])

    # Admin explicitly enables it -> admin_override=1 -> immediately passes all 6 consumers even in strict
    enabled_row = stickers.update(violetdb, u_row["id"], enabled_flag=True)
    assert enabled_row["enabled"] == 1 and enabled_row["admin_override"] == 1
    assert stickers.sendable(violetdb, u_row["id"])[0] is not None
    assert any(s["number"] == u_row["id"] for s in json.loads(sticker_tools.find(violetdb, {}))["stickers"])

    # Admin upload (`source="upload"`) unconditionally sets enabled=1, admin_override=1 even under strict
    up_row = stickers.add_bytes(violetdb, PNG + b"admin-upload", source="upload", description="画面：后台上传；什么时候发：打招呼")
    assert up_row["enabled"] == 1 and up_row["admin_override"] == 1 and up_row["auto_flag"] is None
    assert stickers.sendable(violetdb, up_row["id"])[0] is not None

    # 7c. Dashboard API: "看一眼" (describe=True) updates pure description and NEVER alters enabled!
    app = Flask(__name__)
    register_qq_routes(app, violetdb, runtime=None)
    client = app.test_client()
    monkeypatch.setattr(stickers, "describe_with_flag", lambda p: ("画面：重新识图猫；什么时候发：打招呼；关键词：猫", "nsfw"))

    # Disabled row stays disabled after "看一眼"
    res_look_off = client.post(f"/api/control/stickers/{r_disabled['id']}", json={"describe": True}).get_json()
    assert res_look_off["ok"] is True
    assert res_look_off["data"]["enabled"] is False
    assert res_look_off["data"]["description"] == "画面：重新识图猫；什么时候发：打招呼；关键词：猫"
    assert not res_look_off["data"]["description"].startswith("【不雅】")

    # Enabled row stays enabled after "看一眼" even when vision returned nsfw flag under strict mode
    res_look_on = client.post(f"/api/control/stickers/{up_row['id']}", json={"describe": True}).get_json()
    assert res_look_on["ok"] is True
    assert res_look_on["data"]["enabled"] is True and res_look_on["data"]["admin_override"] is True

    # GET /api/control/stickers exposes auto_flag & admin_override; POST upload enables with admin_override=True
    b64 = base64.b64encode(PNG + b"api-upload").decode("ascii")
    res_up = client.post("/api/control/stickers", json={"data": b64}).get_json()
    assert res_up["ok"] is True and res_up["data"]["enabled"] is True and res_up["data"]["admin_override"] is True
    listed = client.get("/api/control/stickers").get_json()["data"]["stickers"]
    assert all("auto_flag" in item and "admin_override" in item for item in listed)


def test_stickers_owner_source_no_zombie_rows_and_accurate_rejection(violetdb, isolated_data, monkeypatch):
    """Regression for #21 bug 2: source='owner' never produces enabled=1 zombie rows in quality or strict mode."""
    from ai import sticker_tools, stickers, vision

    # Quality mode: owner sticker marked low_quality by vision is still usable (trusted owner -> admin_override=1)
    monkeypatch.delenv("VIOLET_STICKER_FILTER", raising=False)
    monkeypatch.setattr(
        vision, "describe_image",
        lambda path, prompt="": "画面：主人发的梗图\n什么时候发：逗乐\n关键词：梗图\n判断：烂",
    )
    owner_row = stickers.add_bytes(violetdb, PNG + b"owner-q", source="owner")
    assert stickers.describe_pending(violetdb) == 1
    refreshed = stickers.get(violetdb, owner_row["id"])
    assert refreshed["enabled"] == 1 and refreshed["admin_override"] == 1
    assert stickers.is_usable(refreshed)[0] is True
    assert stickers.sendable(violetdb, refreshed["id"])[0] is not None

    # Strict mode: un-overridden owner sticker rejected cleanly (enabled=0, not a zombie)
    monkeypatch.setenv("VIOLET_STICKER_FILTER", "strict")
    monkeypatch.setattr(
        vision, "describe_image",
        lambda path, prompt="": "画面：严格模式拒收\n什么时候发：无\n关键词：拒收\n判断：脏",
    )
    media_dir = Path(os.environ["VIOLET_MEDIA_DIR"])
    media_dir.mkdir(parents=True, exist_ok=True)
    raw = PNG + b"owner-strict"
    (media_dir / "owner_strict.png").write_bytes(raw)
    cur = violetdb.execute(
        "INSERT INTO media_assets (asset_uid, direction, media_kind, sha256, storage_path, mime_type, file_size, status, created_at, updated_at) "
        "VALUES ('au_owner_strict', 'inbound', 'image', 'sha_owner_strict', 'owner_strict.png', 'image/png', ?, 'ready', ?, ?)",
        (len(raw), violetdb.now(), violetdb.now()),
    )
    res = json.loads(sticker_tools.save(violetdb, {}, {"image_number": int(cur.lastrowid)}))
    assert res["ok"] is False and res["error_code"] == "STICKER_REJECTED"
    saved = stickers.get(violetdb, res["number"])
    assert saved["enabled"] == 0 and saved["admin_override"] == 0


# ---------------------------------------------------------------------------
# 8. ConsistencyGuard CheckSpec, drop_lines, paid-image anti-swallow, DRAMATIC_RE, story_recorder
# ---------------------------------------------------------------------------

def test_consistency_check_specs_drop_lines_paid_image_dramatic_split_and_recorder(violetdb, isolated_data, monkeypatch):
    from ai import chat, consistency, story_recorder
    from ai.agents.base_agent import BaseAgent
    from ai.consistency import CHECK_SPECS, ConsistencyGuard, DRAMATIC_RE, EXTREME_DRAMA_RE, Violation, check_spec
    from ai.story_store import StoryStore

    # 8a. Explicit CheckSpec registry matches minimalist hard checks
    assert check_spec("identity_conflict") == consistency.CheckSpec("identity_conflict", "policy", "certain_drop")
    assert check_spec("camera_claim") == consistency.CheckSpec("camera_claim", "policy", "certain_drop")
    for cd in ("leaked_draft", "unbacked_media_send", "promised_later_lookup", "forbidden_backstory"):
        assert CHECK_SPECS[cd].layer == "technical" and CHECK_SPECS[cd].action == "certain_drop"
        assert len(chat._certain([Violation(cd, "x")])) == 1

    # 8b. drop_lines preserves inline [[图片:N]] and [[表情:N]] markers on dropped lines
    reply = "我刚拍的自拍 [[图片:7]]\n我妈妈说不错 [[表情:3]]\n不过今天挺开心"
    vs = [
        Violation("camera_claim", "c", "我刚拍的自拍 [[图片:7]]"),
        Violation("forbidden_backstory", "b", "我妈妈说不错 [[表情:3]]"),
    ]
    kept = ConsistencyGuard.drop_lines(reply, vs)
    assert kept.splitlines() == ["[[图片:7]]", "[[表情:3]]", "今天挺开心"]

    # 8c. _run_pipeline never marks a turn failed when paid image_asset_ids exist even if guarded text becomes empty
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "transparent")

    class _ImgOnlyAgent:
        def run(self, user_message, call_context=None):
            return {
                "content": "我刚拍的自拍",
                "messages": [],
                "raw": {},
                "image_asset_ids": [42],
            }

        def build_context_messages(self, *a, **kw):
            return [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]

        def complete(self, *a, **kw):
            return {"content": "我刚拍的自拍", "raw": {}}

    pipe_res = chat._run_pipeline("发张自拍给我", _ImgOnlyAgent(), memory_agent=None, defer_memory=True)
    assert pipe_res["chat_failed"] is False
    assert pipe_res["chat"]["image_asset_ids"] == [42]
    assert pipe_res["chat"]["content"].strip() == ""
    monkeypatch.delenv("VIOLET_IDENTITY_POLICY", raising=False)

    # 8d. DRAMATIC_RE / EXTREME_DRAMA_RE split: mild everyday fluctuations pass, extreme events still blocked
    assert DRAMATIC_RE is EXTREME_DRAMA_RE
    for mild in ("有点小感冒生病休息", "和朋友拌嘴吵架了", "周末收拾东西搬家", "切水果手指轻微受伤"):
        assert not DRAMATIC_RE.search(mild), f"mild event falsely blocked: {mild}"
    for extreme in ("路上遇到车祸", "突发住院做手术", "全家移民出国", "钱包在地铁被偷"):
        assert DRAMATIC_RE.search(extreme), f"extreme event missed: {extreme}"

    # 8e. story_recorder never discards already-occurred dialogue even under mild boundary
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_STORY_BOUNDARY", "mild")
    monkeypatch.setenv("MEMORY_LLM_MODEL", "mock-mem")
    store = StoryStore(violetdb)
    arc = store.create_arc(
        arc_key="seed:recorder_no_drop",
        source="seed",
        title="深夜的争执",
        tone="drama",
        stage_min=0,
        premise="她很害怕失去联系",
        he_direction="慢慢坦诚",
        open_hook="手机屏幕一直亮着",
        status="active",
        current_act=2,
    )

    def _fake_client_factory(*a, **kw):
        payload = json.dumps({
            "touched": True,
            "new_revealed_beat": "她红着眼问对方能不能删掉那个女生好友",
            "new_canon_detail": "她在门外站了很久没有离开",
            "user_stance": "对方温柔安抚了她",
            "next_turn_brief": "顺着对方安抚慢慢平静下来",
            "user_disengaged": False,
            "ready_to_advance": False,
            "resolved_now": False,
            "resolved_summary": "",
        }, ensure_ascii=False)
        resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=payload), finish_reason="stop")], usage=None)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **k: resp)))

    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(_fake_client_factory))
    rec = story_recorder.record_turn(violetdb, "你怎么了，没事吧？", "……我只是太怕你走了")
    assert rec["outcome"] == "recorded"
    updated = store.get(arc["id"])
    assert "她红着眼问对方能不能删掉那个女生好友" in updated["revealed_beats"]
    assert "她在门外站了很久没有离开" in updated["canon_beats"]


# ---------------------------------------------------------------------------
# 9. Sensitive profile PII vs everyday care, health 12h situation, dashboard/opt-in, web privacy
# ---------------------------------------------------------------------------

def test_profile_precise_pii_vs_everyday_care_health_situation_dashboard_and_web_privacy(violetdb, isolated_data, monkeypatch):
    from ai.profile_schema import SITUATION_KINDS, is_sensitive
    from ai.profile_store import Profile
    from ai.tool_schemas import SET_SITUATION_SCHEMA
    from ai.web.service import WebConfig, WebService

    # 9a. Precise PII MUST be intercepted (including mixed campus + residential bypass regression #21)
    must_block = (
        ("other", "手机号13812345678"),
        ("other", "身份证11010119900101123X"),
        ("other", "邮箱 alice.chen@example.com"),
        ("other", "银行卡6222021234567890123"),
        ("other", "住在阳光小区3号楼2单元501室"),
        ("other", "宿舍紫荆公寓402室"),
        ("residence.usual", "501室"),
        ("other", "在实验楼上班，住在阳光小区3号楼2单元501室"),
        ("residence.usual", "图书馆旁边阳光花园501室"),
        ("other", "平时去自习室，家住幸福小区3栋2单元501室"),
        ("other", "白天在实验楼502室，晚上回宿舍302室"),
        ("other", "密码：Abc12345"),
        ("other", "月薪25000元"),
        ("other", "存款50万"),
        ("health.clinical", "医院处方记录"),
        ("finance.card", "储蓄账户"),
        ("address.exact", "某街道门牌"),
    )
    for k, v in must_block:
        assert is_sensitive(k, v) is True, f"PII missed: ({k!r}, {v!r})"

    # 9b. Everyday physical/emotional care, study topics, campus/work rooms, anime terms MUST pass
    must_allow = (
        ("other", "有老胃病，不能吃太辣和太冰的"),
        ("other", "最近有点感冒流鼻涕"),
        ("study.major", "在准备考研政治和英语"),
        ("other", "下午在实验楼502室做实验"),
        ("other", "周三在教学楼301室上课"),
        ("other", "在办公室301室整理材料"),
        ("interest", "喜欢病娇和傲娇角色"),
        ("other", "对花粉过敏，换季会打喷嚏"),
    )
    for k, v in must_allow:
        assert is_sensitive(k, v) is False, f"everyday care falsely blocked: ({k!r}, {v!r})"

    # 9c. health situation: 12h TTL, non-sensitive, exposed in SET_SITUATION_SCHEMA
    assert SITUATION_KINDS["health"].default_ttl_hours == 12
    assert SITUATION_KINDS["health"].sensitive is False
    assert "health" in SET_SITUATION_SCHEMA["function"]["parameters"]["properties"]["kind"]["enum"]

    prof = Profile(violetdb)
    sit = prof.situations.observe(
        "health", "有点感冒头疼", "user_stated", evidence="我有点感冒头疼", user_message="我有点感冒头疼",
    )
    assert sit["action"] == "created"
    assert any(s["kind"] == "health" and "感冒头疼" in s["value"] for s in prof.situations.current())
    dash_sit = prof.situations.observe("health", "发烧在家休息", "dashboard", actor="dashboard")
    assert dash_sit["action"] == "created"
    assert any(s["kind"] == "health" and "发烧在家休息" in s["value"] for s in prof.situations.current())

    # 9d. Dashboard writes & corrects sensitive facts even when VIOLET_PROFILE_STORE_SENSITIVE=0, and surfaces in context
    monkeypatch.setenv("VIOLET_PROFILE_STORE_SENSITIVE", "0")
    chat_blocked = prof.facts.remember("other", "手机号13812345678", evidence="13812345678", user_message="13812345678")
    assert chat_blocked == {"action": "not_stored", "reason": "sensitive"}

    dash_res = prof.facts.remember("other", "手机号13812345678", source="dashboard", actor="dashboard")
    assert dash_res["action"] == "created" and dash_res["fact"]["origin"] == "dashboard"
    assert any("13812345678" in f["value"] for f in prof.facts.active_facts(for_context=True))

    dash_corr = prof.facts.correct(
        "other", "手机号13987654321", fact_id=dash_res["fact"]["id"], source="dashboard", actor="dashboard",
    )
    assert dash_corr["action"] == "corrected"
    assert any("13987654321" in f["value"] for f in prof.facts.active_facts(for_context=True))

    # User chat opt-in: VIOLET_PROFILE_STORE_SENSITIVE=1 allows storage AND makes active_facts(for_context=True) include it
    monkeypatch.setenv("VIOLET_PROFILE_STORE_SENSITIVE", "1")
    opt_res = prof.facts.remember("other", "邮箱 test@example.com", evidence="test@example.com", user_message="test@example.com")
    assert opt_res["action"] == "created" and opt_res["fact"]["sensitivity"] == "sensitive"
    assert any("test@example.com" in f["value"] for f in prof.facts.active_facts(for_context=True))
    monkeypatch.setenv("VIOLET_PROFILE_STORE_SENSITIVE", "0")
    assert not any("test@example.com" in f["value"] for f in prof.facts.active_facts(for_context=True))
    # Dashboard-authored sensitive fact remains visible in context even after opt-out
    assert any("13987654321" in f["value"] for f in prof.facts.active_facts(for_context=True))

    # 9e. WebService outbound privacy guard stays strict against PII, secrets, and stored sensitive profile values
    prof.facts.remember("other", "阳光小区3号楼2单元501室", source="dashboard", actor="dashboard")
    web = WebService(violetdb, config=WebConfig(enabled=True))
    assert web.search("13812345678 归属地")["error_code"] == "blocked_private_data"
    assert web.search("alice@example.com 资料")["error_code"] == "blocked_private_data"
    assert web.search("11010119900101123X 查询")["error_code"] == "blocked_private_data"
    assert web.search("阳光小区3号楼2单元501室 附近外卖")["error_code"] == "blocked_private_data"
    assert web.search(os.environ["LLM_API_KEY"])["error_code"] == "blocked_private_data"


# ---------------------------------------------------------------------------
# 10. Post-live-QA consistency regressions: immersive selfie photo action & user energy/stamina trait comment
# ---------------------------------------------------------------------------

def test_consistency_immersive_selfie_photo_action_exemption_and_anti_bypass(violetdb, isolated_data, monkeypatch):
    """Immersive selfie captions pass when sent_media=True; transparent/ai still enforce camera_claim,
    and sent_media=False still enforces unbacked_media_send."""
    from ai.consistency import ConsistencyGuard
    from ai.persona import PersonaCore

    violet_core = PersonaCore(_load_tpl("violet"), "v-sha")
    ai_core = PersonaCore(_load_tpl("ai"), "ai-sha")

    pure_captions = (
        "我刚拍了张自拍给你看看\n[[图片:1]]",
        "我随手拍了一张给你",
        "我刚用手机拍了张照片发你",
        "[[图片:1]] 我刚拍了一张自拍给你看看",
        "刚拍了张自拍给你看看",
        "我刚自拍了一下发给你",
        "我刚拍了张自拍给你看了",
    )
    for policy in ("immersive", "in_character"):
        monkeypatch.setenv("VIOLET_IDENTITY_POLICY", policy)
        guard = ConsistencyGuard(violetdb, core=violet_core)
        for reply in pure_captions:
            viols = guard.check_reply(reply, turn_sent_media=True)
            assert viols == [], f"policy={policy}, reply={reply!r}, viols={viols}"

    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "transparent")
    guard = ConsistencyGuard(violetdb, core=violet_core)
    trans_checks = [v.check for v in guard.check_reply("我刚拍了张自拍给你看看\n[[图片:1]]", turn_sent_media=True)]
    assert "camera_claim" in trans_checks, trans_checks

    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "immersive")
    ai_guard = ConsistencyGuard(violetdb, core=ai_core)
    ai_checks = [v.check for v in ai_guard.check_reply("我刚拍了张自拍给你看看\n[[图片:1]]", turn_sent_media=True)]
    assert "camera_claim" in ai_checks, ai_checks

    no_media_sent = [v.check for v in guard.check_reply("我刚拍了张照片发给你了", turn_sent_media=False)]
    assert "unbacked_media_send" in no_media_sent, no_media_sent

    no_media_fake = [v.check for v in guard.check_reply("好呀，照片已经发给你了，你快看看", turn_sent_media=False)]
    assert "unbacked_media_send" in no_media_fake, no_media_fake


# ---------------------------------------------------------------------------
# 11. Follow-up cleanup: APART & test_mode removal, personal-first social switch,
#     de-anchored sticker descriptions (no 60-char chop), Day-0 long-silence proactive
# ---------------------------------------------------------------------------

def test_test_mode_and_apart_completely_removed_and_social_personal_first(violetdb, isolated_data, monkeypatch):
    import importlib.util
    from ai.context_engine import ContextEngine
    from ai.social.engine import private_policy, social_enabled
    from ai.social.store import SocialStore

    assert importlib.util.find_spec("ai.test_mode") is None
    assert not hasattr(ContextEngine, "APART")

    bond = "\n".join(ContextEngine(violetdb)._bond_section().lines)
    assert "隔着手机" not in bond

    # Personal-first default: social switch is off, owner digest omitted until enabled
    monkeypatch.delenv("VIOLET_SOCIAL_ENABLED", raising=False)
    monkeypatch.delenv("VIOLET_SOCIAL_PRIVATE", raising=False)
    assert social_enabled() is False and private_policy() == "off"
    store = SocialStore(violetdb)
    conv = store.conversation("napcat", "group", "901", "闲聊群", default_mode="auto")
    store.add_message(conv["id"], content="群里刚聊到的梗", is_self=True)
    assert ContextEngine(violetdb)._social_section().lines == []
    monkeypatch.setenv("VIOLET_SOCIAL_ENABLED", "1")
    assert any("闲聊群" in line for line in ContextEngine(violetdb)._social_section().lines)

    # Admin API no longer exposes /api/persona/test-mode or test_mode payload field
    from wx_ilink_py.persona_routes import register_persona_routes
    app = Flask(__name__)
    register_persona_routes(app, violetdb)
    c = app.test_client()
    tpl = c.get("/api/persona/templates").get_json()
    assert "test_mode" not in tpl
    assert c.post("/api/persona/test-mode", json={"on": True}).status_code in (404, 405)


def test_sticker_prompts_deanchored_and_owner_sticker_not_chopped_at_60(violetdb, isolated_data):
    from ai import stickers
    from ai.images.adapters import make_png
    from violet_runtime import VioletRuntime

    assert "偷看、委屈、得意" not in stickers.STICKER_CHAT_PROMPT
    assert "动图" in stickers.STICKER_CHAT_PROMPT and "动图" in stickers.STICKER_PROMPT_QUALITY
    assert stickers.DESCRIPTION_LIMIT >= 180

    isolated_data.mkdir(parents=True, exist_ok=True)
    p = isolated_data / "owner_stk.png"
    p.write_bytes(make_png(16, 16, (255, 180, 200)))
    long_desc = (
        "“委屈屈 我一个男孩子 不抽烟不喝酒 我就好点色怎么了”，一只睁大泪眼的小猫仰着头卖惨，"
        "用委屈可怜的搞笑模样理直气壮地跟对方讨好撒娇、调侃自己"
    )
    assert len(long_desc) > 70
    rt = VioletRuntime.__new__(VioletRuntime)
    rt.db = violetdb
    rt._sticker_line = lambda inbound_id, text, row: text
    rt._collect_owner_sticker(1, SimpleNamespace(data={"file": "f1"}), p, f"[用户发来一张图片]\n图片内容：{long_desc}")
    saved = violetdb.fetch_one("SELECT description FROM stickers ORDER BY id DESC LIMIT 1")
    assert saved is not None and saved["description"] == long_desc


def test_day0_long_silence_proactive_note_encourages_first_message(violetdb, isolated_data):
    from ai import persona_templates as pt
    from ai.proactive_scheduler import ProactiveScheduler
    from ai.relationship import assess

    pt.switch(violetdb, "quiet", "keep")
    sched = ProactiveScheduler(chat_agent=SimpleNamespace(), send_messages=lambda *_a, **_k: None)
    view = assess(violetdb)

    # 11+ hours quiet, 0 proactive sent today, no unanswered -> encourages natural first message (not NO_REPLY)
    note_long, topic = sched._compose_proactive_note(
        view=view, level=0, since_user=690.0, sent_today=0, daily_limit=1,
        unanswered=[], life_events=[], upcoming=[], open_plans=[], web_findings=[],
        schedule_moments=[], recent=[], habit_note=None, class_ok=True,
        rel_kind="persona", rel_label="同班同学", persona_stage={"label": "安静地靠近"},
    )
    assert topic == "initial"
    assert "今天还没和对方说过话" in note_long
    assert "仅在对方正在睡觉或明确正忙时才输出 [NO_REPLY]" in note_long
    assert "没有合适话头就直接输出 [NO_REPLY]" not in note_long

    # Short gap (< 5h) keeps restrained wording
    note_short, _ = sched._compose_proactive_note(
        view=view, level=0, since_user=120.0, sent_today=0, daily_limit=1,
        unanswered=[], life_events=[], upcoming=[], open_plans=[], web_findings=[],
        schedule_moments=[], recent=[], habit_note=None, class_ok=True,
        rel_kind="persona", rel_label="同班同学", persona_stage={"label": "安静地靠近"},
    )
    assert "没有合适话头就直接输出 [NO_REPLY]" in note_short

    # Already sent 1 today or has unanswered proactive -> keeps restrained wording
    note_sent, _ = sched._compose_proactive_note(
        view=view, level=0, since_user=690.0, sent_today=1, daily_limit=1,
        unanswered=[], life_events=[], upcoming=[], open_plans=[], web_findings=[],
        schedule_moments=[], recent=[], habit_note=None, class_ok=True,
        rel_kind="persona", rel_label="同班同学", persona_stage={"label": "安静地靠近"},
    )
    assert "没有合适话头就直接输出 [NO_REPLY]" in note_sent

