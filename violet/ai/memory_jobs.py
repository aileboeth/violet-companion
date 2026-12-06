"""Background memory consolidation (MemoryAgent off the reply's critical path).

Lifecycle of a ``memory_jobs`` row (one per user turn, unique turn_id):
    waiting_reply -> pending (reply sent) -> running -> done
                                                  \\-> pending (retry, backoff) -> ... -> failed
Recovery at startup: running -> pending; waiting_reply older than
VIOLET_MEMORY_WAIT_REPLY_SECONDS -> pending (reply unknown).

Memory writes are idempotent per turn (event_memories.source_turn_id,
commitments.source_turn_id, user_situations.source_turn_id), so a retried job does not create duplicates.

Phase 9.4 (real run cys-p94-sched-r1: set_situation succeeded, then the next model call was refused and the job was
just "failed"): memory_jobs.progress records, per attempt, every write that really succeeded and why the attempt
stopped ("complete" / "error" / "budget" -- a budget refusal only exists in the test tools). A retry is told what is
already written, so it only adds what is still missing. job_outcome() reads it back:
    unprocessed  nothing attempted yet                 partial      something written, the work did not finish
    complete     the model finished (status done)      interrupted  attempted, nothing written, not finished
plus budget_interrupted when the last stop was a budget refusal. The status column keeps its old meaning.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import timedelta
from typing import Any

from ai.memory_model import mentions_topic, nothing_to_remember, parse_time
from ai.settings import env_float, env_int

logger = logging.getLogger("violet.memory_jobs")

# ---------------------------------------------------------------------------
# Zero-LLM phatic / non-factual skip gate (saves tokens & queue contention)
# ---------------------------------------------------------------------------
_NO_WORDS_LINE_RE = re.compile(
    r"^\s*\[(?:对方发来一个表情包|用户发来一个表情包|表情包|表情|QQ表情|拍了拍你|引用)[^\]\n]*\][^\n]*$"
)
_NO_WORDS_INLINE_RE = re.compile(r"\[(?:表情|QQ表情|表情包|拍了拍你)[^\]\n]*\]|\[引用[^\]\n]*\]")
_MEDIA_OR_RICH_RE = re.compile(
    r"\[(?:用户发来一张图片|语音，转成文字是：|对方发来一个文件|对方分享了一个位置|对方分享了一个链接|转发来的聊天记录)"
)
_MEMORY_SIGNAL_RE = re.compile(
    r"(\d|今天|明天|后天|昨天|昨晚|今早|今晚|明早|明晚|下周|上周|这周|周一|周二|周三|周四|周五|周六|周日|周天|星期|"
    r"月底|月初|早八|早课|上午|下午|中午|晚上|凌晨|"
    r"喜欢|讨厌|最爱|偏爱|习惯|过敏|忌口|不吃|不喝|别问|不要问|少问|别提|不想聊|别跟我|别叫我|叫我|称呼|名字|"
    r"记住|记得|忘了|忘掉|别记|删掉|记错|其实|改到|改成|推迟|提前|取消|不去|考完|结束|完成|办完|答应|提醒|喊我|"
    r"累|困|饿|痛|疼|发烧|感冒|生病|难受|开心|高兴|难过|伤心|委屈|生气|气死|焦虑|紧张|压力|崩溃|哭|失眠|睡不着|"
    r"加班|好忙|忙死|放假|请假|出差|考试|面试|答辩|汇报|作业|论文|聚餐|旅游|搬家|换了|买|吃|喝|住|读|学|工作|上班|下班|上课|下课|"
    r"我(?:是|在|去|要|想|爱|觉得|准备|打算|计划|有|养|刚|回|出|先去|已经|最近|平时|以后|每天|一般))",
    re.I,
)
_PURE_GREETING_PHRASES = frozenset({
    "在吗", "在不在", "干啥", "干啥呢", "在干啥", "干嘛", "干嘛呢", "在干嘛", "忙啥", "忙啥呢", "在忙吗", "忙吗",
    "早", "早安", "早上好", "上午好", "中午好", "下午好", "晚上好", "午安",
    "这么早", "起这么早", "起得好早", "好早", "还没睡", "怎么还没睡", "睡了吗", "睡了没",
    "吃了吗", "吃饭了吗", "吃饭没", "下课了吗", "下班了吗",
    "你好", "嗨", "哈喽", "hello", "hi", "hey", "yo",
})
_REACTIVE_PHATIC_PHRASES = frozenset({
    "好吧", "行吧", "好呀", "好哒", "好滴", "好的", "可以", "可以呀", "可以的", "没问题",
    "没事", "没事儿", "没关系", "不用谢", "不客气", "谢谢", "谢谢你", "感谢", "多谢",
    "辛苦了", "支持你", "加油", "冲", "冲冲冲", "厉害", "牛", "牛逼", "绝了",
    "笑死", "笑死我了", "哈哈我也是", "我也是", "确实", "有道理", "懂了", "明白了",
    "知道了", "收到", "了解", "还行", "还好", "还好吧", "挺好的", "真好", "不错", "不错呀",
    "对呀", "对啊", "是的", "是呀", "是啊", "是吗", "真的吗", "真的假的", "然后呢", "还有呢",
    "怎么说", "展开说说", "拍拍你", "抱抱", "摸摸头", "摸摸",
    "晚安", "拜拜", "再见", "回头聊", "回聊", "下次聊", "88", "886", "先撤了", "晚点聊", "一会儿聊",
})
_PUNCT_STRIP_RE = re.compile(r"[\s，。！？,.!?~～…、]+")
_TRAIL_PARTICLE_RE = re.compile(r"[呀啊呢吧啦哦哈噢滴哒]+$")


def _phatic_variants(cleaned: str) -> tuple[str, ...]:
    variants = [cleaned]
    stripped = _TRAIL_PARTICLE_RE.sub("", cleaned)
    if stripped and stripped != cleaned:
        variants.append(stripped)
    if len(cleaned) > 1 and cleaned[-1] == "嘛":
        variants.append(cleaned[:-1])
    return tuple(variants)
_ASSISTANT_QUESTION_RE = re.compile(
    r"(?:[?？]\s*$|吗[？?！!。]*$|么[？?！!。]*$|呢[？?]*$|"
    r"几点|哪天|哪儿|哪里|什么|怎么|要不要|去不去|有没有|是不是|考完没|做好没|还去|打算|准备|喜欢|叫你)"
)


def _previous_assistant_text(
    db,
    user_message_id: int | None,
    user_message: str,
    assistant_reply: str | None,
) -> str:
    try:
        if user_message_id is not None:
            row = db.fetch_one(
                "SELECT content FROM messages WHERE role != 'user' AND id < ? ORDER BY id DESC LIMIT 1",
                (int(user_message_id),),
            )
            return str((row or {}).get("content") or "").strip()
        rows = db.fetch_all("SELECT role, content FROM messages ORDER BY id DESC LIMIT 6")
    except Exception:                                        # noqa: BLE001
        return ""
    cur_reply = (assistant_reply or "").strip()
    cur_user = (user_message or "").strip()
    skipped_reply = False
    skipped_user = False
    for row in rows:
        role = row.get("role")
        content = str(row.get("content") or "").strip()
        if not content:
            continue
        if role != "user":
            if cur_reply and not skipped_reply and content == cur_reply:
                skipped_reply = True
                continue
            return content
        if cur_user and not skipped_user and content == cur_user:
            skipped_user = True
    return ""


def _touches_open_event(db, user_message: str) -> bool:
    try:
        events = db.list_recent_event_memories(kinds=["event", "legacy"], include_ended=False, limit=15)
    except Exception:                                        # noqa: BLE001
        return False
    return any(mentions_topic(user_message, str(e.get("content") or "")) for e in events)


def should_skip_memory_turn(
    db,
    user_message: str,
    assistant_reply: str | None = None,
    *,
    user_message_id: int | None = None,
) -> tuple[bool, str]:
    """Return (True, reason) only for pure phatic / zero-fact-increment turns; never skip real facts,
    preferences, boundaries, plans, emotions/states, media, or answers to Violet's prior questions."""
    raw = (user_message or "").strip()
    if not raw:
        return True, "empty"
    if _MEDIA_OR_RICH_RE.search(raw):
        return False, "media_or_rich"
    lines = [line for line in raw.splitlines() if not _NO_WORDS_LINE_RE.match(line)]
    plain = _NO_WORDS_INLINE_RE.sub("", "\n".join(lines)).strip()
    if not plain:
        return True, "filler_only"
    cleaned = _PUNCT_STRIP_RE.sub("", plain.lower())
    if not cleaned:
        return True, "filler_only"
    if _MEMORY_SIGNAL_RE.search(plain):
        return False, "memory_signal"
    if len(cleaned) > 10:
        return False, "substantive_length"
    variants = _phatic_variants(cleaned)
    if any(v in _PURE_GREETING_PHRASES for v in variants):
        return True, "pure_greeting"
    if nothing_to_remember(raw) or any(v in _REACTIVE_PHATIC_PHRASES for v in variants):
        prev_assistant = _previous_assistant_text(db, user_message_id, raw, assistant_reply)
        if prev_assistant and _ASSISTANT_QUESTION_RE.search(prev_assistant):
            return False, "answers_question"
        if _touches_open_event(db, plain):
            return False, "open_event_overlap"
        return True, "filler_only" if nothing_to_remember(raw) else "phatic_short"
    return False, "keep"


