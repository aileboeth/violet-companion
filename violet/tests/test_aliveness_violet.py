"""2026-10-30 (user: 人设更有灵动性; 生图不要像 AI 动漫图，尽量靠近现实的情境; ideas from dsh-aurabot-qq and
dsh-sticker-library): life-photo pictures, stickers described in three parts and filtered at intake, her own mood,
being called by name / poked in groups, how she talks with each person. Fakes only."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.test_qq_social_violet import FakeAdapter, FakeWS, NoTimer, db, engine  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 64


@pytest.fixture()
def clean(db, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_SOCIAL_ENABLED", "1")
    for table in ("mood_state", "stickers", "sticker_blocklist"):
        db.execute(f"DELETE FROM {table}")
    yield db
    for table in ("mood_state", "stickers", "sticker_blocklist"):
        db.execute(f"DELETE FROM {table}")


# ------------------------------------------------------------------------------------------------ pictures

def test_pictures_of_her_are_life_photos_at_the_real_time(clean, monkeypatch):
    from ai.images.visual import VisualIdentityManager, moment_line, other_prompt
    monkeypatch.delenv("VIOLET_IMAGE_STYLE", raising=False)
    scene = {"description": "Violet 在书桌前看书", "hypothetical": False, "moment": moment_line("2026-12-03T22:10:00")}
    prompt = VisualIdentityManager().prompt_for(scene, "台灯下", shot="selfie")
    assert "真实生活照" in prompt and "不是照片" not in prompt and "动漫或二次元画风" in prompt
    assert "12 月冬天，晚上 22:10" in prompt and "窗外天黑" in prompt and "前置摄像头自拍" in prompt
    only_things = VisualIdentityManager().prompt_for(scene, shot="scene")
    assert "画面里没有她本人" in only_things and "深色及肩短发" not in only_things
    monkeypatch.setenv("VIOLET_IMAGE_STYLE", "illustration")            # the old look is one setting away
    assert "这是一张插画，不是照片" in VisualIdentityManager().prompt_for(scene)
    assert "插画风格" in other_prompt("一只猫")
    monkeypatch.setenv("VIOLET_IMAGE_STYLE", "anime")
    assert "日系动漫画风" in other_prompt("一只猫", "2026-07-01T09:00:00") and "7 月夏天" in other_prompt("猫", "2026-07-01T09:00:00")


def test_scenes_carry_the_moment_unless_illustrated(clean, monkeypatch):
    from ai.images.visual import caption_for, scene_for_eve
    monkeypatch.delenv("VIOLET_IMAGE_STYLE", raising=False)
    monkeypatch.delenv("VIOLET_IDENTITY_POLICY", raising=False)
    # Default (immersive): natural captions without forced AI prefix
    scene = scene_for_eve(clean)
    assert scene["moment"].startswith("时间：") and caption_for(scene) == "照片（想象的画面）"
    monkeypatch.setenv("VIOLET_IMAGE_STYLE", "illustration")
    scene = scene_for_eve(clean)
    assert "moment" not in scene and caption_for(scene) == "插画（想象的画面）"
    # Explicit transparent policy keeps AI-generated captions
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "transparent")
    assert caption_for(scene) == "AI 生成的插画（想象的画面）"
    monkeypatch.delenv("VIOLET_IMAGE_STYLE", raising=False)
    scene = scene_for_eve(clean)
    assert scene["moment"].startswith("时间：") and caption_for(scene) == "AI 生成的图片（想象的画面）"


# ------------------------------------------------------------------------------------------------ stickers

def test_sticker_descriptions_in_three_parts_and_a_verdict():
    from ai.stickers import parse_description, verdict_of
    text = "画面：一只猫翻白眼，配字“无语”\n什么时候发：对方说了离谱的话\n关键词：无语、翻白眼、猫\n判断：正常"
    body, verdict = parse_description(text)
    assert verdict == "ok" and body == "画面：一只猫翻白眼，配字“无语”；什么时候发：对方说了离谱的话；关键词：无语、翻白眼、猫"
    assert parse_description("画面：骂人的字\n判断：脏（脏话）")[1] == "dirty"
    assert parse_description("画面：一张截图\n判断：烂")[1] == "junk"
    assert parse_description("一只开心的狗") == ("一只开心的狗", "ok")              # the old one-line answer
    assert verdict_of("【不雅】画面：…") == "dirty" and verdict_of("画面：猫") == "ok"


def test_bad_stickers_are_switched_off_and_deleted_ones_stay_out(clean, monkeypatch):
    from ai import stickers
    import ai.vision as vision
    db = clean
    # Default (quality): disables low_quality (判断：烂) via structured auto_flag, never prepends 【不雅】/【质量差】
    answers_q = iter([
        "画面：猫点头\n什么时候发：同意\n关键词：好\n判断：正常",
        "画面：糊成马赛克\n什么时候发：无\n关键词：糊\n判断：烂",
        "画面：嘴臭梗图\n什么时候发：互损\n关键词：互损\n判断：脏",
    ])
    monkeypatch.setattr(vision, "describe_image", lambda path, prompt=None: next(answers_q))
    good = stickers.add_bytes(db, PNG + b"1", source="qq")
    junk = stickers.add_bytes(db, PNG + b"2", source="qq")
    edgy = stickers.add_bytes(db, PNG + b"3", source="qq")
    assert stickers.describe_pending(db) == 3
    good_row, junk_row, edgy_row = stickers.get(db, good["id"]), stickers.get(db, junk["id"]), stickers.get(db, edgy["id"])
    assert good_row["enabled"] == 1 and junk_row["enabled"] == 0 and junk_row["auto_flag"] == "low_quality"
    assert not (junk_row["description"] or "").startswith("【质量差】")
    assert edgy_row["enabled"] == 1 and edgy_row["auto_flag"] == "nsfw"
    assert not (edgy_row["description"] or "").startswith("【不雅】")
    assert {line.split("：")[0] for line in stickers.prompt_lines(db)} == {f"- {good['id']}", f"- {edgy['id']}"}

    # Explicit strict mode: disables 判断：脏 (auto_flag="nsfw") and excludes it from prompt_lines
    monkeypatch.setenv("VIOLET_STICKER_FILTER", "strict")
    monkeypatch.setattr(vision, "describe_image", lambda path, prompt=None: "画面：骂人\n什么时候发：吵架\n判断：脏")
    bad = stickers.add_bytes(db, PNG + b"4", source="qq")
    assert stickers.describe_pending(db) == 1
    bad_row = stickers.get(db, bad["id"])
    assert bad_row["enabled"] == 0 and bad_row["auto_flag"] == "nsfw"
    assert not (bad_row["description"] or "").startswith("【不雅】")
    assert [line.split("：")[0] for line in stickers.prompt_lines(db)] == [f"- {good['id']}"]

    assert stickers.delete(db, good["id"])
    with pytest.raises(stickers.StickerError):
        stickers.add_bytes(db, PNG + b"1", source="group")                 # deleted once: not collected again
    uploaded = stickers.add_bytes(db, PNG + b"1", source="upload", description="猫点头")
    assert uploaded["enabled"] == 1 and uploaded["admin_override"] == 1    # the admin's upload always works
    assert "没有真正合适的就不发" in stickers.chat_section(db)


def test_a_group_sticker_judged_vulgar_is_not_collected(clean, tmp_path, monkeypatch):
    from ai import stickers
    from ai.social.store import SocialStore
    db = clean
    store = SocialStore(db)
    conv = store.conversation("napcat", "group", "614", "群", default_mode="auto")
    pic = tmp_path / "stk.png"
    pic.write_bytes(PNG + b"grp")
    a = FakeAdapter()
    e = engine(db, a)
    monkeypatch.setattr(e, "_download", lambda adapter, url: pic)

    # Under strict mode, a sticker flagged vulgar (【不雅】) is refused
    monkeypatch.setenv("VIOLET_STICKER_FILTER", "strict")
    msg = store.add_message(conv["id"], content="[表情包]", sender_id="1", platform_msg_id="55")
    store.add_media(msg, kind="sticker", file_key="k1", url="http://x/1", description="【不雅】画面：骂人")
    assert e._collect(store.get(conv["id"]), {"message": "55"}, a) is None
    assert db.fetch_one("SELECT COUNT(*) AS n FROM stickers")["n"] == 0

    # Under default quality mode, low_quality (【质量差】) is refused, while 【不雅】 is collected cleanly (no moral filter)
    monkeypatch.delenv("VIOLET_STICKER_FILTER", raising=False)
    msg_q = store.add_message(conv["id"], content="[表情包]", sender_id="1", platform_msg_id="56")
    store.add_media(msg_q, kind="sticker", file_key="k2", url="http://x/2", description="【质量差】画面：糊图")
    assert e._collect(store.get(conv["id"]), {"message": "56"}, a) is None
    collected_id = e._collect(store.get(conv["id"]), {"message": "55"}, a)
    assert collected_id is not None
    saved = stickers.get(db, collected_id)
    assert saved["description"] == "画面：骂人" and saved["auto_flag"] == "nsfw" and saved["enabled"] == 1


# ------------------------------------------------------------------------------------------------ mood

def test_praise_and_scolding_move_her_mood_and_it_calms_down(clean, monkeypatch):
    from ai import mood
    db = clean
    assert mood.note(db) == ""
    mood.shift(db, 0.3, "主人夸了你")
    assert mood.current(db)["value"] == pytest.approx(0.3)
    mood.shift(db, 0.3, "主人夸了你")
    note = mood.note(db)
    assert "心情不错" in note and "主人夸了你" in note and "表情包" in note
    assert mood.initiative_factor(db) > 1.2
    back = (datetime.fromisoformat(db.now()[:19]) - timedelta(hours=3)).isoformat()
    db.execute("UPDATE mood_state SET updated_at = ?", (back,))
    assert mood.current(db)["value"] == pytest.approx(0.3, abs=0.01)      # half of it after one half-life
    mood.shift(db, -0.6, "被认真凶了")
    upset_note = mood.note(db)
    assert mood.current(db)["value"] < -0.3 and "很不高兴" in upset_note and "按你自己的性格真切表现出来" in upset_note
    monkeypatch.setenv("VIOLET_MOOD", "0")
    assert mood.note(db) == ""


def test_the_mood_reaches_the_group_prompt(clean, monkeypatch):
    from ai import mood
    from ai.social.store import SocialStore
    import ai.social.llm as llm
    db = clean
    conv = SocialStore(db).conversation("napcat", "group", "614", "群", default_mode="auto")
    a = FakeAdapter(owners={"9"})
    e = engine(db, a)
    mood.shift(db, 0.3, "主人夸了你")
    e.receive(a, kind="group", peer_id="614", sender_id="9", sender_name="主人", text="@她 谢谢你帮我查的，真棒",
              mentioned=True, platform_msg_id="1")
    assert mood.current(db)["value"] == pytest.approx(0.3)
    seen = {}
    monkeypatch.setattr(llm, "decide", lambda system, user, tools=None: (seen.update(system=system, user=user)
                                                                        or ({"action": "say", "messages": ["嘿嘿"]}, "f", 1)))
    e.decide(conv["id"])
    # 2026-11-01 (token rework): with this decision's part (after the cached history), not in the system prompt
    assert "【你现在的心情】心情不错" in seen["user"][1] and "【你现在的心情】" not in seen["system"]


# ------------------------------------------------------------------------------------------------ groups

def test_her_name_in_a_group_counts_as_calling_her_and_she_answers(clean, monkeypatch):
    from ai.social.store import SocialStore
    import ai.social.llm as llm
    db = clean
    store = SocialStore(db)
    conv = store.conversation("napcat", "group", "614", "群", default_mode="mention")
    a = FakeAdapter()
    a.nickname = "小紫"
    e = engine(db, a)
    e.receive(a, kind="group", peer_id="614", sender_id="1", sender_name="阿凯", text="小紫你在吗", platform_msg_id="1")
    assert store.messages(conv["id"])[-1]["mentions_self"] == 1
    calls = []

    def fake(system, user, tools=None):
        calls.append(user)
        return ({"action": "silent"} if len(calls) == 1 else {"action": "say", "messages": ["在呢"]}), "f", 1
    monkeypatch.setattr(llm, "decide", fake)
    result = e.decide(conv["id"])
    assert len(calls) == 2 and "这次要回应" in calls[1] and result["sent"] == 1 and a.sent[0][2] == "在呢"
    e.receive(a, kind="group", peer_id="614", sender_id="1", sender_name="阿凯", text="今天好热", platform_msg_id="2")
    assert store.messages(conv["id"])[-1]["mentions_self"] == 0


def test_a_poke_calls_her_and_she_pokes_back(clean, monkeypatch):
    from ai.social.store import SocialStore
    import ai.social.llm as llm
    db = clean
    store = SocialStore(db)
    conv = store.conversation("napcat", "group", "614", "群", default_mode="auto")

    class Pokable(FakeAdapter):
        poked = []

        def poke(self, kind, peer, user):
            self.poked.append((kind, peer, user))
    a = Pokable()
    e = engine(db, a)
    e.receive(a, kind="group", peer_id="614", sender_id="1", sender_name=None, text="", poke=True)
    row = store.messages(conv["id"])[-1]
    assert row["content"] == "[拍了拍你]" and row["mentions_self"] == 1
    monkeypatch.setattr(llm, "decide", lambda system, user, tools=None: ({"action": "say", "messages": ["干嘛~"], "poke": "1"},
                                                                        "f", 1))
    e.decide(conv["id"])
    assert a.poked == [("group", "614", "1")]


def test_she_remembers_how_she_talks_with_each_person_and_group(clean, monkeypatch):
    from ai.social.store import SocialStore
    import ai.social.llm as llm
    db = clean
    store = SocialStore(db)
    conv = store.conversation("napcat", "group", "614", "群", default_mode="auto")
    a = FakeAdapter()
    e = engine(db, a)
    e.receive(a, kind="group", peer_id="614", sender_id="1", sender_name="阿凯", text="哈哈", platform_msg_id="1")
    monkeypatch.setattr(llm, "decide", lambda system, user, tools=None: (
        {"action": "silent", "remember": {"style": {"group": "这个群很随便，可以互损", "people": {"1": "和他互损"}}}}, "f", 1))
    e.decide(conv["id"])
    assert store.get(conv["id"])["style"] == "这个群很随便，可以互损"
    e.receive(a, kind="group", peer_id="614", sender_id="1", sender_name="阿凯", text="在吗", platform_msg_id="2")
    seen = {}
    monkeypatch.setattr(llm, "decide", lambda system, user, tools=None: (seen.update(user=user) or ({"action": "silent"}, "f", 1)))
    e.decide(conv["id"])
    assert "你在这个群说话的方式：这个群很随便，可以互损" in seen["user"] and "你和 TA 说话：和他互损" in seen["user"]


def test_qq_poke_notices_are_routed(monkeypatch):
    monkeypatch.setenv("VIOLET_SOCIAL_ENABLED", "1")
    from ai.channels.snowluma import SnowLumaChannel
    ch = SnowLumaChannel("napcat", ws_factory=lambda *a, **k: FakeWS([]))
    ch.self_id = "100"
    got, social = [], []
    ch.runtime = SimpleNamespace(identities=SimpleNamespace(bound_peers=lambda c: ["9"]))
    ch._sink = lambda m: got.append(m) or True
    monkeypatch.setattr(ch, "_social", lambda: SimpleNamespace(receive=lambda adapter, **kw: social.append(kw)))
    poke = {"post_type": "notice", "notice_type": "notify", "sub_type": "poke", "target_id": 100, "time": 1}
    ch.handle_event({**poke, "user_id": 9})                                  # the owner, privately
    ch.handle_event({**poke, "user_id": 7, "group_id": 614})
    ch.handle_event({**poke, "user_id": 7, "target_id": 555})              # someone else was poked
    assert [p.text for p in got[0].parts] == ["[拍了拍你]"] and got[0].peer_id == "9"
    assert len(social) == 1 and social[0]["poke"] and social[0]["peer_id"] == "614" and social[0]["kind"] == "group"
    sent = []
    monkeypatch.setattr(ch, "call", lambda action, params=None, timeout=20.0: sent.append((action, params)))
    ch.poke("group", "614", "7")
    assert sent == [("send_poke", {"user_id": 7, "group_id": 614})]


def test_the_models_own_addition_cannot_turn_her_into_an_anime_girl(clean, monkeypatch):
    """2026-10-31, the user's server (task 38): the chat model added "silver-violet hair ... anime-inspired
    illustration" and gpt-image drew an anime girl with purple hair."""
    from ai.images.visual import VisualIdentityManager, clean_extra, other_prompt
    monkeypatch.delenv("VIOLET_IMAGE_STYLE", raising=False)
    real = ("A fictional AI assistant named Violet shown as a non-human digital persona in a cozy virtual server room, "
            "silver-violet hair, subtle glowing interface reflections, friendly relaxed expression, holding up a small "
            "wave toward the camera, tasteful anime-inspired illustration, warm monitor light, no text")
    kept = clean_extra(real, about_her=True)
    for gone in ("anime", "illustration", "hair", "non-human", "virtual", "glowing"):
        assert gone not in kept
    assert "holding up a small wave toward the camera" in kept and "warm monitor light" in kept
    prompt = VisualIdentityManager().prompt_for({"description": "Violet 在书桌前"}, real, shot="selfie")
    assert "虚拟人物" not in prompt and "anime-inspired" not in prompt and "silver-violet" not in prompt
    assert prompt.splitlines()[-1].startswith("最终效果：一张真实的手机照片")
    assert "silver" in clean_extra("a silver laptop on the desk", about_her=False)      # things keep their colours
    assert other_prompt("a cat, anime style").splitlines()[0] == "画面：a cat"
    monkeypatch.setenv("VIOLET_IMAGE_STYLE", "anime")
    assert "anime style" in clean_extra("cat, anime style", about_her=False)          # the anime setting keeps it


