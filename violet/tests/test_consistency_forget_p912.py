"""Phase 9.1.2: cross-store consistency of a correction (D-P911-R1) and forgetting before the reply (D-P911-R2).

Offline: isolated DB, the real stores, agents' tool handlers and pipeline with the fake SDK. Samples are the (fictional)
sentences of the real session p911-real-1: the cat 年糕 → 汤圆, the ex, the 15:00 interview."""

from __future__ import annotations

import hashlib
import json

import pytest

from tests.fakes import completion, intent_json
from tests.test_memory_fixes_p911 import turn

CAT_OLD = "养了一只猫，名叫年糕，两岁，特别黏人"
CAT_NEW = "养了一只猫，名叫汤圆，两岁，特别黏人"
CAT_MEMORY = "用户家养了一只猫，名字叫年糕，两岁，特别黏人。"
SAY = "跟你说几件事：我家的猫叫年糕，两岁了，特别黏人；还有我上个月刚和前男友分手了，不过现在已经走出来了；另外下周三下午三点（15:00）我有个实习面试，好紧张"
CORRECT = "对了更正一下，我家猫其实叫汤圆，不叫年糕，之前是我打错字了"
FORGET = "前男友那件事你就忘掉吧，别记着了"
EX = "用户在上个月（2026年10月）刚和前男友分手，用户说自己现在已经走出来了。"
INTERVIEW = "用户下周三（2026-11-11）下午15:00有一场实习面试，用户表示很紧张。"


@pytest.fixture()
def facts(violetdb):
    from ai.profile_store import Profile
    return Profile(violetdb).facts


def correct_cat(facts, fact_id):
    return facts.correct("other", CAT_NEW, fact_id=fact_id, evidence=CORRECT, user_message=CORRECT)


# ----------------------------------------------------------------------------------------------- D-P911-R2

@pytest.mark.parametrize("text,asked", [
    (FORGET, True), ("当我没说", True), ("把那条记录删了吧", True), ("这件事别记着了", True),
    ("别忘了我们的约定", False), ("我忘了带伞", False), ("那张照片删掉吧", False), ("你可不要忘掉哦", False),
])
def test_what_counts_as_a_request_to_forget(text, asked):
    from ai.memory_forget import is_forget_request
    assert is_forget_request(text) is asked


@pytest.fixture()
def first_turn(violetdb):
    """Round 1 of p911-real-1 as stored, plus the failed task the Performer wrote in round 4."""
    user = violetdb.add_message("user", "incoming", "text", SAY)
    violetdb.add_message("assistant", "outgoing", "text", "年糕这个名字好可爱，两岁正是最黏人的时候吧")
    ex_reply = violetdb.add_message("assistant", "outgoing", "text", "嗯，能走出来就好")
    violetdb.add_message("assistant", "outgoing", "text", "面试的事，紧张挺正常的，还有好几天呢，慢慢准备就好啦")
    violetdb.add_inbound_message("p911-r1", "wx-1", 0, 1, SAY)
    ids = {
        "user": user, "ex_reply": ex_reply,
        "interview": violetdb.add_event_memory(INTERVIEW, kind="event", progress="planned", event_time="2026-11-11T15:00:00+08:00",
                                            source_message_ids=[user]),
        "cat": violetdb.add_event_memory(CAT_MEMORY, kind="fact", source_message_ids=[user]),
        "ex": violetdb.add_event_memory(EX, kind="event", progress="done", source_message_ids=[user]),
    }
    ids["task"] = violetdb.create_task_session(task_name="删除前男友相关记忆", task_description="用户要求忘掉前男友的事",
                                            task_info={"target_memories": [EX], "request": "还有我上个月刚和前男友分手了"},
                                            status="pending_info")
    violetdb.update_task_session(task_id=ids["task"], status="failed", result={"target_memories": [EX]})
    return ids


def test_the_request_is_carried_out_before_the_reply_and_only_its_target_goes(violetdb, first_turn):
    from ai.memory_forget import forget_note, settle_forget_request, settled_forget
    outcome = settle_forget_request(violetdb, FORGET, "t4")
    assert outcome["status"] == "forgotten" and outcome["memory_id"] == first_turn["ex"]
    assert violetdb.get_event_memory(first_turn["ex"]) is None
    assert violetdb.get_event_memory(first_turn["cat"]) and violetdb.get_event_memory(first_turn["interview"])
    text = violetdb.fetch_one("SELECT content FROM messages WHERE id = ?", (first_turn["user"],))["content"]
    assert "前男友" not in text and "走出来" not in text and "年糕" in text and "15:00" in text
    task = violetdb.fetch_one("SELECT * FROM task_sessions WHERE id = ?", (first_turn["task"],))
    assert all("分手" not in (task[c] or "") for c in ("task_info", "result"))       # the verbatim copies are gone
    for row in violetdb.fetch_all("SELECT content FROM inbound_messages"):
        assert "前男友分手" not in (row["content"] or "")
    assert settled_forget(violetdb, "t4") == {"status": "forgotten", "memory_id": first_turn["ex"]}
    entry = violetdb.fetch_one("SELECT detail FROM profile_audit_log WHERE action = 'forget'")
    assert json.loads(entry["detail"])["turn_id"] == "t4" and "分手" not in entry["detail"]
    assert "已经处理好了" in forget_note(outcome) and "不要说做不到" in forget_note(outcome)


