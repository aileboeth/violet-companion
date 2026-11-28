"""Message runtime: receive -> inbox -> debounce -> serial turn worker -> outbox.

Replaces the module-level loop/threads that used to live in main.py.
Guarantees (single WeChat user, single process):

* Every received item is written to ``inbound_messages`` before the poll
  cursor is committed; redelivered items are dropped by ``dedup_key``.
* One bad item (download/typing/DB error) never stops the poll loop; the loop
  itself runs under a supervisor that restarts it after unexpected errors.
* Turns are processed one at a time by a single worker thread, and the
  proactive scheduler shares ``pipeline_lock``; agents never run two
  pipelines concurrently, so context cannot bleed between turns.
* The user's message is stored in ``messages`` exactly once per turn, even
  when the pipeline fails.
* Every outgoing message gets an ``outbound_messages`` row with a final status
  (sent / failed / cancelled / skipped).
"""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import random
import re
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

import requests

from ai.chat_output import attach_images, normalize_chat_output
from ai.conversation_state import TopicTracker
from ai.memory_jobs import MemoryWorker
from ai.onboarding import OnboardingPlanner
from ai.profile_store import Profile
from ai.settings import env_bool, env_float, env_int, env_str

logger = logging.getLogger("violet.runtime")

ITEM_TEXT, ITEM_IMAGE, ITEM_VOICE, ITEM_FILE, ITEM_VIDEO = 1, 2, 3, 4, 5
_ITEM_NAMES = {ITEM_TEXT: "text", ITEM_IMAGE: "image", ITEM_VOICE: "voice", ITEM_FILE: "file", ITEM_VIDEO: "video"}

DEFAULT_FALLBACK_REPLY = "我这边刚刚卡了一下，没接上你的话，你再说一次好不好"
IMAGE_DOWNLOAD_FAILED_TEXT = "[用户发来一张图片，但图片没能加载出来]"
IMAGE_VISION_FAILED_TEXT = "[用户发来一张图片，但暂时没能看清图片内容]"
IMAGE_INTERRUPTED_TEXT = "[用户之前发来一张图片，但处理被中断了]"

TYPING_ON, TYPING_OFF = 1, 2


# ---------------------------------------------------------------------------
# Turn completion detection (rule-based, no LLM) — unchanged from main.py
# ---------------------------------------------------------------------------

_INCOMPLETE_PREFIXES = ("我跟你说", "就是", "那个", "你知道吗")
_INCOMPLETE_SUFFIXES = ("，", "然后", "但是", "因为", "就是")


def is_incomplete(messages: list[str]) -> bool:
    """Return True if the buffered messages look unfinished and we should wait longer."""
    if not messages:
        return False
    last = messages[-1].strip()
    if len(messages) == 1 and len(last) < 5:
        if any(last.startswith(p) for p in _INCOMPLETE_PREFIXES):
            return True
    if any(last.endswith(s) for s in _INCOMPLETE_SUFFIXES):
        return True
    return False


# ---------------------------------------------------------------------------
# Turn + debounce buffer
# ---------------------------------------------------------------------------

@dataclass
class Turn:
    inbound_ids: list[int]
    texts: list[str]
    received_at: str | None = None
    origin: str = "live"            # live | recovered
    turn_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    channel: str = "wechat"         # phase 10: where the words came from -- and where the reply goes
    peer_id: str = ""

    @property
    def combined(self) -> str:
        return "\n".join(t for t in self.texts if t)


@dataclass
class _Entry:
    inbound_id: int
    text: str | None = None
    future: Future | None = None
    received_at: str | None = None


class TurnBuffer:
    """Collects items until the user pauses, then emits one Turn.

    Images are added as futures (download + vision run in the background); the
    flush waits for them so the combined text keeps the original order.
    """

    def __init__(
        self,
        on_ready: Callable[[Turn], None],
        normal_delay: float,
        extra_delay: float,
        media_wait_max: float = 75.0,
        timer_factory: Callable[..., threading.Timer] = threading.Timer,
        conversation: tuple[str, str] = ("wechat", ""),
    ):
        self.conversation = conversation          # phase 10: one buffer per (channel, peer)
        self._on_ready = on_ready
        self.normal_delay = normal_delay
        self.extra_delay = extra_delay
        self.media_wait_max = media_wait_max
        self._timer_factory = timer_factory
        self._lock = threading.Lock()
        self._entries: list[_Entry] = []
        self._flushing = False
        self._timer: threading.Timer | None = None
        self._gen: int = 0
        self._flush_requested_at: float | None = None

    def set_delays(self, normal: float, extra: float) -> None:
        with self._lock:
            self.normal_delay, self.extra_delay = normal, extra

    def has_pending(self) -> bool:
        with self._lock:
            return bool(self._entries) or self._flushing

    def cancel(self) -> None:
        with self._lock:
            self._gen += 1
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._entries.clear()
            self._flush_requested_at = None

    def add_text(self, inbound_id: int, text: str, received_at: str | None = None) -> float:
        with self._lock:
            self._entries.append(_Entry(inbound_id, text=text, received_at=received_at))
            return self._schedule_locked(self._delay_locked())

    def add_media(self, inbound_id: int, future: Future, received_at: str | None = None) -> float:
        with self._lock:
            self._entries.append(_Entry(inbound_id, future=future, received_at=received_at))
            return self._schedule_locked(self._delay_locked())

    def flush_now(self) -> None:
        with self._lock:
            self._gen += 1
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        self._flush(gen=None)

    def _delay_locked(self) -> float:
        texts = [e.text for e in self._entries if e.text is not None]
        return self.extra_delay if is_incomplete(texts) else self.normal_delay

    def _schedule_locked(self, delay: float) -> float:
        if self._timer is not None:
            self._timer.cancel()
        self._gen += 1
        gen = self._gen
        self._flush_requested_at = None
        self._timer = self._timer_factory(delay, lambda g=gen: self._flush(g))
        self._timer.daemon = True
        self._timer.start()
        return delay

    def _flush(self, gen: int | None = None) -> None:
        with self._lock:
            if gen is not None and gen != self._gen:
                return
            if not self._entries:
                self._timer = None
                return
            unresolved = [e for e in self._entries if e.future is not None and not e.future.done()]
            if unresolved:
                if self._flush_requested_at is None:
                    self._flush_requested_at = time.monotonic()
                if time.monotonic() - self._flush_requested_at < self.media_wait_max:
                    self._gen += 1
                    next_gen = self._gen
                    self._timer = self._timer_factory(0.3, lambda g=next_gen: self._flush(g))
                    self._timer.daemon = True
                    self._timer.start()
                    return
            entries, self._entries = self._entries, []
            self._flushing = True
            self._timer = None
            self._flush_requested_at = None

        try:
            texts = []
            for entry in entries:
                if entry.future is None:
                    texts.append(entry.text or "")
                    continue
                try:
                    texts.append(entry.future.result(timeout=0) or IMAGE_VISION_FAILED_TEXT)
                except Exception:
                    texts.append(IMAGE_VISION_FAILED_TEXT)
            turn = Turn(
                inbound_ids=[e.inbound_id for e in entries],
                texts=texts,
                received_at=entries[-1].received_at,
                channel=self.conversation[0],
                peer_id=self.conversation[1],
            )
            try:
                self._on_ready(turn)
            except Exception:
                logger.exception("could not enqueue turn %s", turn.turn_id)
        finally:
            with self._lock:
                self._flushing = False


# ---------------------------------------------------------------------------
# Sending with explicit status (outbox)
# ---------------------------------------------------------------------------

class SendRejected(RuntimeError):
    """The iLink API answered but refused the message (ret/errcode != 0)."""


@dataclass
class SendReport:
    sent: list[dict[str, Any]] = field(default_factory=list)
    failed: list[dict[str, Any]] = field(default_factory=list)
    cancelled: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    blocked: str | None = None          # phase 10: the outbound guard refused the whole send (reason code)
    interrupted: bool = False           # 2026-11-09: the owner wrote again while she was sending; the rest was left out

    @property
    def ok(self) -> bool:
        return not self.failed and not self.cancelled and self.blocked is None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sent_count": len(self.sent),
            "failed_count": len(self.failed),
            "cancelled_count": len(self.cancelled),
            "skipped_count": len(self.skipped),
            "sent_messages": self.sent,
            "error": self.failed[0].get("error") if self.failed else (f"blocked: {self.blocked}" if self.blocked else None),
            "blocked": self.blocked,
            "interrupted": self.interrupted,
        }


def _response_error(response: Any) -> str | None:
    if not isinstance(response, dict):
        return None
    ret, errcode = response.get("ret"), response.get("errcode")
    if ret not in (None, 0) or errcode not in (None, 0):
        return f"ret={ret} errcode={errcode} errmsg={response.get('errmsg')}"
    return None


def is_uncertain_send_error(exc: BaseException) -> bool:
    """Errors where the request reached (or may have reached) the server, so delivery is unknown."""
    if isinstance(exc, (requests.ReadTimeout, TimeoutError)) and not isinstance(exc, requests.ConnectTimeout):
        return True
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return exc.response.status_code == 504
    return False


def is_retryable_send_error(exc: BaseException) -> bool:
    # ConnectTimeout / connection refused: the request never reached the server.
    # ReadTimeout and HTTP 504 are NOT retried: the message may already have been delivered.
    if isinstance(exc, requests.ConnectionError):
        return True
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return exc.response.status_code in (502, 503)
    return False