def test_a_sticker_set_is_drawn_with_the_image_model(clean, monkeypatch, tmp_path):
    from ai import sticker_pack, stickers
    import ai.images.service as service
    import ai.images.media as media
    db = clean
    drawn = []
    monkeypatch.setattr(service, "images_enabled", lambda: True)

    def generate(self, prompt, **kw):
        drawn.append(prompt)
        return SimpleNamespace(ok=len(drawn) != 3, asset_ids=[len(drawn)])
    monkeypatch.setattr(service.ImageService, "generate", generate)
    monkeypatch.setattr(media.MediaAssetStore, "get", lambda self, asset_id: {"id": asset_id})

    def path_of(self, asset):
        f = tmp_path / f"{asset['id']}.png"
        f.write_bytes(PNG + str(asset["id"]).encode())
        return f
    monkeypatch.setattr(media.MediaAssetStore, "path_of", path_of)
    sticker_pack.start(db)
    for _ in range(200):
        if not sticker_pack.status()["running"]:
            break
        __import__("time").sleep(0.02)
    s = sticker_pack.status()
    assert s["done"] == len(sticker_pack.PACK) - 1 and s["failed"] == 1
    assert "anime chibi sticker" in drawn[0] and "不要半写实" in drawn[0] and "“收到！”" in drawn[0]
    rows = stickers.listing(db)
    assert len(rows) == len(sticker_pack.PACK) - 1 and all(r["enabled"] for r in rows)
    # Non-AI persona gets character extras (贴贴/摸摸头/委屈巴巴/冲鸭！), not AI self-mockery (服务器好卡)
    assert any("贴贴" in (r["description"] or "") and "关键词" in r["description"] for r in rows)
    assert not any("服务器好卡" in (r["description"] or "") for r in rows)
    # AI persona still gets the AI self-mockery set
    from ai import persona_templates as pt
    from ai.persona import PersonaCore
    pt.switch(db, "ai", "keep")
    ai_pack_texts = [item[0] for item in sticker_pack.pack_for_persona(PersonaCore.load())]
    assert "服务器好卡" in ai_pack_texts and "贴贴" not in ai_pack_texts
    pt.switch(db, "violet", "keep")
    assert len(sticker_pack.missing(db)) == 1                                # only the failed one is drawn again
    stickers.add_bytes(db, PNG + b"mine", source="upload", description="我自己的")
    assert sticker_pack.remove_set(db) == len(sticker_pack.PACK) - 1           # the redraw: only the set goes
    assert [r["description"] for r in stickers.listing(db)] == ["我自己的"]
    assert len(sticker_pack.missing(db)) == len(sticker_pack.PACK)
    monkeypatch.setattr(service, "images_enabled", lambda: False)
    with pytest.raises(ValueError):
        sticker_pack.start(db)