@pytest.mark.parametrize("text,status", [("那件事你就忘掉吧", "not_found")])
def test_nothing_certain_nothing_deleted_and_the_memory_model_keeps_to_it(violetdb, first_turn, text, status):
    from ai.agents import MemoryAgent
    from ai.memory_forget import forget_note, settle_forget_request
    outcome = settle_forget_request(violetdb, text, "t5")
    assert outcome["status"] == status and "什么都没有删除" in forget_note(outcome)
    with turn(text, "t5"):
        later = json.loads(MemoryAgent()._tool_retract_memory({"memory_id": first_turn["ex"], "reason": "用户要求",
                                                               "evidence": text, "forget": True}))
    assert later["action"] == "already_settled" and violetdb.get_event_memory(first_turn["ex"])["status"] == "active"


def test_two_equally_likely_memories_are_ambiguous(violetdb):
    from ai.memory_forget import settle_forget_request
    a = violetdb.add_event_memory("用户和前男友去过一次海边", kind="event", progress="done")
    b = violetdb.add_event_memory("用户的前男友喜欢打游戏", kind="event", progress="done")
    outcome = settle_forget_request(violetdb, "前男友的事都忘掉吧", "t6")
    assert outcome["status"] == "ambiguous"
    assert violetdb.get_event_memory(a)["status"] == violetdb.get_event_memory(b)["status"] == "active"


def pipeline_world(make_world, route="task"):
    w = make_world()
    w.llm.responders["fake-intent"] = lambda kw: intent_json(route, task={
        "exists": route == "task", "name": "删除前男友相关记忆", "description": "用户要求忘掉前男友的事"})
    chats: list = []
    w.llm.responders["fake-chat"] = lambda kw: chats.append(kw) or "好，已经忘掉啦"
    memory_results: list = []

    def memory(kw):
        tools = [json.loads(m["content"]) for m in kw["messages"] if m["role"] == "tool"]
        memory_results.extend(tools[-1:])
        if not tools and "忘掉" in kw["messages"][-1]["content"]:
            ex = w.db.fetch_one("SELECT id FROM event_memories WHERE content LIKE '%前男友%'")
            return completion(tool_calls=[{"name": "retract_memory", "arguments": {
                "memory_id": ex["id"] if ex else 999, "reason": "用户要求忘掉", "evidence": FORGET, "forget": True}}])
        return "整理完了"
    w.llm.responders["fake-memory"] = memory
    return w, chats, memory_results


def system_of(kw) -> str:
    return "\n".join(m.get("content") or "" for m in kw["messages"] if m["role"] in ("system", "user"))


def test_in_the_pipeline_no_failed_task_and_the_reply_is_told_the_truth(make_world, first_turn):
    from tests.test_phase2_scenarios import say
    w, chats, memory_results = pipeline_world(make_world)
    tasks_before = w.db.fetch_one("SELECT COUNT(*) AS n FROM task_sessions")["n"]
    say(w, FORGET)
    assert w.db.fetch_one("SELECT COUNT(*) AS n FROM task_sessions")["n"] == tasks_before    # no Performer task
    assert w.llm.calls_for("fake-performer") == []
    system = system_of(chats[-1])
    assert "【遗忘】用户要你忘掉的那件事已经处理好了" in system and EX not in system
    history = "\n".join(m.get("content") or "" for m in chats[-1]["messages"] if m["role"] in ("user", "assistant"))
    assert "前男友分手" not in history and "走出来" not in history and "年糕" in history
    assert w.db.get_event_memory(first_turn["ex"]) is None
    assert any(r.get("action") == "already_settled" for r in memory_results)     # the memory model did not act again


def test_in_the_pipeline_a_failure_is_reported_as_a_failure(make_world, first_turn, monkeypatch):
    import ai.memory_forget as mf
    from tests.test_phase2_scenarios import say
    w, chats, memory_results = pipeline_world(make_world)

    def broken(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(mf, "forget_event_memory", broken)
    say(w, FORGET)
    system = system_of(chats[-1])
    assert "处理时出错了，这次什么都没有删除" in system and "已经处理好了" not in system
    assert w.db.get_event_memory(first_turn["ex"])["status"] == "active"          # really not deleted
    assert any(r.get("action") == "already_settled" and r.get("status") == "failed" for r in memory_results)


from tests.test_phase2_scenarios import make_world  # noqa: E402,F401  (fixture)