class MessageSender:
    """Sends text messages one by one with simulated typing and outbox records."""

    def __init__(
        self,
        client,
        db,
        simulate_typing: bool | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int | None = None,
        retry_delay: float | None = None,
        stats: dict[str, int] | None = None,
        channel: str | None = None,
        peer_id: str | None = None,
    ):
        # client: the WeChat ILinkClient, or (phase 10) a channels.base.PeerTransport -- the same send methods
        self.client = client
        self.db = db
        self.channel = channel
        self.peer_id = peer_id
        self.simulate_typing = env_bool("VIOLET_SIMULATE_TYPING", True) if simulate_typing is None else simulate_typing
        self.sleep = sleep
        self.max_attempts = max(1, max_attempts if max_attempts is not None else env_int("VIOLET_SEND_MAX_ATTEMPTS", 2))
        self.retry_delay = retry_delay if retry_delay is not None else env_float("VIOLET_SEND_RETRY_DELAY_SECONDS", 2.0)
        self.stats = stats if stats is not None else {}

    # -- typing (cosmetic; never allowed to break sending) --------------------
    def typing(self, status: int) -> bool:
        try:
            self.client.send_typing(status=status)
            return True
        except Exception as exc:
            count = self.stats.get("typing_failures", 0) + 1
            self.stats["typing_failures"] = count
            if count == 1 or count % 20 == 0:
                logger.warning("typing indicator failed (%d so far): %s", count, exc)
            return False

    def _simulate_typing_delay(self, text: str) -> None:
        if not self.simulate_typing:
            return
        min_delay = env_float("VIOLET_TYPING_MIN_DELAY_SECONDS", 1.0)
        max_delay = env_float("VIOLET_TYPING_MAX_DELAY_SECONDS", 20.0)
        upper = min(min_delay + len(text) * 0.3, max_delay)
        delay = random.uniform(min_delay, max(min_delay, upper))
        self.typing(TYPING_ON)
        elapsed = 0.0
        while elapsed < delay:
            step = min(5.0, delay - elapsed)
            self.sleep(step)
            elapsed += step
            if elapsed < delay:
                self.typing(TYPING_ON)
        self.typing(TYPING_OFF)

    # -- sending ------------------------------------------------------------
    def send_messages(
        self,
        messages: list[dict[str, Any]],
        origin: str,
        turn_id: str | None = None,
        proactive_event_id: int | None = None,
        record_history: bool = True,
        interrupted: Callable[[], bool] | None = None,
    ) -> SendReport:
        """interrupted (2026-11-09): asked before every message after the first one that went out; True = the owner
        has written again, the rest is not sent (recorded as skipped) and the next turn answers everything. In the real
        chat she kept sending five or six lines -- "晚安啦，笨蛋" twice -- about words the owner had already moved on from."""
        report = SendReport()
        stop_reason: str | None = None
        spoken: list[str] = []
        # Phase 10: the one outbound checkpoint. Every text of every origin passes it just before a channel sees it:
        # a loaded agent instruction, an internal context header, tool data or internal JSON is never delivered --
        # the whole send is refused (a reply missing one line could still be the wrong reply).
        from ai.channels.outbound import find_reply_leak, is_sealed, without_seal
        # phase 10.6, structural first: only messages built by ai/channels/outbound.py (the Chat agent's final text or
        # a sentence in Violet's code) may be sent; anything else -- e.g. a dict taken out of an agent result -- is
        # refused without reading it. Then the content scan, as a second line.
        leak = "unsealed" if any(not is_sealed(m) for m in messages) else find_reply_leak(messages)
        messages = [without_seal(m) for m in messages]
        if leak:
            for msg in messages:
                client_id = f"pybot-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
                outbound_id = self.db.add_outbound_message(client_id, origin, str(msg.get("type") or "text"),
                                                           "[已拦截：内部内容，没有发送]", turn_id, proactive_event_id,
                                                           status="skipped", channel=self.channel, peer_id=self.peer_id)
                self.db.update_outbound_message(outbound_id, error=f"blocked: {leak}")
                report.skipped.append({**msg, "content": None, "error": f"blocked: {leak}"})
            report.blocked = leak
            self.stats["outbound_blocked"] = self.stats.get("outbound_blocked", 0) + 1
            logger.error("outbound guard refused a %s send (%s); nothing was delivered", origin, leak)
            return report
        for msg in messages:
            msg_type = msg.get("type")
            content = msg.get("content")
            client_id = f"pybot-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
            if not report.interrupted and interrupted is not None and stop_reason is None and report.sent:
                try:
                    report.interrupted = bool(interrupted())
                except Exception:                           # noqa: BLE001 -- a broken check never stops a reply
                    logger.exception("could not check for newer messages")
            if report.interrupted:
                outbound_id = self.db.add_outbound_message(
                    client_id, origin, str(msg_type or "text"),
                    content if isinstance(content, str) else f"asset:{msg.get('asset_id')}", turn_id, proactive_event_id,
                    status="skipped", channel=self.channel, peer_id=self.peer_id)
                self.db.update_outbound_message(outbound_id, error="interrupted: the owner wrote again")
                report.skipped.append({**msg, "error": "interrupted"})
                continue
            if msg_type == "image":
                error = self._send_image_message(msg, client_id, origin, turn_id, proactive_event_id, record_history,
                                                 stop_reason, report)
                if error is not None and stop_reason is None:
                    stop_reason = f"previous message failed: {error}"[:300]
                continue
            if msg_type == "sticker":
                # 0.7.9: a sticker is decoration -- if it cannot go out, the words after it still do
                self._send_sticker_message(msg, client_id, origin, turn_id, proactive_event_id, record_history,
                                           stop_reason, report)
                continue
            if msg_type == "voice":
                # 2026-11-01 (user: 先发文字会让人以为她话说完了): only her voice, minutes later (ai/voice.py's queue;
                # a long text as several voice messages); as text now when there is no voice, later when it fails
                if content and stop_reason is None and self._can_speak():
                    spoken.append(content)
                    report.sent.append(msg)
                    continue
                msg_type, msg = "text", {**msg, "type": "text"}
            if msg_type != "text" or not content:
                self.db.add_outbound_message(client_id, origin, str(msg_type or "unknown"), content,
                                             turn_id, proactive_event_id, status="skipped", channel=self.channel,
                                             peer_id=self.peer_id)
                report.skipped.append(msg)
                continue
            outbound_id = self.db.add_outbound_message(client_id, origin, "text", content, turn_id, proactive_event_id,
                                                       channel=self.channel, peer_id=self.peer_id)
            if stop_reason is not None:
                # Never send later lines after an earlier one failed: order matters.
                self.db.update_outbound_message(outbound_id, status="cancelled", error=stop_reason)
                report.cancelled.append(msg)
                continue
            self._simulate_typing_delay(content)
            error = self._send_one(outbound_id, client_id, content, record_history)
            if error is None:
                report.sent.append(msg)
            else:
                report.failed.append({**msg, "error": error})
                stop_reason = f"previous message failed: {error}"[:300]
        if report.failed:
            self.stats["send_failures"] = self.stats.get("send_failures", 0) + len(report.failed)
        for text in spoken:
            self._voice_later(text, origin, turn_id, record_history)
        return report

    def _send_image_message(self, msg: dict[str, Any], client_id: str, origin: str, turn_id: str | None,
                            proactive_event_id: int | None, record_history: bool, stop_reason: str | None,
                            report: "SendReport") -> str | None:
        """Phase 6: send one stored image. Only complete, intact outbound assets; never twice."""
        from ai.images.media import MediaAssetStore
        store = MediaAssetStore(self.db)
        asset_id = msg.get("asset_id")
        denied = self._authorize_image(msg, origin)
        if denied:
            # never on the model's word alone: a marker is not a permission
            self.db.add_outbound_message(client_id, origin, "image", f"asset:{asset_id}", turn_id, proactive_event_id,
                                         status="skipped", channel=self.channel, peer_id=self.peer_id)
            self.db.execute("UPDATE outbound_messages SET error = ? WHERE client_id = ?",
                            (f"unauthorized_image: {denied}"[:300], client_id))
            logger.warning("image %s not sent: %s", asset_id, denied)
            report.skipped.append({**msg, "error": f"unauthorized_image: {denied}"})
            return None
        asset, problem = store.sendable(int(asset_id))
        if asset is not None and asset["send_status"] in ("sent", "unknown"):
            # already delivered, or delivery unknown after a crash (needs manual reconciliation): never resend
            self.db.add_outbound_message(client_id, origin, "image", f"asset:{asset_id}", turn_id, proactive_event_id,
                                         status="skipped", channel=self.channel, peer_id=self.peer_id)
            report.skipped.append(msg)
            return None
        outbound_id = self.db.add_outbound_message(client_id, origin, "image", f"asset:{asset_id}", turn_id,
                                                   proactive_event_id, channel=self.channel, peer_id=self.peer_id)
        if stop_reason is not None:
            self.db.update_outbound_message(outbound_id, status="cancelled", error=stop_reason)
            report.cancelled.append(msg)
            return None
        if problem:
            self.db.update_outbound_message(outbound_id, status="failed", error=problem[:300])
            if asset is not None:
                store.mark_send(asset["id"], "failed", problem[:300])
            report.failed.append({**msg, "error": problem})
            return problem
        store.mark_send(asset["id"], "sending")
        last_error = "unknown error"
        for attempt in range(1, self.max_attempts + 1):
            self.db.update_outbound_message(outbound_id, status="sending", increment_attempts=True)
            try:
                response = self.client.send_image(str(store.path_of(asset)))
                rejected = _response_error(response)
                if rejected:
                    raise SendRejected(rejected)
            except Exception as exc:
                last_error = f"{exc.__class__.__name__}: {exc}"[:300]
                if attempt < self.max_attempts and is_retryable_send_error(exc):
                    self.sleep(self.retry_delay * attempt)
                    continue
                status = "unknown" if is_uncertain_send_error(exc) else "failed"
                logger.error("image send %s (outbound #%s, asset %s): %s", status, outbound_id, asset["id"], last_error)
                self.db.update_outbound_message(outbound_id, status=status, error=last_error)
                store.mark_send(asset["id"], status, last_error)
                report.failed.append({**msg, "error": last_error})
                return last_error
            label = f"[图片：{asset.get('caption') or 'AI 生成的图片'}]"
            message_id = self.db.add_assistant_message("image", label, channel=self.channel, peer_id=self.peer_id) if record_history else None
            self.db.update_outbound_message(outbound_id, status="sent", message_id=message_id)
            store.mark_send(asset["id"], "sent")
            shared_event = self._mark_life_event_shown(asset)
            report.sent.append({**msg, "content": label, "life_event_id": shared_event})
            return None
        return last_error

    def _can_speak(self) -> bool:
        from ai import voice
        supports = getattr(self.client, "supports_voice", None)
        return callable(supports) and bool(supports()) and voice.ready()

    def _voice_later(self, text: str, origin: str, turn_id: str | None, record_history: bool) -> None:
        """Her voice for `text`, minutes later; a sentence that cannot be said goes out as text then. The history
        has it at once (as said), so a reply in between already knows it."""
        from ai import memory_scope, trace, voice
        if record_history:
            self.db.add_assistant_message("text", f"[语音] {text}", channel=self.channel, peer_id=self.peer_id)
        scope = memory_scope.current()                   # the voice queue runs in its own thread

        def outbound(kind: str, piece: str) -> tuple[str, int]:
            client_id = f"pybot-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
            with memory_scope.use(scope):
                return client_id, self.db.add_outbound_message(client_id, origin, kind, piece, turn_id, None,
                                                               channel=self.channel, peer_id=self.peer_id)

        def deliver(path, piece: str) -> None:
            with memory_scope.use(scope):
                _deliver(path, piece)

        def _deliver(path, piece: str) -> None:
            _client_id, outbound_id = outbound("voice", piece)
            try:
                self.db.update_outbound_message(outbound_id, status="sending", increment_attempts=True)
                rejected = _response_error(self.client.send_voice(str(path)))
                if rejected:
                    raise SendRejected(rejected)
            except Exception as exc:
                status = "unknown" if is_uncertain_send_error(exc) else "failed"
                self.db.update_outbound_message(outbound_id, status=status, error=f"{exc.__class__.__name__}: {exc}"[:300])
                if status == "unknown":
                    return
                raise
            self.db.update_outbound_message(outbound_id, status="sent")

        def fallback(piece: str) -> None:
            client_id, outbound_id = outbound("text", piece)
            with memory_scope.use(scope):
                error = self._send_one(outbound_id, client_id, piece, record_history=False)
            if error:
                raise RuntimeError(error)

        if voice.say_later(text, deliver, fallback=fallback, label=self.channel or ""):
            trace.step("发语音", 结果="排队生成（几分钟后发出，失败就改发文字）", 内容=trace.text(text))
        else:
            for piece in voice.chunks(text) or [text]:          # cannot happen after _can_speak(); never lose it
                fallback(piece)

    def _send_sticker_message(self, msg: dict[str, Any], client_id: str, origin: str, turn_id: str | None,
                              proactive_event_id: int | None, record_history: bool, stop_reason: str | None,
                              report: "SendReport") -> None:
        """0.7.9: one sticker of her collection (ai/stickers.py), looked up by number only."""
        from ai import stickers
        sticker, problem = stickers.sendable(self.db, msg.get("sticker_id"))
        label = f"[表情包：{(sticker or {}).get('description') or '表情'}]"
        outbound_id = self.db.add_outbound_message(client_id, origin, "sticker", label, turn_id, proactive_event_id,
                                                   channel=self.channel, peer_id=self.peer_id)
        from ai import trace
        if stop_reason is not None or problem:
            self.db.update_outbound_message(outbound_id, status="cancelled" if stop_reason else "skipped",
                                            error=(stop_reason or problem)[:300])
            report.skipped.append({**msg, "error": stop_reason or problem})
            trace.step("发表情包", 编号=msg.get("sticker_id"), 结果="不能发", 原因=stop_reason or problem)
            return
        send = getattr(self.client, "send_sticker", None) or self.client.send_image
        try:
            self.db.update_outbound_message(outbound_id, status="sending", increment_attempts=True)
            rejected = _response_error(send(str(stickers.path_of(sticker))))
            if rejected:
                raise SendRejected(rejected)
        except Exception as exc:
            error = f"{exc.__class__.__name__}: {exc}"[:300]
            status = "unknown" if is_uncertain_send_error(exc) else "failed"
            logger.warning("sticker %s not sent (%s): %s", sticker["id"], status, error)
            self.db.update_outbound_message(outbound_id, status=status, error=error)
            report.skipped.append({**msg, "error": error})      # not a failed reply: no fallback text for it
            trace.step("发表情包", 编号=sticker["id"], 结果="状态未知" if status == "unknown" else "失败", 原因=error)
            return
        message_id = self.db.add_assistant_message("text", label, channel=self.channel, peer_id=self.peer_id) if record_history else None
        self.db.update_outbound_message(outbound_id, status="sent", message_id=message_id)
        stickers.mark_used(self.db, sticker["id"])
        report.sent.append({**msg, "content": label})
        trace.step("发表情包", 编号=sticker["id"], 结果="已发出")

    def _mark_life_event_shown(self, asset: dict[str, Any]) -> int | None:
        """Phase 7 (D5): a picture of a life event that actually reached WeChat counts as telling it.

        Only after a successful send (this is the only caller), only once (an event already shared,
        by text or by an earlier picture, is not counted again), and only the sharing fields change --
        never whether or when the event happened.
        """
        event_id = asset.get("life_event_id")
        if not event_id:
            return None
        try:
            from ai.conversation_state import life_topic_key
            from ai.life_store import LifeStore
            store = LifeStore(self.db)
            event = store.event(int(event_id))
            if event is None or event["status"] != "happened" or event["share_count"] > 0:
                return None
            store.mark_shared(event["id"])
            self.db.add_topic_mention(life_topic_key(event["id"]), "violet_reply")
            return event["id"]
        except Exception:
            logger.exception("could not record the life event shown in image %s", asset.get("id"))
            return None

    def _authorize_image(self, msg: dict[str, Any], origin: str) -> str | None:
        """None if this image may be sent in this reply, else why not (phase 7, D2)."""
        asset_id, turn_key = msg.get("asset_id"), msg.get("turn_key")
        if origin != "reply":
            return f"images are only sent in replies, not in {origin} messages"
        if not isinstance(asset_id, int) or isinstance(asset_id, bool) or asset_id <= 0:
            return "invalid asset id"
        if not turn_key:
            return "no turn authorisation"
        asset = self.db.fetch_one("SELECT * FROM media_assets WHERE id = ?", (asset_id,))
        if asset is None:
            return "unknown asset"
        if asset["direction"] != "outbound" or not asset["ai_generated"] or asset["status"] != "ready":
            return "not a ready, AI-generated outbound image"
        task = self.db.fetch_one("SELECT * FROM image_tasks WHERE task_id = ?", (asset["task_id"],)) if asset["task_id"] else None
        if task is None or task["origin"] != "chat" or task["status"] != "succeeded":
            return "not produced by a successful chat image task"
        if task["turn_key"] != turn_key:
            return "produced in another turn"
        if asset_id not in json.loads(task["output_asset_ids"] or "[]"):
            return "not an output of its task"
        return None

    def _send_one(self, outbound_id: int, client_id: str, content: str, record_history: bool) -> str | None:
        last_error = "unknown error"
        for attempt in range(1, self.max_attempts + 1):
            self.db.update_outbound_message(outbound_id, status="sending", increment_attempts=True)
            try:
                response = self.client.send_text(content, client_id=client_id)
                rejected = _response_error(response)
                if rejected:
                    raise SendRejected(rejected)
            except Exception as exc:
                last_error = f"{exc.__class__.__name__}: {exc}"[:300]
                if attempt < self.max_attempts and is_retryable_send_error(exc):
                    logger.warning("send attempt %d/%d failed, retrying: %s", attempt, self.max_attempts, last_error)
                    self.sleep(self.retry_delay * attempt)
                    continue
                status = "unknown" if is_uncertain_send_error(exc) else "failed"
                logger.error("send %s (outbound #%s): %s", status, outbound_id, last_error)
                self.db.update_outbound_message(outbound_id, status=status, error=last_error)
                from ai import trace
                trace.step("发送", 渠道=self.channel, 消息号=outbound_id,
                           结果="状态未知" if status == "unknown" else "失败", 尝试次数=attempt, 原因=last_error)
                return last_error
            message_id = self.db.add_assistant_message("text", content, channel=self.channel, peer_id=self.peer_id) if record_history else None
            self.db.update_outbound_message(outbound_id, status="sent", message_id=message_id)
            from ai import trace
            trace.step("发送", 渠道=self.channel, 消息号=outbound_id, 结果="已发出", 尝试次数=attempt, 内容=trace.text(content))
            return None
        self.db.update_outbound_message(outbound_id, status="failed", error=last_error)
        return last_error