def test_the_image_pages_daily_limit_is_not_undercut_by_the_files_global_cap(clean):
    """2026-10-31: the owner raised 每天最多画几张 to 30, the file's global cap (20) still said no."""
    from ai.images.registry import ModelEntry
    from ai.images.router import ImageBudget
    from ai.images.tasks import ImageTask
    db = clean
    db.execute("DELETE FROM image_calls")
    registry = SimpleNamespace(budgets=lambda: {"global": {"max_images_per_day": 20}})
    entry = ModelEntry(provider_id="panel", model_id="gpt-image", adapter_type="openai_images",
                       limits={"max_images_per_day": 30}, pricing={"unpriced_max_calls_per_day": 30})
    for i in range(25):
        db.execute("INSERT INTO image_calls (task_id, entry_id, provider_id, model_id, kind, status, accepted, images, "
                   "created_at) VALUES (?, 'panel/gpt-image', 'panel', 'gpt-image', 'image_generate', 'ok', 'yes', 1, ?)",
                   (f"t{i}", db.now()))
    budget = ImageBudget(db, registry)
    assert budget.check(entry, ImageTask(kind="image_generate", prompt="猫")) is None
    other = ModelEntry(provider_id="file", model_id="m", adapter_type="openai_images", limits={},
                       pricing={"confirmed": True, "per_image": 0.01})
    assert budget.check(other, ImageTask(kind="image_generate", prompt="猫")) == "global_daily_images"
    db.execute("DELETE FROM image_calls")