def build_memory_input(user_message: str, assistant_reply: str | None) -> str:
    text = f"用户说：{user_message}"
    if assistant_reply:
        text += f"\nViolet 实际回复：{assistant_reply}"
        if assistant_reply.strip() == _fallback_reply():
            # phase 9.2.1 (p92-tools-1 #11): Chat failed and only the canned line went out -- nothing was answered or
            # looked up this turn, so nothing the user asked about (a condition, a question) may be taken as settled
            text += "\n（这是系统兜底消息：Violet 这一轮没能正常回复，没有回答也没有查到任何东西；不要据此推断任何事。）"
    return text


def _fallback_reply() -> str:
    from ai.settings import env_str
    from violet_runtime import DEFAULT_FALLBACK_REPLY
    return (env_str("VIOLET_FALLBACK_REPLY", DEFAULT_FALLBACK_REPLY) or "").strip()


def read_progress(job: dict[str, Any]) -> dict[str, Any]:
    try:
        data = json.loads(job.get("progress") or "{}")
    except (TypeError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return {"writes": list(data.get("writes") or []), "stops": list(data.get("stops") or [])}


def _progress_json(progress: dict[str, Any], attempt: int, written: list[dict[str, Any]], stop: str) -> str:
    return json.dumps({"writes": progress["writes"] + [{**w, "attempt": attempt} for w in written],
                       "stops": progress["stops"] + [{"attempt": attempt, "stop": stop, "writes": len(written)}]},
                      ensure_ascii=False)


def job_outcome(job: dict[str, Any]) -> dict[str, Any]:
    """How far a memory job really got (see the module docstring)."""
    progress = read_progress(job)
    last = progress["stops"][-1]["stop"] if progress["stops"] else None
    if job.get("status") == "done":
        state = "complete"
    elif progress["writes"]:
        state = "partial"
    elif not job.get("attempts"):
        state = "unprocessed"
    else:
        state = "interrupted"
    return {"state": state, "budget_interrupted": last == "budget", "writes": progress["writes"],
            "retry_pending": job.get("status") == "pending" and state != "complete"}


class MemoryWorker:
    def __init__(self, db, memory_agent, poll_interval: float = 0.2):
        self.db = db
        self.memory_agent = memory_agent
        self.poll_interval = poll_interval
        self.max_attempts = max(1, env_int("VIOLET_MEMORY_MAX_ATTEMPTS", 3))
        self.retry_base = env_float("VIOLET_MEMORY_RETRY_BASE_SECONDS", 30.0)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._running_job: int | None = None

    # -- queue ------------------------------------------------------------------
    def enqueue(self, turn_id: str, user_message: str, user_message_id: int | None) -> int | None:
        job_id = self.db.add_memory_job(turn_id, user_message, user_message_id, status="waiting_reply")
        if job_id is None:
            logger.info("memory job for turn %s already exists", turn_id)
        return job_id

    def mark_ready(self, turn_id: str, assistant_reply: str | None) -> None:
        job = self.db.get_memory_job_by_turn(turn_id)
        if not job or job["status"] != "waiting_reply":
            return
        self.db.update_memory_job(job["id"], status="pending", assistant_reply=assistant_reply, next_attempt_at=self.db.now())
        self._wake.set()

    def recover(self) -> int:
        from ai import memory_scope                       # 2026-11-02: every persona's own jobs
        total = 0
        for scope in memory_scope.all_scopes():
            with memory_scope.run_as(scope):
                total += self._recover()
        return total

    def _recover(self) -> int:
        recovered = 0
        for job in self.db.list_memory_jobs(["running"]):
            self.db.update_memory_job(job["id"], status="pending", last_error="interrupted; recovered at startup")
            recovered += 1
        cutoff = parse_time(self.db.now()) - timedelta(seconds=env_float("VIOLET_MEMORY_WAIT_REPLY_SECONDS", 120))
        for job in self.db.list_memory_jobs(["waiting_reply"]):
            created = parse_time(job["created_at"])
            if created and created < cutoff:
                self.db.update_memory_job(job["id"], status="pending", last_error="reply never confirmed")
                recovered += 1
        if recovered:
            logger.warning("memory jobs: %d recovered", recovered)
        return recovered

    # -- processing ------------------------------------------------------------------
    def run_once(self) -> bool:
        from ai import memory_scope                       # 2026-11-02: the jobs of every persona, each in its own
        now = time.monotonic()
        if now - getattr(self, "_scopes_at", -99.0) > 5.0:  # the loop polls 5x a second: the files are read rarely
            self._scopes, self._scopes_at = memory_scope.all_scopes(), now
        for scope in self._scopes:
            with memory_scope.run_as(scope):
                if self._run_once():
                    return True
        return False

    def _run_once(self) -> bool:
        job = self.db.claim_next_memory_job()
        if job is None:
            return False
        self._running_job = job["id"]
        from ai.diagnostics import turn_scope
        try:
            # 0.7.5: the job's log lines (and the troubleshooting log) carry the turn it belongs to
            with turn_scope(job.get("turn_id")):
                self._process(job)
        finally:
            self._running_job = None
        return True

    def _process(self, job: dict[str, Any]) -> None:
        progress = read_progress(job)
        written: list[dict[str, Any]] = []              # filled by the MemoryAgent run as writes succeed
        from ai import pipeline_state as _ps                 # 2026-11-02: the 流程 page shows this step too
        skip, skip_reason = should_skip_memory_turn(
            self.db,
            job["user_message"],
            job.get("assistant_reply"),
            user_message_id=job.get("user_message_id"),
        )
        if skip and not progress["writes"]:
            _ps.turn_node(
                job.get("turn_id"), "Memory", "skipped",
                note=f"纯寒暄/无事实增量，跳过记忆整理（{skip_reason}）",
            )
            self.db.update_memory_job(
                job["id"], status="done", finished_at=self.db.now(),
                progress=_progress_json(progress, job["attempts"], [], f"skipped_{skip_reason}"),
            )
            try:
                from ai import story_recorder
                story_recorder.after_turn(self.db, job["user_message"], job.get("assistant_reply") or "")
            except Exception:                               # noqa: BLE001
                logger.debug("story post-turn hook failed", exc_info=True)
            return
        call_context = {
            "turn_id": job["turn_id"],
            "user_message": job["user_message"],
            "assistant_reply": job.get("assistant_reply"),
            "user_message_id": job.get("user_message_id"),
            "background_job": True,         # the final text of this run is never read (phase 7 B.2)
            "write_log": written,
            "previous_writes": list(progress["writes"]),
        }
        memory_input = build_memory_input(job["user_message"], job.get("assistant_reply"))
        _ps.turn_node(job.get("turn_id"), "Memory", "running", input_data={"memory_input": memory_input},
                      note=f"后台整理记忆（第 {job['attempts']} 次）")
        try:
            result = self.memory_agent.run(memory_input, call_context=call_context) or {}
            if isinstance(result, dict) and result.get("failed"):
                reason = result.get("finish_reason") or "empty_or_blocked"
                raise RuntimeError(f"memory agent failed ({reason})")
        except Exception as exc:
            error = f"{exc.__class__.__name__}: {exc}"[:500]
            _ps.turn_node(job.get("turn_id"), "Memory", "failed", output_data={"error": error, "writes": written},
                          note="整理失败" + ("，稍后重试" if job["attempts"] < self.max_attempts else ""))
            stop = "budget" if exc.__class__.__name__ == "BudgetExceeded" else "error"
            saved = _progress_json(progress, job["attempts"], written, stop)
            if job["attempts"] >= self.max_attempts:
                logger.error("memory job %s failed permanently after %d attempts (%d writes kept): %s", job["id"],
                             job["attempts"], len(progress["writes"]) + len(written), error)
                self.db.update_memory_job(job["id"], status="failed", last_error=error, finished_at=self.db.now(),
                                          progress=saved)
            else:
                delay = self.retry_base * (2 ** (job["attempts"] - 1))
                next_at = (parse_time(self.db.now()) + timedelta(seconds=delay)).isoformat()
                logger.warning("memory job %s failed (attempt %d, %d writes kept), retry in %.0fs: %s", job["id"],
                               job["attempts"], len(progress["writes"]) + len(written), delay, error)
                self.db.update_memory_job(job["id"], status="pending", last_error=error, next_attempt_at=next_at,
                                          progress=saved)
            return
        _ps.turn_node(job.get("turn_id"), "Memory", "done",
                      output_data={"messages": result.get("messages") if isinstance(result, dict) else None,
                                   "writes": written or "这一轮没有要记的"},
                      note=f"记下 {len(written)} 条" if written else "这一轮没有要记的")
        # last_error of an earlier failed attempt is kept on purpose (traceability).
        self.db.update_memory_job(job["id"], status="done", finished_at=self.db.now(),
                                  progress=_progress_json(progress, job["attempts"], written, "complete"))
        # 2026-11-26: async post-turn story recorder & chat-driven story director check (zero reply latency)
        try:
            from ai import story_recorder
            story_recorder.after_turn(self.db, job["user_message"], job.get("assistant_reply") or "")
        except Exception:                                   # noqa: BLE001
            logger.debug("story post-turn hook failed", exc_info=True)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self.run_once():
                    continue
            except Exception:
                logger.exception("memory worker iteration failed")
            self._wake.wait(self.poll_interval)
            self._wake.clear()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="violet-memory", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Test helper: no runnable pending job and nothing running."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            busy = self._running_job is not None or any(
                (parse_time(j.get("next_attempt_at")) or parse_time(self.db.now())) <= parse_time(self.db.now())
                for j in self.db.list_memory_jobs(["pending", "running"])
            )
            if not busy:
                return True
            time.sleep(0.02)
        return False
