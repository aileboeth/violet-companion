"""Debounce turn buffer for incoming chat messages."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Callable

logger = logging.getLogger("violet.runtime")
IMAGE_VISION_FAILED_TEXT = "[用户发来一张图片，但暂时没能看清图片内容]"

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