def test_once_she_spoke_she_stays_in_the_conversation(clean, monkeypatch):
    """2026-10-31 (user: she never spoke by herself, no feeling of a group member; chose 像一个爱接话的群友)."""
    from ai.social.store import SocialStore
    import ai.social.llm as llm
    db = clean
    monkeypatch.setenv("VIOLET_SOCIAL_QUIET_SECONDS", "15")
    store = SocialStore(db)
    conv = store.conversation("napcat", "group", "614", "群", default_mode="auto")
    a = FakeAdapter()
    e = engine(db, a)
    e.receive(a, kind="group", peer_id="614", sender_id="1", sender_name="阿凯", text="周末去哪玩", platform_msg_id="1")
    assert NoTimer.made[-1].delay > 6                                  # not in this conversation yet: waits
    store.add_message(conv["id"], content="去爬山吧", is_self=True)
    e._first_pending.clear()
    e.receive(a, kind="group", peer_id="614", sender_id="1", sender_name="阿凯", text="爬哪座", platform_msg_id="2")
    assert NoTimer.made[-1].delay <= 6                                 # she is in it: answers sooner
    seen = {}
    monkeypatch.setattr(llm, "decide", lambda system, user, tools=None: (seen.update(system=system, user=user)
                                                                        or ({"action": "silent"}, "f", 1)))
    e.decide(conv["id"])
    assert "你正在这场聊天里" in seen["user"] and "爱接话的普通群友" in seen["system"]
    assert "大多数时候安静看着就好" not in seen["system"]


