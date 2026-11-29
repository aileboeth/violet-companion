"""Outbox message sender with typing simulation, retries, and media dispatch."""

from __future__ import annotations

import json
import logging
import random
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import requests

from ai.settings import env_bool, env_float, env_int

logger = logging.getLogger("violet.runtime")
TYPING_ON, TYPING_OFF = 1, 2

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