# ---------------------------------------------------------------------------
# Runtime
# ---------------------------------------------------------------------------

def _dedup_key(raw: dict[str, Any], index: int, item: dict[str, Any]) -> str:
    """Kept for callers of the old name; the key itself now lives with the WeChat channel."""
    from ai.channels.wechat_ilink import dedup_key
    return dedup_key(raw, index, item)


PAIRING_REPLIES = {
    "bound": "绑定好了，以后在这里也能和 Violet 聊天啦",
    "invalid": "绑定码不对或者已经过期了，请在 Violet 的管理后台重新生成一个",
    "locked": "绑定码错的次数太多了，请过一小时再试",
}


class VioletRuntime:
    def __init__(
        self,
        client,
        db,
        agents: dict[str, Any],
        proactive_scheduler=None,
        pipeline_runner: Callable[..., dict[str, Any]] | None = None,
        vision: Callable[[str], str] | None = None,
        sender: MessageSender | None = None,
        timer_factory: Callable[..., threading.Timer] = threading.Timer,
    ):
        if pipeline_runner is None:
            from ai.chat import run_pipeline as pipeline_runner
        if vision is None:
            from ai.vision import describe_image as vision
        self.client = client
        self.db = db
        self.started_at = db.now()          # work last touched before this belongs to a previous run
        self.agents = agents
        self.proactive_scheduler = proactive_scheduler
        self.pipeline_runner = pipeline_runner
        self.vision = vision
        self.stats: dict[str, int] = {}
        self.sender = sender or MessageSender(client, db, stats=self.stats, channel="wechat")
        self.pipeline_lock = threading.RLock()
        self._scope_guard = threading.Lock()
        self._scope_locks: dict[str, threading.RLock] = {"main": self.pipeline_lock}
        self.turn_queue: "queue.Queue[Turn]" = queue.Queue()
        self._scope_queues: dict[str, "queue.Queue[Turn]"] = {}
        self._scope_workers: dict[str, threading.Thread] = {}
        self._workers_started = False
        self._timer_factory = timer_factory
        self.buffer = self._new_buffer(("wechat", ""))
        # phase 10: every (channel, peer) has its own debounce buffer and outbox sender; WeChat keeps the two above
        self.buffers: dict[tuple[str, str], TurnBuffer] = {("wechat", ""): self.buffer}
        self._senders: dict[tuple[str, str], MessageSender] = {}
        self.channels = None                    # the ChannelManager sets itself here
        self.channels_active = False
        self._poll_stop = threading.Event()
        from ai.channels.identity import IdentityStore
        self.identities = IdentityStore(db)
        from ai import permissions                      # 2026-10-30: approvals tell the owner through this runtime
        permissions.attach_runtime(self)
        self.media_executor = ThreadPoolExecutor(max_workers=env_int("VIOLET_MEDIA_WORKERS", 2), thread_name_prefix="violet-media")
        self.poll_timeout = env_int("VIOLET_POLL_TIMEOUT_SECONDS", 3)
        self.poll_interval = env_float("VIOLET_POLL_INTERVAL_SECONDS", 1.0)
        self.recovery_max_age = env_float("VIOLET_RECOVERY_MAX_AGE_SECONDS", 600.0)
        self._stop = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._worker_thread: threading.Thread | None = None
        self.last_poll_ok_at: float | None = None
        self.last_poll_error: str | None = None
        self.consecutive_poll_errors = 0
        self.poll_restarts = 0
        if proactive_scheduler is not None and hasattr(proactive_scheduler, "attach_runtime"):
            proactive_scheduler.attach_runtime(is_busy=self.is_busy, pipeline_lock=self.pipeline_lock,
                                               channel_context=self.proactive_channel_context,
                                               scope_lock=self.scope_lock)
        # Phase 2: memory consolidation runs after the reply, in the background.
        self.tracker = TopicTracker(db)
        self.profile = Profile(db)
        self.onboarding = OnboardingPlanner(db, self.profile.facts)
        self.async_memory = env_bool("VIOLET_ASYNC_MEMORY", True) and agents.get("memory") is not None
        self.memory_worker = MemoryWorker(db, agents["memory"]) if self.async_memory else None

    # -- conversations (phase 10) -------------------------------------------
    def _new_buffer(self, conversation: tuple[str, str]) -> TurnBuffer:
        return TurnBuffer(
            self._enqueue_turn,
            normal_delay=env_float("DEBOUNCE_NORMAL", 5.0),
            extra_delay=env_float("DEBOUNCE_EXTRA", 10.0),
            media_wait_max=env_float("VISION_TIMEOUT_SECONDS", 60.0) + 15.0,
            timer_factory=self._timer_factory,
            conversation=conversation,
        )

    def buffer_for(self, conversation: tuple[str, str]) -> TurnBuffer:
        if conversation == ("wechat", ""):
            return self.buffer
        buffer = self.buffers.get(conversation)
        if buffer is None:
            buffer = self.buffers.setdefault(conversation, self._new_buffer(conversation))
            buffer.set_delays(self.buffer.normal_delay, self.buffer.extra_delay)
        return buffer

    def set_debounce(self, normal: float, extra: float) -> None:
        for buffer in list(self.buffers.values()):
            buffer.set_delays(normal, extra)

    @property
    def simulate_typing(self) -> bool:
        return self.sender.simulate_typing

    @simulate_typing.setter
    def simulate_typing(self, value: bool) -> None:
        # phase 10: main's reload hook used to set a plain attribute here that no sender read
        self.sender.simulate_typing = bool(value)
        for sender in list(self._senders.values()):
            sender.simulate_typing = bool(value)

    def adapter_for(self, channel: str):
        return self.channels.get(channel) if self.channels is not None and channel != "wechat" else None

    def sender_for(self, conversation: tuple[str, str]) -> MessageSender:
        """The outbox sender of one conversation. WeChat (and any channel that is not configured any more) uses the
        WeChat sender; other channels get the same MessageSender over their adapter."""
        channel, peer = conversation
        if channel == "wechat":
            return self.sender
        sender = self._senders.get(conversation)
        adapter = self.adapter_for(channel)
        if adapter is None:
            raise LookupError(f"channel {channel} is not configured")
        if sender is None or sender.client.adapter is not adapter:
            from ai.channels.base import PeerTransport
            base = self.sender
            sender = MessageSender(PeerTransport(adapter, peer), self.db, simulate_typing=base.simulate_typing,
                                   sleep=base.sleep, max_attempts=base.max_attempts, retry_delay=base.retry_delay,
                                   stats=self.stats, channel=channel, peer_id=peer)
            self._senders[conversation] = sender
        return sender

    def channel_context(self, channel: str | None):
        from ai.channels.context import DEFAULT
        if not channel or channel == "wechat" or self.channels is None:
            return DEFAULT
        try:
            return self.channels.context_for(channel)
        except Exception:
            logger.exception("channel context for %s unavailable", channel)
            return DEFAULT

    def proactive_conversation(self) -> tuple[str, str]:
        """Where a message Violet starts goes: the channel chosen in the Control Center, else the conversation the owner
        used last (a bound account on a running channel), else WeChat."""
        # 2026-11-02 (ai/memory_scope): only a channel of the persona whose memory is in effect -- another persona's
        # channel is another person. ("", "") = this persona has no channel to write on.
        from ai import memory_scope
        scope = memory_scope.current()
        mine = set(memory_scope.channels_of(scope)) if self.channels is not None else {"wechat"}
        choice = self.channels.proactive_channel() if self.channels is not None else "auto"
        candidates: list[tuple[str, str]] = []
        if choice not in ("auto", "", "wechat") and choice in mine:
            candidates.append((choice, self.identities.primary_peer(choice) or ""))
        if choice == "auto" or choice not in mine:
            row = None
            for row in self.db.fetch_all("SELECT channel, peer_id FROM inbound_messages WHERE status = 'done' "
                                         "ORDER BY id DESC LIMIT 200"):
                if (row.get("channel") or "wechat") in mine:
                    break
            else:
                row = None
            if row and row.get("channel") and row["channel"] != "wechat":
                candidates.append((row["channel"], row.get("peer_id") or ""))
            elif row is None and self.channels is not None:
                candidates += [(c, self.identities.primary_peer(c) or "") for c in sorted(mine) if c != "wechat"]
        for channel, peer in candidates:
            adapter = self.adapter_for(channel)
            entry = self.channels.entry(channel) if self.channels is not None else None
            if adapter is not None and entry and entry.get("enabled", True) and peer:
                return channel, peer
        return ("wechat", "") if "wechat" in mine else ("", "")

    # -- stats ------------------------------------------------------------
    def _bump(self, key: str, amount: int = 1) -> None:
        self.stats[key] = self.stats.get(key, 0) + amount

    # -- lifecycle ----------------------------------------------------------
    def scope_lock(self, scope: str | None = None) -> threading.RLock:
        """Per-persona pipeline lock ('main' uses self.pipeline_lock for compatibility)."""
        if scope is None:
            from ai import memory_scope
            scope = memory_scope.current()
        if not scope or scope == "main":
            return self.pipeline_lock
        with self._scope_guard:
            return self._scope_locks.setdefault(scope, threading.RLock())

    def _scope_of_channel(self, channel: str | None) -> str:
        from ai import memory_scope
        try:
            return memory_scope.for_channel(channel or "wechat")
        except Exception:                                   # noqa: BLE001
            return "main"

    def _queue_for_scope(self, scope: str) -> "queue.Queue[Turn]":
        if not scope or scope == "main":
            return self.turn_queue
        with self._scope_guard:
            return self._scope_queues.setdefault(scope, queue.Queue())

    def _ensure_scope_worker(self, scope: str) -> None:
        if not scope or scope == "main" or self._stop.is_set():
            return
        q = self._queue_for_scope(scope)
        with self._scope_guard:
            worker = self._scope_workers.get(scope)
            if worker is not None and worker.is_alive():
                return
            worker = threading.Thread(target=self._worker_loop, args=(q,), name=f"violet-turn-{scope}", daemon=True)
            self._scope_workers[scope] = worker
            worker.start()

    def start_worker(self) -> None:
        self._workers_started = True
        if self.memory_worker is not None:
            self.memory_worker.start()
        if not (self._worker_thread and self._worker_thread.is_alive()):
            self._worker_thread = threading.Thread(target=self._worker_main, name="violet-turn-worker", daemon=True)
            self._worker_thread.start()
        for scope in list(self._scope_queues):
            self._ensure_scope_worker(scope)

    def start_polling(self) -> None:
        if self._poll_thread and self._poll_thread.is_alive():
            return
        self._poll_stop.clear()
        self._poll_thread = threading.Thread(target=self._poll_thread_main, name="violet-poll", daemon=True)
        self._poll_thread.start()

    def stop_polling(self, timeout: float = 5.0) -> None:
        """Phase 10: the WeChat channel switched off in the Control Center (the rest of Violet keeps running)."""
        self._poll_stop.set()
        thread = self._poll_thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    def _polling_stopped(self) -> bool:
        return self._stop.is_set() or self._poll_stop.is_set()

    def start(self, poll: bool = True) -> None:
        try:                                             # 2026-11-02: a channel's chat goes with its own persona
            from ai import memory_scope
            moved = memory_scope.split_channels(self.db)
            if moved:
                logger.info("persona memory split: %s", moved)
        except Exception:
            logger.exception("persona memory split failed; the chat stays where it was")
        self.recover_pending()
        self.start_worker()
        if poll:
            self.start_polling()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._poll_stop.set()
        self._workers_started = False
        for buffer in list(self.buffers.values()):
            buffer.cancel()
        for thread in (self._poll_thread, self._worker_thread, *list(self._scope_workers.values())):
            if thread and thread.is_alive():
                thread.join(timeout=timeout)
        self.media_executor.shutdown(wait=False, cancel_futures=True)
        if self.memory_worker is not None:
            self.memory_worker.stop(timeout=timeout)

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Test helper: wait until no buffered, queued or running turn remains."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.is_busy():
                return True
            time.sleep(0.02)
        return not self.is_busy()

    def wait_memory_idle(self, timeout: float = 30.0) -> bool:
        """Test helper: wait until background memory jobs are processed."""
        return self.memory_worker.wait_idle(timeout) if self.memory_worker else True

    def is_busy(self, scope: str | None = None) -> bool:
        if scope is not None:
            buffers_busy = any(b.has_pending() for (ch, _), b in list(self.buffers.items())
                               if self._scope_of_channel(ch) == scope)
            q = self.turn_queue if scope == "main" else self._scope_queues.get(scope)
            if buffers_busy or (q is not None and q.unfinished_tasks > 0):
                return True
            if scope != "main" and self.turn_queue.unfinished_tasks > 0:
                with self.turn_queue.mutex:
                    return any(self._scope_of_channel(t.channel or "wechat") == scope for t in self.turn_queue.queue)
            return False
        return (any(b.has_pending() for b in list(self.buffers.values()))
                or self.turn_queue.unfinished_tasks > 0
                or any(q.unfinished_tasks > 0 for q in list(self._scope_queues.values())))

    def health(self) -> dict[str, Any]:
        try:
            from ai.mcp import get_health_snapshot
            mcp_health = get_health_snapshot()
        except Exception:
            mcp_health = []
        return {
            "poll_thread_alive": bool(self._poll_thread and self._poll_thread.is_alive()),
            "worker_thread_alive": bool(self._worker_thread and self._worker_thread.is_alive()),
            "last_poll_ok_at": self.last_poll_ok_at,
            "last_poll_error": self.last_poll_error,
            "consecutive_poll_errors": self.consecutive_poll_errors,
            "poll_restarts": self.poll_restarts,
            "queued_turns": self.turn_queue.unfinished_tasks + sum(
                q.unfinished_tasks for q in list(self._scope_queues.values())),
            "buffer_pending": any(b.has_pending() for b in list(self.buffers.values())),
            "stats": dict(self.stats),
            "inbound": self.db.count_inbound_by_status(),
            "outbound": self.db.count_outbound_by_status(),
            "mcp": mcp_health,
            "memory_worker_alive": bool(self.memory_worker and self.memory_worker.is_alive()),
            "memory_jobs": self.db.count_memory_jobs_by_status(),
        }

    # -- polling --------------------------------------------------------------
    def wechat_logged_in(self) -> bool:
        state = getattr(self.client, "state", None)
        return bool(getattr(state, "logged_in", True)) if state is not None else True

    def _poll_thread_main(self) -> None:
        # Supervisor: _poll_loop already handles per-iteration errors; this only
        # catches the unexpected so the thread never silently disappears.
        while not self._polling_stopped():
            try:
                self._poll_loop()
            except Exception:
                self.poll_restarts += 1
                logger.critical("poll loop crashed; restarting in 5s (restart #%d)", self.poll_restarts, exc_info=True)
                self._poll_stop.wait(5)

    def _poll_loop(self) -> None:
        while not self._polling_stopped():
            wait = self.poll_interval
            if not self.wechat_logged_in():
                # phase 10: Violet Core runs before the QR login; polling waits for it instead of logging errors
                self._poll_stop.wait(1.0)
                continue
            try:
                self.poll_once()
                self.consecutive_poll_errors = 0
                self.last_poll_ok_at = time.time()
                self.last_poll_error = None
            except RuntimeError as exc:
                self.consecutive_poll_errors += 1
                self.last_poll_error = str(exc)[:300]
                text = str(exc)
                if "errcode=-14" in text or "session timeout" in text.lower():
                    logger.warning("iLink session timeout; clearing credentials and requesting a new QR login")
                    try:
                        self.client.clear_credentials()
                        self.client.start_login_async(force_refresh=True)
                    except Exception:
                        logger.exception("re-login trigger failed")
                else:
                    logger.error("fetch_messages error: %s", exc)
                wait = min(30.0, 5.0 * self.consecutive_poll_errors)
            except Exception as exc:
                self.consecutive_poll_errors += 1
                self.last_poll_error = f"{exc.__class__.__name__}: {exc}"[:300]
                logger.exception("unexpected polling error, will retry")
                wait = min(30.0, 5.0 * self.consecutive_poll_errors)
            self._poll_stop.wait(wait)          # stop() sets it too

    def poll_once(self) -> int:
        """Fetch one batch, persist every item, then commit the cursor."""
        messages, _ = self.client.fetch_messages(timeout=self.poll_timeout, persist_buf=False)
        handled = 0
        durable = True
        for message in messages:   # all of them: the old [:10] cap silently dropped the rest
            try:
                handled += self.handle_message(message)
            except Exception:
                durable = False
                logger.exception("could not persist an incoming message; cursor will not be committed")
        if durable:
            self.client.commit_sync_buf()
        return handled

    def handle_message(self, message: dict[str, Any]) -> int:
        """Persist and dispatch every item of one WeChat message. Returns new items handled.
        Phase 10: parsed by the WeChat channel (same de-duplication keys), then the common ingest path.

        Violet stage 1: a message whose sender is not the logged-in account is not taken as the owner's words. It is
        handled like a stranger on another channel (placeholder row, listed as a pending contact in the Control
        Center) and never bound automatically; if the admin approves that sender, its messages are the owner's."""
        from ai.channels.wechat_ilink import parse_message, unexpected_sender
        parsed = parse_message(message)
        sender = unexpected_sender(message, getattr(getattr(self.client, "credentials", None), "user_id", None))
        if sender:
            verdict = self.identities.admit(parsed.channel, sender, "owner")
            if verdict != "owner":
                self._bump("wechat_unexpected_sender")
                logger.warning("WeChat message from an account that is not the logged-in one: not processed "
                               "(pending contact in the Control Center)")
                parsed.peer_id = sender
                return self._ingest_stranger(parsed, verdict, pairing=False)
        return self._ingest(parsed)

    # -- phase 10: one ingest path for every channel ------------------------------------------------------------
    def ingest_message(self, message) -> bool:
        """The sink adapters deliver into: True once every part is stored (the adapter may acknowledge it)."""
        try:
            self._ingest(message)
            return True
        except Exception:
            logger.exception("could not store a message from channel %s", getattr(message, "channel", "?"))
            return False

    def _ingest(self, message) -> int:
        """Identity check, one inbox row per part (de-duplicated), then the conversation's buffer. Raises when a
        row could not be written (the message is not durable: the channel must deliver it again)."""
        channel, peer = message.channel, message.peer_id or ""
        if peer:
            policy = self.channels.accept_policy(channel) if self.channels is not None else "owner"
            verdict = self.identities.admit(channel, peer, policy, message.peer_name)
            if verdict != "owner":
                return self._ingest_stranger(message, verdict)
        handled = 0
        from ai.channels.normalize import render_part
        for index, part in enumerate(message.parts):
            key = part.data.get("dedup_key") or f"{message.dedup_key}:{index}"
            item_type = part.data.get("item_type") or (ITEM_IMAGE if part.kind == "image" else ITEM_TEXT)
            content = "[image]" if part.kind == "image" else render_part(part)
            inbound_id = self.db.add_inbound_message(key, message.message_id, index, item_type, content,
                                                     channel=channel, peer_id=peer or None)
            if inbound_id is None:
                self._bump("duplicates_dropped")
                logger.info("duplicate item ignored (channel=%s, message_id=%s, index=%d)", channel,
                            message.message_id, index)
                continue
            handled += 1
            self._bump("items_received")
            try:
                self._dispatch_part(inbound_id, part, content, (channel, peer))
            except Exception as exc:
                self._bump("dispatch_errors")
                logger.exception("dispatch failed for inbound #%s", inbound_id)
                self.db.update_inbound_messages([inbound_id], status="failed", error=f"dispatch: {exc}"[:300])
        return handled

    def _ingest_stranger(self, message, verdict: str, pairing: bool = True) -> int:
        """A peer that is not bound to the owner. Never answered by Violet and never stored as the owner's words: only a
        placeholder row (de-duplicated) -- except a pairing message, which gets a short system answer.
        pairing=False: no pairing codes (WeChat iLink can only send to the logged-in account, so an answer to an
        unexpected sender would reach the owner instead); only the admin can approve such a sender."""
        channel, peer = message.channel, message.peer_id
        text = next((p.text for p in message.parts if p.kind == "text"), "")
        if verdict == "pending" and pairing:
            result = self.identities.try_pairing(channel, peer, text)
            if result is not None:
                inbound_id = self.db.add_inbound_message(f"{message.dedup_key}:0", message.message_id, 0, ITEM_TEXT,
                                                         "[绑定请求，内容没有保存]", status="skipped",
                                                         channel=channel, peer_id=peer)
                if inbound_id is not None:
                    self.db.update_inbound_messages([inbound_id], error=f"pairing: {result}")
                    try:
                        from ai.channels.outbound import fixed_text
                        self.sender_for((channel, peer)).send_messages(fixed_text(PAIRING_REPLIES[result]),
                                                                       origin="system", record_history=False)
                    except Exception:
                        logger.exception("pairing answer on %s failed", channel)
                logger.warning("pairing attempt on %s: %s", channel, result)
                return 0
        inbound_id = self.db.add_inbound_message(f"{message.dedup_key}:0", message.message_id, 0, None,
                                                 "[未绑定的联系人发来消息，内容没有保存]", status="skipped",
                                                 channel=channel, peer_id=peer)
        if inbound_id is not None:
            self.db.update_inbound_messages([inbound_id], error=f"unbound_peer: {verdict}")
            self._bump("strangers_ignored")
            logger.info("message from an unbound %s peer on %s not processed", verdict, channel)
        return 0

    def _user_activity(self, channel: str = "wechat") -> None:
        if self.proactive_scheduler is None:
            return
        from ai import memory_scope
        try:
            with memory_scope.use(memory_scope.for_channel(channel)):     # that persona's proactive clock
                self.proactive_scheduler.on_user_message()
        except Exception:
            logger.exception("proactive_scheduler.on_user_message failed")

    def _typing_on(self, conversation: tuple[str, str]) -> None:
        try:
            self.sender_for(conversation).typing(TYPING_ON)
        except LookupError:
            pass

    def _dispatch_part(self, inbound_id: int, part, content: str, conversation: tuple[str, str]) -> None:
        received_at = self.db.now()
        buffer = self.buffer_for(conversation)
        if part.kind == "image":
            self._user_activity(conversation[0])
            future = self.media_executor.submit(self._describe_image_part, inbound_id, part, conversation)
            buffer.add_media(inbound_id, future, received_at)
            self._typing_on(conversation)
            logger.info("[buffer] +image inbound #%s (%s)", inbound_id, conversation[0])
            return
        if not content.strip():
            self.db.update_inbound_messages([inbound_id], status="skipped", error="empty text")
            return
        # phase 10: voice / file / video / stickers / unknown types arrive as safe text ("[对方发来一段语音…]")
        # instead of being dropped without an answer
        self._user_activity(conversation[0])
        delay = buffer.add_text(inbound_id, content, received_at)
        self._typing_on(conversation)
        logger.info("[buffer] +%s inbound #%s (%s), flush in %.1fs", part.kind, inbound_id, conversation[0], delay)

    def _describe_image_part(self, inbound_id: int, part, conversation: tuple[str, str]) -> str:
        if conversation[0] == "wechat":
            return self._describe_image_item(inbound_id, part.data.get("item") or {})
        adapter = self.adapter_for(conversation[0])
        if adapter is None or not (part.data or {}).get("sticker"):
            return self._describe_image_item(inbound_id, part, download=(adapter.download if adapter else None))
        paths: list[Any] = []

        def download(item):
            path = adapter.download(item)
            paths.append(path)
            return path
        from ai.stickers import STICKER_CHAT_PROMPT
        text = self._describe_image_item(inbound_id, part, download=download, question=STICKER_CHAT_PROMPT)
        line = self._collect_owner_sticker(inbound_id, part, paths[0], text) if paths else text
        emoji = str((part.data or {}).get("emoji") or "").strip()
        if emoji and line.startswith("[对方发来一个表情包"):     # 0.7.46: Telegram says what it means, too
            line = f"{line}（这个表情包代表 {emoji}）"
            self.db.update_inbound_messages([inbound_id], content=line)
        return line

    def _collect_owner_sticker(self, inbound_id: int, part, path, text: str) -> str:
        """0.7.9: a sticker the owner sends goes into her collection (VIOLET_STICKER_AUTO_COLLECT); the chat sees
        that it was a sticker. Never raises."""
        from ai import stickers, trace
        text = text.replace("[用户发来一张图片]", "[用户发来一个表情包]", 1)
        if not stickers.enabled() or not env_bool("VIOLET_STICKER_AUTO_COLLECT", True):
            trace.step("收藏表情包", 来源="你发的", 结果="没收藏", 原因="表情包或“收藏你发的表情包”关着")
            return self._sticker_line(inbound_id, text, None)
        match = re.search(r"图片内容[^：\n]*：(.+)", text)
        description = match.group(1).strip()[:60] if match else None
        try:
            row = stickers.add_file(self.db, path, source="owner", description=description,
                                    file_key=str((part.data or {}).get("file") or "") or None)
        except Exception as exc:                             # noqa: BLE001
            logger.info("owner sticker not collected (inbound #%s): %s", inbound_id, exc)
            trace.step("收藏表情包", 来源="你发的", 结果="没收藏", 原因=str(exc)[:120])
            return self._sticker_line(inbound_id, text, None)
        if not row.get("description"):
            described = stickers.describe(path)
            if described:
                row = stickers.update(self.db, row["id"], description=described) or row
        trace.step("收藏表情包", 来源="你发的", 编号=row["id"], 结果="已收藏",
                   说明=row.get("description") or "没有说明（识图没成功：模型暂时看不到它，之后自动补）")
        return self._sticker_line(inbound_id, text, row["id"])

    def _sticker_line(self, inbound_id: int, text: str, collected: int | None) -> str:
        """2026-11-02 (user: 对话牛头不对马嘴): a sticker is ONE short line -- what it shows (its words matter most),
        then the numbers the tools need -- not three lines of notes around the person's own words."""
        number = re.search(r"图片编号 (\d+)", text)
        match = re.search(r"图片内容[^：\n]*：(.+)", text, re.S)
        if not match:
            return text + (f"（已存进你的收藏，编号 {collected}）" if collected else "")
        what = " ".join(match.group(1).split())
        what = what[:160] + ("…" if len(what) > 160 else "")
        tail = "，".join(x for x in [f"图片编号 {number.group(1)}" if number else "",
                                    f"已收藏为表情包 {collected}" if collected else ""] if x)
        line = f"[对方发来一个表情包：{what}]" + (f"（{tail}）" if tail else "")
        self.db.update_inbound_messages([inbound_id], content=line)
        return line

    def _describe_image_item(self, inbound_id: int, item: Any, download: Callable | None = None,
                             question: str = "") -> str:
        try:
            if download is None and not isinstance(item, dict):
                raise RuntimeError("channel is not available")
            path = download(item) if download is not None else self.client.download_media(item)
        except Exception as exc:
            self._bump("media_download_failures")
            logger.warning("image download failed for inbound #%s: %s", inbound_id, exc)
            self.db.update_inbound_messages([inbound_id], error=f"download_failed: {exc}"[:300])
            return IMAGE_DOWNLOAD_FAILED_TEXT
        from ai.images.chat_tools import intake_inbound_image
        from ai.images.service import images_enabled
        if images_enabled():
            # phase 6: validated, stored media asset + routed vision; the legacy vision is only a fallback
            text = intake_inbound_image(self.db, inbound_id, path, legacy_vision=self.vision, question=question)
            self.db.update_inbound_messages([inbound_id], content=text)
            return text
        try:
            try:
                description = self.vision(path, prompt=question) if question else self.vision(path)
            except TypeError:                                # a vision callable without a prompt
                description = self.vision(path)
        except Exception as exc:
            self._bump("vision_failures")
            logger.warning("vision failed for inbound #%s: %s", inbound_id, exc)
            self.db.update_inbound_messages([inbound_id], error=f"vision_failed: {exc}"[:300])
            return IMAGE_VISION_FAILED_TEXT
        text = f"[用户发来一张图片]\n图片内容：{description}"
        self.db.update_inbound_messages([inbound_id], content=text)
        return text

    # -- direct ingestion (compatibility with main.Eve_Message / Eve_File) ------
    def ingest_text(self, text: str) -> int | None:
        from ai.channels.base import Part
        inbound_id = self.db.add_inbound_message(f"local:{uuid.uuid4().hex}", None, 0, ITEM_TEXT, text, channel="wechat")
        if inbound_id is not None:
            self._dispatch_part(inbound_id, Part("text", text), text, ("wechat", ""))
        return inbound_id

    # -- turn processing -------------------------------------------------------
    def _enqueue_turn(self, turn: Turn) -> None:
        scope = self._scope_of_channel(turn.channel or "wechat")
        if scope == "main" or not self._workers_started:
            self.turn_queue.put(turn)
            return
        self._queue_for_scope(scope).put(turn)
        self._ensure_scope_worker(scope)

    def _worker_main(self) -> None:
        self._worker_loop(self.turn_queue)

    def _coalesce_queued_turn(self, q: "queue.Queue[Turn]", first: Turn) -> Turn:
        """2026-11-28 (v0.7.83): coalesce additional waiting turns in ``q`` for the same (channel, peer)
        into ``first`` without reordering turns belonging to other conversations."""
        conv = (first.channel or "wechat", first.peer_id or "")
        merged: list[Turn] = []
        with q.mutex:
            remaining: list[Turn] = []
            while q.queue:
                item = q.queue.popleft()
                if (item.channel or "wechat", item.peer_id or "") == conv:
                    merged.append(item)
                    q.unfinished_tasks = max(0, q.unfinished_tasks - 1)
                else:
                    remaining.append(item)
            q.queue.extend(remaining)
            if merged:
                if q.unfinished_tasks == 0:
                    q.all_tasks_done.notify_all()
                q.not_full.notify_all()
        if not merged:
            return first
        inbound_ids = list(first.inbound_ids)
        texts = list(first.texts)
        received_at = first.received_at
        origin = first.origin
        for extra in merged:
            inbound_ids.extend(extra.inbound_ids)
            texts.extend(extra.texts)
            if extra.received_at and (not received_at or extra.received_at > received_at):
                received_at = extra.received_at
            if extra.origin == "live":
                origin = "live"
        return Turn(
            inbound_ids=inbound_ids,
            texts=texts,
            received_at=received_at,
            origin=origin,
            turn_id=first.turn_id,
            channel=first.channel,
            peer_id=first.peer_id,
        )

    def _worker_loop(self, q: "queue.Queue[Turn]") -> None:
        while not self._stop.is_set():
            try:
                turn = q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                turn = self._coalesce_queued_turn(q, turn)
                self.process_turn(turn)
            except Exception:
                logger.exception("turn %s crashed the worker iteration", turn.turn_id)
            finally:
                q.task_done()

    def _agent_kwargs(self) -> dict[str, Any]:
        return {
            "chat_agent": self.agents["chat"],
            "memory_agent": self.agents["memory"],
        }

    def process_turn(self, turn: Turn) -> str:
        """Run one turn end to end. Returns the final inbound status. Phase 10.6: the turn id is the correlation id of
        every log line and diagnosis event written while it runs (also while sending)."""
        from ai import memory_scope, test_mode
        from ai.diagnostics import turn_scope
        # 2026-11-02: the whole turn (history, memories, mood, the memory job) in the memory of the channel's persona
        with turn_scope(turn.turn_id), memory_scope.use(memory_scope.for_channel(turn.channel or "wechat")):
            if not test_mode.active():
                return self._process_turn(turn)
            # 2026-10-30: test mode -- the turn's steps are collected and sent after the reply as a diagnosis
            with test_mode.collect() as steps:
                return self._process_turn(turn, test_steps=steps)

    def _process_turn(self, turn: Turn, test_steps: list | None = None) -> str:
        combined = turn.combined
        testing = test_steps is not None                 # test mode: nothing is learned from this turn
        self.db.update_inbound_messages(turn.inbound_ids, status="processing", turn_id=turn.turn_id, increment_attempts=True)
        conversation = (turn.channel or "wechat", turn.peer_id or "")
        from ai import trace
        peer = conversation[1]
        trace.step("收到消息", 渠道=conversation[0], 对方=(peer[:4] + "…" + peer[-3:]) if len(peer) > 10 else peer or None,
                   条数=len(turn.inbound_ids) or None, 内容=trace.text(combined))
        try:
            sender = self.sender_for(conversation)
        except LookupError:
            sender = None                       # the channel was removed while this turn waited
        if sender is not None:
            sender.typing(TYPING_OFF)
            if self._answer_approval(turn, combined, conversation, sender):
                return "done"
        status, error = "done", None
        pipeline: dict[str, Any] | None = None
        try:
            if not testing:
                self._before_pipeline(combined, turn.turn_id)
        except Exception:
            logger.exception("engagement / preference bookkeeping failed for turn %s", turn.turn_id)
        extra = {"defer_memory": True, "turn_id": turn.turn_id} if self.async_memory else {"turn_id": turn.turn_id}
        if turn.inbound_ids:
            extra["turn_key"] = "in:" + "-".join(str(i) for i in sorted(turn.inbound_ids))
        sent_texts: list[str] = []
        report = None
        memory_job = False
        superseded = False
        message_id = None
        from ai.channels.context import channel_scope
        with self.scope_lock():
            try:
                if sender is None:
                    raise LookupError(f"channel {conversation[0]} is not available any more")
                with channel_scope(self.channel_context(conversation[0])):
                    pipeline = self.pipeline_runner(user_message=combined, **self._agent_kwargs(), **extra)
            except Exception as exc:
                logger.exception("pipeline failed for turn %s", turn.turn_id)
                error = f"pipeline: {exc.__class__.__name__}: {exc}"[:500]
            finally:
                # Always persist the user's words once with monotonic created_at, whatever happened above.
                try:
                    message_id = self.db.add_user_message("text", combined, created_at=turn.received_at,
                                                          channel=conversation[0], peer_id=conversation[1],
                                                          monotonic=True)
                    self.db.update_inbound_messages(turn.inbound_ids, stored_message_id=message_id)
                    if pipeline is not None and pipeline.get("tool_notes") and not testing:
                        self.db.set_message_tool_notes(message_id, pipeline["tool_notes"])     # 2026-11-11 (audit A1)
                    try:
                        from ai.images.media import MediaAssetStore
                        MediaAssetStore(self.db).link_message(turn.inbound_ids, message_id)
                    except Exception:
                        logger.exception("could not link images of turn %s", turn.turn_id)
                except Exception:
                    logger.exception("could not store user message for turn %s", turn.turn_id)

            if pipeline is not None and pipeline.get("errors"):
                error = "; ".join(f"{k}: {v}" for k, v in pipeline["errors"].items())[:500]

            chat_dict = (pipeline or {}).get("chat") or {}
            chat_failed = bool(pipeline is None or pipeline.get("chat_failed") or chat_dict.get("failed"))
            if sender is None:
                status = "failed"
                self._bump("turns_failed")
            elif pipeline is not None and not chat_failed and self._superseded(turn, conversation,
                                                                               pipeline):
                # 2026-11-02 (user: 牛头不对马嘴): new words came while she was writing -- this answer to the older
                # ones is not sent; the next turn answers everything (these words are in its history already)
                superseded = True
                self._bump("replies_superseded")
                trace.step("回复作废", 原因="她写回复的时候你又发了新消息，合在下一轮一起回")
            elif chat_failed:
                status = "failed"
                self._bump("turns_failed")
                if not error:
                    finish_reason = chat_dict.get("finish_reason")
                    error = str(chat_dict.get("error") or (
                        f"empty model response (finish_reason={finish_reason})" if finish_reason else "chat failed"
                    ))[:500]
                report, sent_texts, error = self._send_fallback(sender, turn, error)
            else:
                # phase 10: the reply is built in ONE place from the Chat agent's final content (outbound contract)
                from ai.channels.outbound import build_reply
                envelope = build_reply(pipeline, turn_key=extra.get("turn_key") or turn.turn_id)
                if envelope.should_send:
                    report = sender.send_messages(envelope.send_list(), origin="reply", turn_id=turn.turn_id,
                                                  interrupted=self._interrupt_check(turn, conversation))
                    sent_texts = [m["content"] for m in report.sent]
                    if report.interrupted:
                        self._bump("replies_interrupted")
                        trace.step("回复停下", 原因="她一条条发的时候你又发了新消息，剩下的没发，下一轮一起回",
                                   没发=len([m for m in report.skipped if m.get("error") == "interrupted"]))
                    if report.blocked:
                        # internal content in the reply: nothing of it went out; the person gets the fallback line
                        status = "failed"
                        self._bump("turns_reply_blocked")
                        error = f"reply blocked: {report.blocked}"
                        report, sent_texts, error = self._send_fallback(sender, turn, error)
                    elif report.failed or report.cancelled:
                        status = "failed"
                        self._bump("turns_send_failed")
                        error = f"send: {report.failed[0]['error'] if report.failed else 'cancelled'}"[:500]
                elif not envelope.declined:
                    status = "failed"
                    self._bump("turns_failed")
                    if not error:
                        finish_reason = chat_dict.get("finish_reason")
                        error = str(chat_dict.get("error") or (
                            f"empty model response (finish_reason={finish_reason})" if finish_reason else "empty reply"
                        ))[:500]
                    report, sent_texts, error = self._send_fallback(sender, turn, error)

            # 2026-11-28 (v0.7.83): defer memory_worker.enqueue() until AFTER _superseded() check so
            # superseded turns never enqueue orphan assistant_reply=None memory jobs; fold their text into
            # the next non-superseded turn's memory job instead.
            stashed = self.__dict__.setdefault("_superseded_texts", {})
            if superseded:
                if combined and not testing:
                    stashed.setdefault(conversation, []).append(combined)
                if self.memory_worker is not None and not testing:
                    from ai import pipeline_state as _ps
                    _ps.turn_node(turn.turn_id, "Memory", "skipped", note="本轮被新消息合并，下一轮一并整理记忆")
            else:
                prior_texts = stashed.pop(conversation, [])
                mem_user_text = "\n".join([*prior_texts, combined]) if prior_texts else combined
                from ai.memory_model import nothing_to_remember
                empty = nothing_to_remember(mem_user_text)  # 2026-11-02: a sticker / "哈哈" alone: nothing to keep
                if empty and self.memory_worker is not None and not testing:
                    from ai import pipeline_state as _ps
                    _ps.turn_node(turn.turn_id, "Memory", "skipped", note="这一轮只有表情、拍一拍或语气词，没有要记的")
                if self.memory_worker is not None and not testing and not empty:
                    try:
                        memory_job = self.memory_worker.enqueue(turn.turn_id, mem_user_text, message_id) is not None
                    except Exception:
                        logger.exception("could not queue memory job for turn %s", turn.turn_id)
        self.db.update_inbound_messages(turn.inbound_ids, status=status, error=error)
        trace.step("这一轮结束", 结果=status, 错误=error, 回复=trace.text("\n".join(sent_texts)) if sent_texts else "没有发出回复",
                   记忆整理="已排队" if memory_job else None)
        if testing and sender is not None:
            self._send_test_diagnosis(sender, turn, test_steps, report, status, error, pipeline)
        if pipeline is not None and sent_texts and not testing:
            try:
                self.tracker.note_eve_reply("\n".join(sent_texts), pipeline.get("recalled_memories") or [],
                                            pipeline.get("user_raised_memory_ids") or [])
            except Exception:
                logger.exception("could not record Violet follow-up topics")
            try:
                from ai.chat import note_life_mentions
                shown = [m.get("life_event_id") for m in getattr(report, "sent", []) if m.get("life_event_id")]
                note_life_mentions("\n".join(sent_texts), turn.combined, skip_event_ids=shown)
            except Exception:
                logger.exception("could not record Violet life mentions")
            try:
                from ai.chat import note_web_mentions
                note_web_mentions("\n".join(sent_texts), (pipeline.get("chat") or {}).get("web_finding_ids"))
            except Exception:
                logger.exception("could not record web finding mentions")
        if memory_job:
            # The reply (whatever was actually delivered) is known now.
            self.memory_worker.mark_ready(turn.turn_id, "\n".join(sent_texts) or None)
        self._bump("turns_processed")
        return status

    MUTATING_TOOLS = frozenset({
        "set_reminder",
        "cancel_reminder",
        "create_image",
        "edit_image",
        "save_sticker",
        "qq_recall",
        "qq_like",
        "remember_meme",
    })
    READ_ONLY_TOOLS = frozenset({
        "query_memory",
        "find_stickers",
        "web_search",
        "fetch_url",
        "look_up_meme",
        "note_feeling",
        "look_at_image",
    })

    @classmethod
    def _is_mutating_tool(cls, name: str, mcp_permissions: dict[str, str]) -> bool:
        if not name:
            return True                               # unnamed synthetic tool message: fail-safe, do not drop
        if name in cls.MUTATING_TOOLS:
            return True
        if name in cls.READ_ONLY_TOOLS:
            return False
        if "__" in name:
            perm = mcp_permissions.get(name)
            if perm is not None:
                return perm != "read"
            if name.startswith(("violet-web__", "violet-schedule__")):
                return False
            server_name, _, orig = name.partition("__")
            try:
                from ai.mcp import classify_tool_permission
                classified = classify_tool_permission(
                    {"name": server_name, "transport": "streamable_http"},
                    orig,
                    server_name=server_name,
                )
                return classified != "read"
            except Exception:                         # noqa: BLE001
                return True
        return True

    @classmethod
    def _has_side_effect_tools(cls, pipeline: dict[str, Any]) -> bool:
        if pipeline.get("actions"):
            return True
        chat = pipeline.get("chat") or {}
        if chat.get("image_asset_ids"):
            return True
        mcp_permissions = {
            **(pipeline.get("mcp_permissions") or {}),
            **(chat.get("mcp_permissions") or {}),
        }
        messages = chat.get("messages") or []
        call_id_to_name: dict[str, str] = {}
        for m in messages:
            if isinstance(m, dict) and m.get("role") == "assistant":
                for tc in m.get("tool_calls") or []:
                    if isinstance(tc, dict):
                        cid = tc.get("id")
                        fn_name = ((tc.get("function") or {}).get("name") or "").strip()
                        if cid and fn_name:
                            call_id_to_name[str(cid)] = fn_name
        seen_names: list[str] = []
        for n in chat.get("tools_called") or []:
            if isinstance(n, str) and n:
                seen_names.append(n)
        for m in messages:
            if isinstance(m, dict) and m.get("role") == "tool":
                name = str(m.get("name") or call_id_to_name.get(str(m.get("tool_call_id") or ""), "") or "").strip()
                seen_names.append(name)
        return any(cls._is_mutating_tool(n, mcp_permissions) for n in seen_names)

    def _superseded(self, turn: Turn, conversation: tuple[str, str], pipeline: dict[str, Any]) -> bool:
        """New messages of the same conversation are waiting (in the debounce buffer or the queue) and this reply did
        nothing side-effecting: drop it and let the next turn answer both. Never twice in a row (someone who keeps
        typing still gets an answer), never after a side-effecting tool did something (reminder, image, write MCP)."""
        dropped = self.__dict__.setdefault("_superseded_once", {})
        if not env_bool("VIOLET_REPLY_RECHECK", True) or turn.origin != "live":
            return False
        if dropped.pop(conversation, False):
            return False
        if self._has_side_effect_tools(pipeline):
            return False
        newer = self._has_newer(conversation)
        if newer:
            dropped[conversation] = True
        return newer

    def _has_newer(self, conversation: tuple[str, str]) -> bool:
        """New messages of this conversation wait in the debounce buffer or the turn queue."""
        buffer = self.buffers.get(conversation) if conversation != ("wechat", "") else self.buffer
        scope = self._scope_of_channel(conversation[0])
        queues = [self.turn_queue]
        if scope != "main" and scope in self._scope_queues:
            queues.append(self._scope_queues[scope])
        queued = False
        for q in queues:
            with q.mutex:
                if any((t.channel or "wechat", t.peer_id or "") == conversation for t in q.queue):
                    queued = True
                    break
        return queued or (buffer is not None and buffer.has_pending())

    def _interrupt_check(self, turn: Turn, conversation: tuple[str, str]):
        """2026-11-09: while she sends a reply line by line, the owner's new words stop the rest (VIOLET_REPLY_INTERRUPT,
        on by default). Live turns only; the next turn answers both, with her lines that went out in its history."""
        if not env_bool("VIOLET_REPLY_INTERRUPT", True) or turn.origin != "live":
            return None
        return lambda: self._has_newer(conversation)

    def _before_pipeline(self, text: str, turn_id: str) -> None:
        """Topic tracking, implicit follow-up preference, and onboarding state for this user turn."""
        last_eve = self.db.get_recent_messages(limit=1)
        violet_asked = bool(last_eve) and last_eve[-1]["role"] == "assistant" and \
            (last_eve[-1].get("content") or "").rstrip().endswith(("?", "？"))
        result = self.tracker.evaluate(text)
        category = result["category"]
        if violet_asked and category != "neutral":
            self.profile.preferences.observe("follow_up_questions", "ok" if category == "engaged" else "less",
                                             "engagement", turn_id)
        self.onboarding.note_user_turn(text)

    def _answer_approval(self, turn: Turn, combined: str, conversation: tuple[str, str], sender: "MessageSender") -> bool:
        """2026-10-30 (ai/permissions.py): "同意 3" / "不同意 3" from the owner answers an approval -- carried out
        here, the outcome is the reply (2026-10-30: in her voice, VIOLET_NOTICE_VOICE; no pipeline). False: not such a
        message (or no such approval)."""
        from ai import permissions
        command = permissions.owner_command(combined)
        if command is None:
            return False
        approve, number = command
        if not self.db.fetch_one("SELECT 1 FROM approvals WHERE id = ?", (number,)):
            return False                                  # "好 3" that is not about an approval: normal chat
        try:
            outcome = permissions.decide(self.db, number, approve)["result"]
        except ValueError as exc:
            outcome = str(exc)
        try:
            self.db.add_user_message("text", combined, created_at=turn.received_at, channel=conversation[0],
                                     peer_id=conversation[1], monotonic=True)
            sender.send_messages(self.voiced(outcome), origin="reply", turn_id=turn.turn_id)
        except Exception:
            logger.exception("approval answer of turn %s not sent", turn.turn_id)
        self.db.update_inbound_messages(turn.inbound_ids, status="done")
        self._bump("turns_processed")
        return True

    def _send_test_diagnosis(self, sender: "MessageSender", turn: Turn, steps: list, report, status: str,
                             error: str | None, pipeline: dict[str, Any] | None) -> None:
        """Test mode: after the reply, one message with what the code saw this turn (ai/test_mode.py). It is not
        kept in the chat history, so the next turn of the test does not read it as part of the conversation."""
        from ai import test_mode
        from ai.channels.outbound import fixed_text
        extra = []
        if report is not None:
            kinds: dict[str, int] = {}
            for m in report.sent:
                kinds[str(m.get("type") or "text")] = kinds.get(str(m.get("type") or "text"), 0) + 1
            names = {"text": "文字", "image": "图片", "sticker": "表情包"}
            if kinds:
                extra.append("- 发出：" + "，".join(f"{names.get(k, k)} {n} 条" for k, n in kinds.items()))
            for m in [*report.skipped, *report.failed]:
                kind = names.get(str(m.get("type") or "text"), m.get("type"))
                what = f"表情包 {m.get('sticker_id')}" if m.get("type") == "sticker" else kind
                extra.append(f"- 没发出：{what}（{m.get('error') or '跳过'}）")
        if status != "done" or error:
            extra.append(f"- 这一轮：{status}" + (f"（{error}）" if error else ""))
        try:
            from ai import usage
            u = usage.turn(self.db, turn.turn_id)
            if u["calls"]:
                extra.append(f"- 用量：{u['calls']} 次模型调用（{'、'.join(u['sources'])}），输入 {u['prompt']} token"
                             f"（命中缓存 {u['cached']}），输出 {u['completion']} token")
        except Exception:                                # noqa: BLE001
            pass
        try:
            text = test_mode.diagnosis(steps, extra, db=self.db)
            sender.send_messages(fixed_text(text), origin="test_diagnosis", turn_id=turn.turn_id, record_history=False)
        except Exception:
            logger.exception("test mode diagnosis not sent for turn %s", turn.turn_id)

    FALLBACK_QUIET_HOURS = 2.0

    def _fallback_just_said(self) -> bool:
        """2026-11-13 (the relay's model channel was down for 45 minutes during a virtual test): every message of the
        owner got "我这边刚刚卡了一下……" back, a dozen times in a row. Said once is enough: while the last message she
        sent is still that line (nothing real went out since) and it is recent, she stays quiet."""
        try:
            row = self.db.fetch_one("SELECT origin, created_at FROM outbound_messages WHERE status = 'sent' "
                                    "ORDER BY id DESC LIMIT 1")
            if not row or row["origin"] != "fallback":
                return False
            from datetime import timedelta
            from ai.memory_model import parse_time
            return parse_time(self.db.now()) - parse_time(row["created_at"]) < timedelta(hours=self.FALLBACK_QUIET_HOURS)
        except Exception:                                    # noqa: BLE001 -- unsure: say it
            logger.debug("last fallback unknown", exc_info=True)
            return False

    def _send_fallback(self, sender: "MessageSender", turn: Turn, error: str | None):
        fallback = env_str("VIOLET_FALLBACK_REPLY", DEFAULT_FALLBACK_REPLY)
        if not fallback:
            return None, [], error
        if self._fallback_just_said():
            logger.warning("turn %s failed again; the fallback line was just sent, not repeating it", turn.turn_id)
            return None, [], f"{error or ''}; fallback not repeated"[:500]
        from ai.channels.outbound import fixed_text
        report = sender.send_messages(fixed_text(fallback), origin="fallback", turn_id=turn.turn_id)
        if report.failed:
            error = f"{error or ''}; fallback send failed: {report.failed[0]['error']}"[:500]
        return report, [m["content"] for m in report.sent], error

    # -- proactive sending (called by ProactiveScheduler) ---------------------
    def _proactive_sender(self) -> "MessageSender":
        conversation = self.proactive_conversation()
        if not conversation[0]:
            raise LookupError("这个人设没有可以发消息的渠道")
        try:
            return self.sender_for(conversation)
        except LookupError:
            from ai import memory_scope
            if "wechat" not in memory_scope.channels_of(memory_scope.current()):
                raise
            return self.sender

    def send_proactive(self, messages: list[dict[str, Any]], proactive_event_id: int | None = None) -> dict[str, Any]:
        report = self._proactive_sender().send_messages(messages, origin="proactive", proactive_event_id=proactive_event_id)
        return report.to_dict()

    def voiced(self, note: str, must_say: list[str] | None = None) -> list[dict[str, Any]]:
        """2026-10-30: a notice of the code (an approval's outcome / request) as sealed messages in her own voice
        (ai.chat.run_notice_pipeline; the plain note when that fails)."""
        from ai.chat import run_notice_pipeline
        chat_agent = (getattr(self, "agents", None) or {}).get("chat")
        return run_notice_pipeline(note, chat_agent, must_say)["messages"]

    def say_notice(self, note: str) -> bool:
        """What ai/permissions.py tells the owner: in her voice, kept in the chat history (she said it)."""
        import re as _re
        must = _re.findall(r"(?:不同意|同意)\s*\d+", note)
        report = self._proactive_sender().send_messages(self.voiced(note, must), origin="system")
        return report.ok

    def send_system_text(self, text: str) -> bool:
        """System notices (e.g. startup banner): sent, logged in outbox, not added to chat history."""
        from ai.channels.outbound import fixed_text
        report = self._proactive_sender().send_messages(fixed_text(text), origin="system",
                                                        record_history=False)
        return report.ok

    def proactive_channel_context(self):
        """The channel a proactive message being written now will go to (prompt wording, channel note); None when the
        persona in effect has no channel (the scheduler then skips it)."""
        channel = self.proactive_conversation()[0]
        return self.channel_context(channel) if channel else None

    # -- crash recovery ----------------------------------------------------------
    def recover_pending(self) -> int:
        """Re-queue fresh items left in received/processing state by a previous crash.

        Also recovers interrupted background memory jobs.

        Items older than VIOLET_RECOVERY_MAX_AGE_SECONDS, or whose user message was
        already stored (the crash happened mid-reply), are not answered again;
        they are marked expired and their text is kept in the chat history.
        """
        from ai import memory_scope
        for scope in memory_scope.all_scopes():               # 2026-11-02: every persona's outbox
            try:
                from ai.reconcile import reconcile_interrupted
                with memory_scope.run_as(scope):
                    reconcile_interrupted(self.db, self.started_at)
            except Exception:
                logger.exception("startup reconciliation failed (%s)", scope)
        if self.memory_worker is not None:
            self.memory_worker.recover()
        try:
            imported = self.profile.facts.import_legacy_core_memories()
            if imported:
                logger.info("imported %d legacy core memories as unconfirmed profile candidates", imported)
        except Exception:
            logger.exception("legacy core memory import failed")
        rows = self.db.list_inbound_messages(statuses=["received", "processing"], limit=1000)
        if not rows:
            return 0
        now = datetime.fromisoformat(self.db.now())
        recover: list[dict[str, Any]] = []
        expire: list[dict[str, Any]] = []

        def answerable(row: dict[str, Any]) -> bool:
            # text, an image, or (phase 10) a voice / file / sticker row already rendered as safe text
            return row["item_type"] == ITEM_IMAGE or (row["item_type"] is not None and bool(row.get("content")))

        def text_of(row: dict[str, Any]) -> str:
            return self._recovered_image_text(row) if row["item_type"] == ITEM_IMAGE else row["content"]

        for row in rows:
            try:
                age = (now - datetime.fromisoformat(row["received_at"])).total_seconds()
            except (TypeError, ValueError):
                age = float("inf")
            if answerable(row) and row.get("stored_message_id") is None and age <= self.recovery_max_age:
                recover.append(row)
            else:
                expire.append(row)

        for row in expire:
            if answerable(row) and row.get("stored_message_id") is None and row.get("content"):
                with memory_scope.use(memory_scope.for_channel(row.get("channel") or "wechat")):
                    message_id = self.db.add_user_message("text", text_of(row), created_at=row["received_at"],
                                                          channel=row.get("channel") or "wechat",
                                                          peer_id=row.get("peer_id"))
                self.db.update_inbound_messages([row["id"]], stored_message_id=message_id)
        if expire:
            self.db.update_inbound_messages([r["id"] for r in expire], status="expired",
                                            error="not answered: left over from a previous run")
            logger.warning("recovery: %d stale inbound item(s) marked expired", len(expire))

        conversations: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in recover:
            conversations.setdefault((row.get("channel") or "wechat", row.get("peer_id") or ""), []).append(row)
        for (channel, peer), group in conversations.items():
            turn = Turn([r["id"] for r in group], [text_of(r) for r in group], received_at=group[-1]["received_at"],
                        origin="recovered", channel=channel, peer_id=peer)
            self._enqueue_turn(turn)
            logger.warning("recovery: re-queued %d unanswered item(s) of %s as turn %s", len(group), channel,
                           turn.turn_id)
        self._bump("recovered_items", len(recover))
        return len(recover)

    @staticmethod
    def _recovered_image_text(row: dict[str, Any]) -> str:
        content = row.get("content") or ""
        return content if content.startswith("[用户发来一张图片]") else IMAGE_INTERRUPTED_TEXT