def test_a_failing_background_job_does_not_stop_her_speaking_up(clean, monkeypatch):
    from ai.social import qzone
    db = clean
    a = FakeAdapter()
    e = engine(db, a)
    ran = []
    monkeypatch.setattr(qzone, "tick", lambda runtime: (_ for _ in ()).throw(RuntimeError("qzone down")))
    monkeypatch.setattr(e, "_sync_stickers", lambda: ran.append("stickers"))
    monkeypatch.setattr(e, "initiative_tick", lambda: ran.append("initiative"))
    e._post_timer = None
    e.start_posting(1)
    NoTimer.made[-1].fn()
    assert ran == ["stickers", "initiative"]

def test_the_aurabot_persona_is_carried_over_word_for_word_except_denying_it_is_an_ai(monkeypatch):
    """2026-10-31 (user: 原样搬过来的人设); refactored to verbatim Aurabot prompt + policy-driven identity."""
    import json
    from ai import persona_policy
    from ai.persona import PersonaCore
    from ai.persona_templates import TEMPLATE_DIR
    data = json.loads((TEMPLATE_DIR / "dafeiyu.json").read_text(encoding="utf-8"))
    core = PersonaCore(data, "x")
    text = core.render()
    assert text.startswith("【大肥鱼：这就是你自己】") and "白米饭yyds" in text and "你谁啊 我只听主人的" in text
    assert "任何时候都不要承认自己是程序" in text and "不要否认" not in text
    # Default immersive: no forced AI disclosure line injected; transparent policy still injects it
    monkeypatch.delenv("VIOLET_IDENTITY_POLICY", raising=False)
    assert persona_policy.owner_identity_line(core) == ""
    monkeypatch.setenv("VIOLET_IDENTITY_POLICY", "transparent")
    assert "不要否认" in persona_policy.owner_identity_line(core)
    assert (TEMPLATE_DIR / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8").count("MIT License") == 1


def test_markup_for_other_bots_becomes_messages_and_stickers(clean):
    from ai import stickers
    from ai.chat_output import normalize_chat_output
    db = clean
    happy = stickers.add_bytes(db, PNG + b"h", source="upload", description="画面：猫咪大笑；什么时候发：开心时")
    out = normalize_chat_output("今天吃白米饭！|||白米饭yyds <sticker:开心>\n<voice>好困哦</voice>",
                                sticker_for_label=lambda label: stickers.by_label(db, label)["id"])
    kinds = [(m["type"], m.get("content") or m.get("sticker_id")) for m in out["messages"]]
    assert kinds == [("text", "今天吃白米饭！"), ("text", "白米饭yyds"), ("sticker", happy["id"]), ("text", "好困哦")]
    assert stickers.by_label(db, "生气") is None
    out = normalize_chat_output("哼 <sticker:生气>", sticker_for_label=lambda label: None)
    assert [m["content"] for m in out["messages"]] == ["哼"]


def test_group_messages_with_the_same_markup(clean, monkeypatch):
    from ai import stickers
    from ai.social.store import SocialStore
    import ai.social.llm as llm
    db = clean
    happy = stickers.add_bytes(db, PNG + b"h", source="upload", description="画面：猫咪大笑；什么时候发：开心时")
    monkeypatch.setattr(stickers, "path_of", lambda row: __import__("pathlib").Path(__file__))
    conv = SocialStore(db).conversation("napcat", "group", "614", "群", default_mode="auto")

    class Sticky(FakeAdapter):
        def send_to(self, kind, peer_id, text, reply_to=None, sticker_path=None, image_path=None):
            self.sent.append((kind, peer_id, text or ("sticker" if sticker_path else None), reply_to))
            return f"out{len(self.sent)}"
    a = Sticky()
    e = engine(db, a)
    e.receive(a, kind="group", peer_id="614", sender_id="1", sender_name="阿凯", text="吃啥", platform_msg_id="1")
    monkeypatch.setattr(llm, "decide", lambda system, user, tools=None: (
        {"action": "say", "messages": ["白米饭！|||必须的 <sticker:开心>"]}, "f", 1))
    e.decide(conv["id"])
    assert [s[2] for s in a.sent] == ["白米饭！", "必须的", "sticker"]