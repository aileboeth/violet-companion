"""Regression tests for Violet v0.7.89 performance, caching, memory skip, QQ social/face & vision routing fixes.

Covers:
1. Latency & AuxLLM / TurnDecision / MemoryAgent / note_feeling:
   - TurnDecision smart fast-path skipping of short casual greetings/acks/stickers and unrelated mundane turns
     even during active/climax arcs while preserving story_signal, story_climax, story_continuation & probes.
   - AuxLLM default low reasoning_effort + cache_key propagation, MemoryAgent default low reasoning_effort,
     ChatAgent preserving default creative reasoning, and model_params strict-endpoint downgrade/drop fallback
     (minimal -> low -> omit, multi-field drop, and never misblaming reasoning_effort on stream_options 400).
   - MemoryWorker phatic / zero-fact-increment skip with history-aware question protection and hard signal guards
     (facts, preferences, boundaries, plans, states/emotions, open events, media) plus story_recorder preservation.
   - Tempered note_feeling schema on ChatAgent + turn_decision prompt guard.
2. Prompt cache stability & PROACTIVE_REQUEST:
   - ChatAgent._filter_tools_for_run stays byte-stable across has_recent_inbound / has_memories transitions.
   - ChatAgent._cache_key isolates non-WeChat channels while preserving default WeChat key.
   - PROACTIVE_REQUEST forbids mechanical clock-reporting openings and encourages natural sticker use.
3. VIOLET_SOCIAL_ENABLED=false completely gates qq_life (tick + SocialEngine background loop).
4. OneBot v11 / SnowLuma QQ native face mapping (classic + modern yellow faces + raw.faceText + unknown fallback).
5. Inbound image / sticker & look_at_image vision routing: direct legacy/vision without junk rejected image_tasks,
   preserving budget refusal, plus ChatCompletionsAdapter vision low reasoning_effort with HTTP 400 fallback.

All offline: fake LLM / fake adapters / temp SQLite database, zero network calls.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from openai import BadRequestError

from tests.fakes import FakeLLM, completion, default_responders, install_fake_llm
from tests.image_fixtures import PNG, config as image_config, model as image_model, only as only_models, write as write_providers


def _fake_aux_factory(responses: list[str] | None = None, handler=None):
    queue = list(responses or [])
    calls: list[dict] = []

    class _Completions:
        def create(self, **kwargs):
            calls.append(dict(kwargs))
            if handler is not None:
                res = handler(kwargs)
                if not isinstance(res, str):
                    return res
                text = res
            else:
                text = queue.pop(0) if queue else '{"ok": true}'
            msg = SimpleNamespace(content=text, tool_calls=None)
            choice = SimpleNamespace(message=msg, finish_reason="stop")
            usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120)
            return SimpleNamespace(choices=[choice], usage=usage)

    client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    return (lambda _cfg: client), calls


# ---------------------------------------------------------------------------
# 1. TurnDecision fast-path, low reasoning_effort & model_params strict fallback
# ---------------------------------------------------------------------------

def test_turn_decision_fast_skips_short_casual_and_unrelated_climax_turns(violetdb, tmp_path, monkeypatch):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIOLET_STORY_MODE", "drama")
    monkeypatch.setenv("VIOLET_DECISION_MODE", "smart")
    monkeypatch.setenv("VIOLET_DECISION_MODEL", "grok-4.6")
    from ai import persona_templates as pt, turn_decision
    from ai.story_store import StoryStore

    turn_decision.reset_circuit_breaker()
    pt.switch(violetdb, "quiet", "keep")
    store = StoryStore(violetdb)
    t0 = datetime(2026, 12, 1, 12, 0, 0)
    arc = store.create_arc(
        arc_key="seed:quiet_climax_fastpath",
        source="seed",
        title="老宅打来的陌生号码",
        tone="drama",
        stage_min=1,
        premise="家族施压要她回老宅联姻",
        he_direction="一起拒绝",
        open_hook="手机里多了一条陌生号码短信",
        status="climax",
        now=t0.isoformat(),
    )
    store.append_update(arc["id"], turns_engaged_delta=3, now=(t0 + timedelta(minutes=5)).isoformat())
    # Recent assistant replies are unrelated casual chat
    violetdb.add_assistant_message("text", "今天图书馆人挺少的", created_at=(t0 + timedelta(minutes=10)).isoformat())

    # Short casual greetings / acks / stickers skip even during climax!
    for casual in ("干啥呢", "支持你", "这么早", "好吧", "晚安", "嗯", "哈哈", "[表情包：猫猫]", "在干嘛呀"):
        assert turn_decision.should_decide(violetdb, casual) == (False, "mundane_fast_path"), casual

    # Unrelated mundane sentence when recent assistant replies did not touch story also skips
    assert turn_decision.should_decide(violetdb, "中午食堂的糖醋排骨挺好吃的") == (False, "mundane_fast_path")

    # Direct story signal or high-sensitivity cue STILL triggers story_climax!
    assert turn_decision.should_decide(violetdb, "家里那边怎么回事，你决定好怎么回复了吗") == (True, "story_climax")
    assert turn_decision.should_decide(violetdb, "别问了，你这样让我有点不舒服") == (True, "story_climax")

    # Once assistant just talked about the story, substantive follow-up triggers story_climax,
    # while pure ack/greeting STILL fast-skips!
    violetdb.add_assistant_message("text", "刚才又接到老宅助理的电话了", created_at=(t0 + timedelta(minutes=12)).isoformat())
    assert turn_decision.should_decide(violetdb, "没事儿我待会儿陪你一起处理") == (True, "story_climax")
    assert turn_decision.should_decide(violetdb, "嗯") == (False, "mundane_fast_path")
    assert turn_decision.should_decide(violetdb, "好吧") == (False, "mundane_fast_path")

    # Active arc story_continuation also fast-skips trivial acks/greetings while keeping substantive turns
    store.append_update(arc["id"], status="active", now=(t0 + timedelta(minutes=15)).isoformat())
    assert turn_decision.should_decide(violetdb, "干啥呢") == (False, "mundane_fast_path")
    assert turn_decision.should_decide(violetdb, "晚安") == (False, "mundane_fast_path")
    assert turn_decision.should_decide(violetdb, "没事儿我待会儿就过去") == (True, "story_continuation")

    # Mode 'always' still runs on substantive chat, but skips pure sticker/filler acks
    monkeypatch.setenv("VIOLET_DECISION_MODE", "always")
    assert turn_decision.should_decide(violetdb, "哈哈") == (False, "mundane_fast_path")
    assert turn_decision.should_decide(violetdb, "今晚和朋友去吃饭") == (True, "mode_always")


def test_aux_llm_memory_agent_reasoning_effort_and_model_params_strict_fallback(violetdb, monkeypatch):
    from ai import model_params as mp
    from ai.agents import ChatAgent, MemoryAgent
    from ai.agents.base_agent import BaseAgent
    from ai.aux_llm import AuxLLM, AuxLLMConfig

    # 1. AuxLLMConfig defaults reasoning_effort='low' and attaches grok cache headers + cache_key
    cfg = AuxLLMConfig(purpose="story_recorder", model="grok-4.6")
    assert cfg.reasoning_effort == "low"
    factory, aux_calls = _fake_aux_factory(['{"touched": false}'])
    monkeypatch.setattr(BaseAgent, "client_factory", staticmethod(factory))
    out = AuxLLM(violetdb, cfg).complete_json([
        {"role": "system", "content": "你是场记"},
        {"role": "user", "content": "你好"},
    ])
    assert out == {"touched": False}
    assert aux_calls[0]["reasoning_effort"] == "low"
    assert "x-grok-conv-id" in aux_calls[0]["extra_headers"]
    assert "prompt_cache_key" in aux_calls[0]["extra_body"]

    # 2. MemoryAgent sends reasoning_effort='low'; ChatAgent does NOT force low reasoning on dialogue
    fake = install_fake_llm(monkeypatch, FakeLLM(default_responders("嗯嗯")))
    MemoryAgent().run("用户说：我喜欢喝拿铁", call_context={"background_job": True, "user_message": "我喜欢喝拿铁"})
    ChatAgent().run("你好呀")
    assert fake.calls_for("fake-memory")[0].get("reasoning_effort") == "low"
    assert "reasoning_effort" not in fake.calls_for("fake-chat")[0]

    # 3. model_params.create() downgrades minimal -> low -> omitted AND handles multi-field refusal cleanly
    model_name = "grok-strict-multi-refuse"
    for key in ("reasoning_effort:minimal", "reasoning_effort", "prompt_cache_key"):
        mp._REFUSED.discard((model_name, key))

    seen_reqs: list[dict] = []

    class StrictClient:
        class chat:
            class completions:
                @staticmethod
                def create(**kw):
                    seen_reqs.append(dict(kw))
                    resp = httpx.Response(400, request=httpx.Request("POST", "https://relay.example/v1"))
                    if kw.get("reasoning_effort") == "minimal":
                        raise BadRequestError("Invalid value 'minimal' for reasoning_effort", response=resp, body=None)
                    if "prompt_cache_key" in (kw.get("extra_body") or {}):
                        raise BadRequestError("Extra inputs are not permitted: prompt_cache_key", response=resp, body=None)
                    if "reasoning_effort" in kw:
                        raise BadRequestError("Unsupported parameter: reasoning_effort", response=resp, body=None)
                    return completion("ok")

    res = mp.create(StrictClient, {
        "model": model_name,
        "messages": [{"role": "user", "content": "hi"}],
        "reasoning_effort": "minimal",
        "cache_key": "violet-aux-test",
    })
    assert res.choices[0].message.content == "ok"
    assert [r.get("reasoning_effort") for r in seen_reqs] == ["minimal", "low", "low", None]
    assert "prompt_cache_key" in (seen_reqs[1].get("extra_body") or {})
    assert "extra_body" not in seen_reqs[2]
    assert "x-grok-conv-id" in seen_reqs[-1]["extra_headers"]

    # 4. stream_options 400 error MUST NOT misblame reasoning_effort
    resp_400 = httpx.Response(400, request=httpx.Request("POST", "https://relay.example/v1"))
    err_stream = BadRequestError("unknown field: stream_options", response=resp_400, body=None)
    assert mp._refused_field(err_stream, {"model": "m1", "reasoning_effort": "low", "stream_options": {"include_usage": True}}) is None


def test_memory_worker_skips_phatic_turns_and_preserves_real_facts_and_story_hook(violetdb, monkeypatch):
    from ai import story_recorder
    from ai.memory_jobs import MemoryWorker, should_skip_memory_turn

    # 1. Pure greetings / ultra-short zero-fact turns skip
    for phatic in ("干啥呢", "支持你", "这么早", "好吧", "在干嘛呀", "晚安", "笑死", "辛苦了", "拍拍你", "谢谢你", "行吧"):
        skip, reason = should_skip_memory_turn(violetdb, phatic)
        assert skip is True, (phatic, reason)

    # 2. Real facts, preferences, boundaries, plans, states/emotions, and media NEVER skip
    must_keep = (
        "我喜欢喝冰美式咖啡",
        "以后别问我工作上的事",
        "明天下午三点有个面试",
        "今天好累",
        "我有点发烧难受",
        "我不去了",
        "叫我阿明就好",
        "我养了一只橘猫",
        "其实不是周三，改到周四了",
        "[用户发来一张图片]（图片编号 3）\n图片内容（识别结果，仅供参考）：一碗牛肉面",
        "[语音，转成文字是：明天八点叫我]",
    )
    for text in must_keep:
        skip, reason = should_skip_memory_turn(violetdb, text)
        assert skip is False, (text, reason)

    # 3. History-aware protection: reactive acks answering Violet's prior question MUST NOT skip!
    violetdb.add_assistant_message("text", "你明天还去参加面试吗？")
    uid = violetdb.add_user_message("text", "好吧")
    skip_ans, reason_ans = should_skip_memory_turn(violetdb, "好吧", user_message_id=uid)
    assert skip_ans is False and reason_ans == "answers_question"
    # Whereas a pure Violet-directed greeting ("干啥呢") still skips even if an older message was a question
    uid2 = violetdb.add_user_message("text", "干啥呢")
    skip_greet, reason_greet = should_skip_memory_turn(violetdb, "干啥呢", user_message_id=uid2)
    assert skip_greet is True and reason_greet == "pure_greeting"

    # 4. End-to-end MemoryWorker._process skips MemoryAgent LLM call AND still invokes story_recorder.after_turn!
    violetdb.execute("DELETE FROM messages")
    violetdb.execute("DELETE FROM memory_jobs")
    agent_calls: list[str] = []
    story_calls: list[tuple[str, str]] = []

    class SpyMemoryAgent:
        def run(self, text, call_context=None):
            agent_calls.append(text)
            return {"content": "ok", "messages": [], "failed": False}

    monkeypatch.setattr(story_recorder, "after_turn", lambda db, u, a: story_calls.append((u, a)))
    worker = MemoryWorker(violetdb, SpyMemoryAgent())
    jid1 = worker.enqueue("t-phatic", "支持你", None)
    worker.mark_ready("t-phatic", "嗯，谢谢")
    assert worker._run_once() is True
    assert agent_calls == []
    assert story_calls == [("支持你", "嗯，谢谢")]
    job1 = violetdb.get_memory_job(jid1)
    assert job1["status"] == "done"

    # Substantive turn still invokes MemoryAgent normally
    jid2 = worker.enqueue("t-fact", "我喜欢喝杨枝甘露", None)
    worker.mark_ready("t-fact", "记住了")
    assert worker._run_once() is True
    assert len(agent_calls) == 1 and "杨枝甘露" in agent_calls[0]
    assert violetdb.get_memory_job(jid2)["status"] == "done"


def test_note_feeling_chat_schema_tempered_without_breaking_owner_tools():
    from ai import owner_tools
    from ai.agents.chat_agent import ChatAgent

    # owner_tools.NOTE_FEELING_SCHEMA keeps original contract
    orig_desc = owner_tools.NOTE_FEELING_SCHEMA["function"]["description"]
    assert "举手之劳" in orig_desc and "必须" in orig_desc

    # ChatAgent registers tempered description discouraging flat-courtesy / same-direction calls
    agent = ChatAgent()
    chat_nf = next(t for t in agent._tools if t["function"]["name"] == "note_feeling")
    desc = chat_nf["function"]["description"]
    assert "日常礼貌客套" in desc and "同向状态" in desc and "绝不调用" in desc


# ---------------------------------------------------------------------------
# 2. Prompt cache stability & PROACTIVE_REQUEST alignment
# ---------------------------------------------------------------------------

def test_chat_agent_tool_list_stays_cache_stable_across_inbound_images_and_memories(violetdb, monkeypatch):
    from ai import stickers
    from ai.agents.base_agent import _CALL_CONTEXT
    from ai.agents.chat_agent import ChatAgent, PROACTIVE_REQUEST
    from ai.channels.context import ChannelContext, channel_scope
    from ai.images.media import MediaAssetStore

    monkeypatch.setenv("VIOLET_IMAGE_ENABLED", "1")
    monkeypatch.setenv("VIOLET_IMAGE_SELF_DECIDE", "1")
    monkeypatch.setenv("VIOLET_STICKERS", "1")
    violetdb.execute("DELETE FROM media_assets")
    violetdb.execute("DELETE FROM event_memories")
    violetdb.execute("DELETE FROM stickers")
    stickers.add_bytes(violetdb, PNG + b"cache-stable-sticker", source="upload", description="开心小猫")

    agent = ChatAgent()

    def offered_names() -> list[str]:
        tok = _CALL_CONTEXT.set({"_user_message": "你好"})
        try:
            return [t["function"]["name"] for t in agent._filter_tools_for_run(list(agent._tools))]
        finally:
            _CALL_CONTEXT.reset(tok)

    # Snapshot 1: zero inbound images, zero event memories
    before = offered_names()
    assert {"create_image", "edit_image", "look_at_image", "find_stickers", "save_sticker", "query_memory"} <= set(before)

    # Snapshot 2: after receiving an inbound photo/sticker AND saving first memory
    MediaAssetStore(violetdb).store_bytes(PNG + b"inbound-1", direction="inbound", media_kind="user_photo", ai_generated=False)
    violetdb.add_event_memory("用户下周三有考试", kind="event", progress="planned")
    after = offered_names()
    assert before == after

    # _cache_key keeps default WeChat unchanged while isolating QQ/Telegram channels
    assert agent._cache_key() == "violet-ChatAgent"
    with channel_scope(ChannelContext(channel="napcat", channel_type="napcat", label="QQ")):
        assert agent._cache_key() == "violet-ChatAgent-napcat"

    # PROACTIVE_REQUEST bans mechanical clock openings and encourages natural sticker use
    assert "早上了" in PROACTIVE_REQUEST and "晚上了" in PROACTIVE_REQUEST and "几点了" in PROACTIVE_REQUEST
    assert "[[表情:编号]]" in PROACTIVE_REQUEST


# ---------------------------------------------------------------------------
# 3. VIOLET_SOCIAL_ENABLED=false completely blocks qq_life
# ---------------------------------------------------------------------------

def test_violet_social_disabled_blocks_qq_life_tick_and_background_loop(violetdb, tmp_path, monkeypatch):
    from ai import permissions
    from ai.social import qq_life
    from ai.social.engine import SocialEngine

    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    violetdb.execute("DELETE FROM social_done")
    permissions.set_level("qq_touches", "self")
    permissions.set_level("qq_signature", "self")

    actions: list[str] = []

    class SpyAdapter:
        channel_id = "napcat"

        def is_running(self):
            return True

        def owner_ids(self):
            return {"9"}

        def like(self, uin, times=1):
            actions.append(f"like:{uin}")

        def qzone_feeds(self, count=10):
            actions.append("feeds")
            return [{"uin": 9, "tid": "t1", "appid": 311, "time": 9999999999, "content": "hi"}]

        def set_signature(self, text):
            actions.append(f"sig:{text}")

    adapter = SpyAdapter()
    from ai.social import qzone
    monkeypatch.setattr(qzone, "_qq", lambda runtime: adapter)
    monkeypatch.setattr(qq_life, "_now", lambda db: datetime(2026, 12, 1, 14, 0))
    from ai.social import llm as social_llm
    llm_calls: list[str] = []
    monkeypatch.setattr(
        social_llm, "call_decide",
        lambda sys, usr, **kw: (llm_calls.append("called") or ({"change": True, "text": "晴天"}, "m", 1)),
    )

    # VIOLET_SOCIAL_ENABLED=false -> qq_life.tick does NOTHING
    monkeypatch.setenv("VIOLET_SOCIAL_ENABLED", "0")
    runtime = SimpleNamespace(db=violetdb)
    assert qq_life.enabled() is False
    assert qq_life.tick(runtime) is None
    assert actions == [] and llm_calls == []
    assert violetdb.fetch_all("SELECT * FROM social_done") == []

    # SocialEngine.start_posting background callback also skips qq_life & initiative_tick when off
    timers: list = []

    class CaptureTimer:
        def __init__(self, delay, fn, args=()):
            self.fn, self.args, self.daemon = fn, args, True
            timers.append(self)

        def start(self):
            pass

    synced: list[bool] = []
    eng = SocialEngine(runtime, timer_factory=CaptureTimer)
    monkeypatch.setattr(eng, "_sync_stickers", lambda: synced.append(True))
    eng.start_posting(interval=60.0)
    timers[0].fn()
    assert synced == [True]
    assert actions == [] and llm_calls == []
    assert violetdb.fetch_all("SELECT * FROM social_done") == []

    # VIOLET_SOCIAL_ENABLED=true -> qq_life.tick runs normally
    monkeypatch.setenv("VIOLET_SOCIAL_ENABLED", "1")
    assert qq_life.enabled() is True
    out = qq_life.tick(runtime)
    assert out is not None and out["profile_likes"] == 1 and out["signature"] == "晴天"
    assert "like:9" in actions and "feeds" in actions and "sig:晴天" in actions


# ---------------------------------------------------------------------------
# 4. QQ native yellow face emoji mapping (onebot11 + snowluma)
# ---------------------------------------------------------------------------

def test_onebot_qq_face_mapping_preserves_meaning_and_falls_back_cleanly():
    from ai.channels.onebot11 import parse_event, resolve_qq_face_name
    from ai.channels.snowluma import message_text

    # High-frequency classic + modern official QQ face IDs
    expected = {
        6: "害羞",
        14: "微笑",
        35: "折磨",
        89: "西瓜",
        100: "糗大了",
        102: "左哼哼",
        103: "右哼哼",
        109: "亲亲",
        110: "吓",
        112: "菜刀",
        113: "啤酒",
        118: "抱拳",
        119: "勾引",
        120: "拳头",
        178: "斜眼笑",
        179: "狗头",
        182: "笑哭",
        264: "捂脸",
        277: "汪汪",
        285: "摸鱼",
        294: "期待",
        307: "喵喵",
        318: "崇拜",
        319: "比心",
    }
    for fid, label in expected.items():
        assert resolve_qq_face_name(fid) == label, fid

    # CQ string format in parse_event
    ev = {
        "post_type": "message",
        "message_type": "private",
        "user_id": 777,
        "self_id": 10001,
        "message_id": 99,
        "message": "笑死[CQ:face,id=179][CQ:face,id=178][CQ:face,id=264][CQ:face,id=182][CQ:face,id=6][CQ:face,id=99999]",
        "sender": {"nickname": "小满"},
    }
    parsed = parse_event(ev, "qq")
    text = parsed.parts[0].text
    assert text == "笑死[表情：狗头][表情：斜眼笑][表情：捂脸][表情：笑哭][表情：害羞][QQ表情]"

    # Array format with NTQQ raw.faceText fallback for newer IDs + SnowLuma message_text
    segs = [
        {"type": "text", "data": {"text": "好耶"}},
        {"type": "face", "data": {"id": "179"}},
        {"type": "face", "data": {"id": "350", "raw": {"faceText": "/贴贴"}}},
        {"type": "face", "data": {"id": "99999"}},
    ]
    rendered, _, _ = message_text(segs, "10001")
    assert rendered == "好耶[表情：狗头][表情：贴贴][QQ表情]"


# ---------------------------------------------------------------------------
# 5. Vision routing avoids junk rejected image_tasks + low reasoning_effort
# ---------------------------------------------------------------------------

def test_vision_routes_directly_to_legacy_without_junk_rejected_row_and_keeps_budget_guard(
    violetdb, tmp_path, monkeypatch
):
    from ai.images import adapters, router
    from ai.images.adapters import AdapterRequest, ChatCompletionsAdapter, InputImage
    from ai.images.chat_tools import intake_inbound_image, look_at_image
    from ai.images.registry import ModelEntry
    from ai import model_params as mp

    router.reset_runtime_state()
    img_path = tmp_path / "sticker.png"
    img_path.write_bytes(PNG)

    # 1. Production scenario: drawing-only panel model enabled, vision registry entries disabled -> direct legacy/vision
    cfg_draw_only = only_models(image_config(), "openai/gpt-image-x")  # has image_generation/edit, NO vision
    providers_file = write_providers(cfg_draw_only, tmp_path / "ip.json")
    monkeypatch.setenv("VIOLET_IMAGE_PROVIDERS_FILE", str(providers_file))
    monkeypatch.setenv("VIOLET_IMAGE_LEGACY_VISION", "1")
    monkeypatch.setenv("VIOLET_IMAGE_LEGACY_VISION_MAX_PER_DAY", "10")
    monkeypatch.setenv("VISION_LLM_MODEL", "grok-4.6")

    violetdb.execute("DELETE FROM image_tasks")
    violetdb.execute("DELETE FROM image_calls")
    violetdb.execute("DELETE FROM media_assets")

    legacy_seen: list[str] = []
    out = intake_inbound_image(
        violetdb, 501, img_path,
        legacy_vision=lambda p, prompt=None: legacy_seen.append(str(p)) or "一只开心摇尾巴的小狗表情包",
        question="描述这个表情包",
    )
    assert "一只开心摇尾巴的小狗表情包" in out
    assert len(legacy_seen) == 1
    tasks = violetdb.fetch_all("SELECT status, error_code, entry_id FROM image_tasks")
    assert len(tasks) == 1
    assert (tasks[0]["status"], tasks[0]["error_code"], tasks[0]["entry_id"]) == ("succeeded", None, "legacy/vision")

    # 2. look_at_image also routes cleanly via describe_image without writing a junk rejected task,
    #    and repeated calls with the SAME question create distinct succeeded image_tasks (no orphan image_calls).
    asset_id = violetdb.fetch_one("SELECT id FROM media_assets WHERE direction = 'inbound'")["id"]
    from ai import vision as vision_mod
    monkeypatch.setattr(vision_mod, "describe_image", lambda p, prompt=None: "细节：小狗戴着蓝色领结")
    look_res1 = json.loads(look_at_image(violetdb, {}, {"image_number": asset_id, "question": "它戴着什么"}))
    look_res2 = json.loads(look_at_image(violetdb, {}, {"image_number": asset_id, "question": "它戴着什么"}))
    assert look_res1["ok"] is True and "蓝色领结" in look_res1["description"]
    assert look_res2["ok"] is True and "蓝色领结" in look_res2["description"]
    rejected_rows = violetdb.fetch_all("SELECT * FROM image_tasks WHERE status = 'rejected'")
    assert rejected_rows == []
    all_tasks = violetdb.fetch_all("SELECT task_id, status FROM image_tasks")
    all_calls = violetdb.fetch_all("SELECT task_id, status FROM image_calls")
    assert len(all_tasks) == 3 and all(t["status"] == "succeeded" for t in all_tasks)
    assert {c["task_id"] for c in all_calls} <= {t["task_id"] for t in all_tasks}

    # 2b. look_at_image on an inbound asset with source_inbound_id=None NEVER corrupts an unrelated inbound_messages row!
    from ai.images.media import MediaAssetStore
    unrelated_in = violetdb.add_inbound_message("unrelated-msg", "u", 0, 1, "无关消息", channel="wechat")
    no_src_asset = MediaAssetStore(violetdb).store_bytes(
        PNG + b"no-src-id", direction="inbound", media_kind="user_photo", ai_generated=False
    )
    assert no_src_asset["source_inbound_id"] is None
    # Force an error during describe_image AND also test daily limit exhaustion: neither may touch unrelated_in!
    monkeypatch.setattr(vision_mod, "describe_image", lambda p, prompt=None: (_ for _ in ()).throw(RuntimeError("boom")))
    fail_res = json.loads(look_at_image(violetdb, {}, {"image_number": no_src_asset["id"], "question": "看看"}))
    assert fail_res["ok"] is False
    monkeypatch.setenv("VIOLET_IMAGE_LEGACY_VISION_MAX_PER_DAY", "0")
    cap_res = json.loads(look_at_image(violetdb, {}, {"image_number": no_src_asset["id"], "question": "看看"}))
    assert cap_res["ok"] is False
    monkeypatch.setenv("VIOLET_IMAGE_LEGACY_VISION_MAX_PER_DAY", "10")
    unrelated_row = violetdb.fetch_one("SELECT error FROM inbound_messages WHERE id = ?", (unrelated_in,))
    assert unrelated_row["error"] is None

    # 3. Budget exhaustion on a real verified vision model STILL refuses silent legacy fallback
    cfg_budget = only_models(image_config(), "mockA/img-1")
    image_model(cfg_budget, "mockA/img-1")["limits"]["max_calls_per_day"] = 0
    write_providers(cfg_budget, providers_file)
    legacy_budget_calls: list[str] = []
    out_budget = intake_inbound_image(
        violetdb, 502, img_path,
        legacy_vision=lambda p: legacy_budget_calls.append(str(p)) or "should not run",
    )
    assert legacy_budget_calls == [] and "暂时没能看清" in out_budget

    # 4. ChatCompletionsAdapter sends reasoning_effort='low' on vision_analyze and retries once without on HTTP 400;
    #    records _REFUSED ONLY when the retry without reasoning_effort actually succeeds!
    monkeypatch.setenv("TEST_VISION_KEY", "sk-vision-test-123")
    mp._REFUSED.discard(("strict-vision-m", "reasoning_effort"))
    mp._REFUSED.discard(("bad-image-m", "reasoning_effort"))
    seen_bodies: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        seen_bodies.append(body)
        if body.get("model") == "bad-image-m":
            return httpx.Response(400, json={"error": {"message": "invalid image payload"}})
        if "reasoning_effort" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: reasoning_effort"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "一只蓝猫"}}]})

    prev_factory = adapters._TRANSPORT_FACTORY
    adapters.set_transport_factory(lambda entry: httpx.MockTransport(handler))
    try:
        entry = ModelEntry(
            provider_id="relay",
            model_id="strict-vision-m",
            adapter_type="chat_completions",
            base_url="https://relay.example/v1",
            api_key_env="TEST_VISION_KEY",
            enabled=True,
            capabilities={"vision": "verified"},
        )
        res = ChatCompletionsAdapter(entry).run(
            AdapterRequest(kind="vision_analyze", entry=entry, prompt="看图", inputs=[InputImage(PNG, "image/png")])
        )
        assert res.text == "一只蓝猫"
        assert len(seen_bodies) == 2
        assert seen_bodies[0].get("reasoning_effort") == "low"
        assert "reasoning_effort" not in seen_bodies[1]
        assert ("strict-vision-m", "reasoning_effort") in mp._REFUSED

        # Unrelated HTTP 400 (retry also fails) MUST NOT pollute model_params._REFUSED
        bad_entry = ModelEntry(
            provider_id="relay",
            model_id="bad-image-m",
            adapter_type="chat_completions",
            base_url="https://relay.example/v1",
            api_key_env="TEST_VISION_KEY",
            enabled=True,
            capabilities={"vision": "verified"},
        )
        from ai.images.adapters import AdapterError
        with pytest.raises(AdapterError) as err_info:
            ChatCompletionsAdapter(bad_entry).run(
                AdapterRequest(kind="vision_analyze", entry=bad_entry, prompt="看图", inputs=[InputImage(PNG, "image/png")])
            )
        assert err_info.value.code == "http_400"
        assert ("bad-image-m", "reasoning_effort") not in mp._REFUSED
    finally:
        adapters.set_transport_factory(prev_factory)
