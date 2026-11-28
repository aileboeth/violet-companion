"""Utilities for turning ChatAgent plain text into sendable messages."""

from __future__ import annotations

import re
from typing import Any

# ChatAgent may answer with only this token to say "nothing worth sending now"
# (used by proactive generation; harmless elsewhere).
NO_REPLY_TOKEN = "[NO_REPLY]"
# Phase 6: an image produced by an image tool in this turn, placed on its own line.
IMAGE_MARKER_RE = re.compile(r"\[\[图片[:：]\s*(\d+)\]\]")
# 0.7.9: a sticker of her collection (ai/stickers.py); the outbox looks the number up, nothing else is trusted
STICKER_MARKER_RE = re.compile(r"\[\[表情[:：]\s*(\d+)\]\]")
MEDIA_MARKER_RE = re.compile(r"\[\[(图片|表情)[:：]\s*(\d+)\]\]")
MARKDOWN_EMPHASIS_RE = re.compile(r"(\*\*|__)(\S(?:.*?\S)?)\1")


def image_marker(asset_id: int) -> str:
    return f"[[图片:{int(asset_id)}]]"


def strip_stray_brackets(line: str) -> str:
    """Drop 【 / 】 that do not enclose anything on this line.

    Phase 8.9.2: the model sometimes ends a reply with a bare "】【" (8.9.1 real E5 step 8 "…听听看】【。", 32-round
    report 20261013-073654 round 19 "…烦人精是我】【。") -- the brackets of Violet's own context notes leaking into her
    words. A real pair with something inside ("【通知】") is kept; only unmatched or empty brackets go."""
    if "【" not in line and "】" not in line:
        return line
    keep = [True] * len(line)
    opened: list[int] = []
    for i, ch in enumerate(line):
        if ch == "【":
            opened.append(i)
        elif ch == "】":
            if opened and line[opened[-1] + 1:i].strip():
                opened.pop()
            else:
                keep[i] = False
                if opened:                                   # an empty pair "【】": both go
                    keep[opened.pop()] = False
    for i in opened:                                         # never closed
        keep[i] = False
    return "".join(ch for ch, k in zip(line, keep) if k).strip()


VOICE_TAG_RE = re.compile(r"<voice>(.*?)</voice>", re.S | re.I)
VOICE_LINE = "[[语音]]"                                     # a line to be said (ai/voice.py), not written
STICKER_TAG_RE = re.compile(r"<sticker[:：]\s*([^>\s]{1,12})\s*>", re.I)


def expand_markup(text: str, sticker_for_label=None) -> str:
    """2026-10-31: the markup of prompts written for other bots (the Aurabot persona, persona/templates/dafeiyu.json):
    "|||" = a new message, <voice>…</voice> = a line starting with VOICE_LINE (a voice message), <sticker:开心> = a sticker of
    her collection that fits the label ([[表情:N]]), dropped when none fits."""
    text = VOICE_TAG_RE.sub(lambda m: "\n" + VOICE_LINE + " ".join(m.group(1).split()) + "\n", text or "")

    def sticker(m: re.Match) -> str:
        number = None
        if sticker_for_label is not None:
            try:
                number = sticker_for_label(m.group(1))
            except Exception:                                # noqa: BLE001 -- a sticker is never worth an error
                number = None
        return f"\n[[表情:{number}]]\n" if number else ""
    text = STICKER_TAG_RE.sub(sticker, text)
    return text.replace("|||", "\n")


def _owner_sticker_for_label(label: str):
    from ai import stickers
    from ai.chat import violetdb
    row = stickers.by_label(violetdb, label)
    return row["id"] if row else None


# 2026-11-10 (user's QQ screenshot; outbound row 13:03:54 of type text "[表情包：角色眯眼微笑着…]", two minutes after two
# real stickers): what she sent is kept in the chat as a record label -- "[表情包：说明]" (MessageSender, the social
# engine), "[图片：说明]", "[语音] 说的话" -- and since 0.7.63 those are her own past turns, so the model wrote the label
# itself and the description went out as words. A label is never words to send: a sticker label becomes the sticker
# it means ([[表情:N]]; dropped when none is alike), a picture label is dropped (a picture is not sent by naming it),
# "[语音]" at the start of a line makes it a line to be said. The real markers ([[表情:N]] / [[图片:N]] / [[语音]])
# are never touched.
STICKER_LABEL_RE = re.compile(r"(?<!\[)\[(?:一个)?表情包?(?:[:：]\s*([^\[\]\n]*))?\](?!\])")
PICTURE_LABEL_RE = re.compile(r"(?<!\[)\[(?:图片|照片)(?:[:：][^\[\]\n]*)?\](?!\])")
VOICE_LABEL_RE = re.compile(r"^[ \t]*\[语音\](?!\])[ \t]*", re.M)


def _owner_sticker_for_description(text: str, exact: bool = False):
    from ai import stickers
    from ai.chat import violetdb
    row = stickers.by_description(violetdb, text, exact=exact)
    return row["id"] if row else None


def replace_record_labels(text: str, sticker_for_description=_owner_sticker_for_description) -> str:
    """Her reply with the record labels she copied turned into what they mean (see above)."""
    found: list[str] = []

    def sticker(m: re.Match) -> str:
        number = None
        what = (m.group(1) or "").strip()
        if what.isdigit():                                   # "[表情:12]": the marker with one bracket
            found.append(f"表情包→{what}")
            return f"\n[[表情:{what}]]\n"
        if sticker_for_description is not None and what:
            try:
                number = sticker_for_description(what)
            except Exception:                                # noqa: BLE001 -- a sticker is never worth an error
                number = None
        found.append(f"表情包→{number or '没有对得上的，去掉'}")
        return f"\n[[表情:{number}]]\n" if number else ""
    out = STICKER_LABEL_RE.sub(sticker, text or "")
    out, pictures = PICTURE_LABEL_RE.subn("", out)
    out, voices = VOICE_LABEL_RE.subn(VOICE_LINE, out)
    found += ["图片标签→去掉"] * pictures + ["语音标签→念出来"] * voices
    if found:
        try:
            from ai import trace
            trace.step("回复里抄了记录标签", 处理="；".join(found))
        except Exception:                                    # noqa: BLE001
            pass
    return out


def labels_as_markup(text: str, sticker_for_description=None) -> str:
    """One of her past turns as the model should read it (0.7.63 layout): a sticker she sent is shown as the marker
    that sends it ([[表情:N]], the sticker with exactly that description) instead of a "[表情包：…]" line to copy;
    one that is gone or switched off is left out."""
    if not text or "表情" not in text:
        return text
    lookup = sticker_for_description or (lambda what: _owner_sticker_for_description(what, exact=True))

    def sticker(m: re.Match) -> str:
        number = None
        what = (m.group(1) or "").strip()
        if what:
            try:
                number = lookup(what)
            except Exception:                                # noqa: BLE001
                number = None
        return f"\n[[表情:{number}]]\n" if number else "\n"
    out = STICKER_LABEL_RE.sub(sticker, text)
    return "\n".join(line.strip() for line in out.splitlines() if line.strip())


def normalize_chat_output(raw_content: str, sticker_for_label=_owner_sticker_for_label,
                          sticker_for_description=_owner_sticker_for_description) -> dict[str, Any]:
    """ChatAgent now emits plain text; each non-empty line is one message."""
    text = (raw_content or "").strip()
    if not text:
        return {"should_send": False, "messages": []}
    if "|||" in text or "<voice" in text.lower() or "<sticker" in text.lower():
        text = expand_markup(text, sticker_for_label).strip()
    if "[" in text:
        text = replace_record_labels(text, sticker_for_description).strip()

    text = re.sub(r"^```(?:text)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text).strip()
    # Phase 8.9: WeChat shows Markdown emphasis as literal stars ("**注意休息，别太累啦**" in a real run)
    text = MARKDOWN_EMPHASIS_RE.sub(r"\2", text)
    lines = [strip_stray_brackets(line.strip()) for line in text.splitlines() if line.strip()]
    lines = [line for line in lines if line and line.upper() != NO_REPLY_TOKEN]
    if not lines:
        return {"should_send": False, "messages": [], "declined": NO_REPLY_TOKEN in text.upper()}

    messages = []
    stickers = 0
    for line in lines:
        pos = 0
        for match in MEDIA_MARKER_RE.finditer(line):
            before = line[pos:match.start()].strip()
            if before:
                messages.append({"type": "text", "content": before, "media_id": None})
            if match.group(1) == "图片":
                messages.append({"type": "image", "asset_id": int(match.group(2)), "content": None, "media_id": None})
            elif stickers < 1:                               # one sticker per reply
                messages.append({"type": "sticker", "sticker_id": int(match.group(2)), "content": None,
                                 "media_id": None})
                stickers += 1
            pos = match.end()
        rest = line[pos:].strip()
        if rest.startswith(VOICE_LINE):                      # 2026-10-31: said, not written (MessageSender)
            spoken = rest[len(VOICE_LINE):].strip()
            if spoken:
                messages.append({"type": "voice", "content": spoken, "media_id": None})
        elif rest:
            messages.append({"type": "text", "content": rest, "media_id": None})
    messages = said_once(messages)
    messages = dedup_adjacent_lines(messages)
    if not messages:
        return {"should_send": False, "messages": []}
    return {"should_send": True, "messages": cap_messages(messages, reply_limit())}


def _bigrams(text: str) -> set[str]:
    text = re.sub(r"[^\w]", "", text or "")
    return {text[i:i + 2] for i in range(len(text) - 1)}


_EVAL_FILLER_RE = re.compile(
    r"^(?:那|这样|倒|其实|确实|真的|本来|也|还|都|就){0,4}"
    r"(?:挺好的?|蛮好的?|很好的?|不错的?|也好|挺不错|也还好|还好|挺舒服的?)[呀啊呢吧啦嘛哦~～.。！!]*$"
)
_EVAL_SUFFIX_RE = re.compile(
    r"(?:也好|挺好的?|蛮好的?|很好的?|不错的?|也还好|挺不错)[呀啊呢吧啦嘛哦~～.。！!]*$"
)


def dedup_adjacent_lines(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """2026-11-28 (v0.7.83): conservatively drop consecutive redundant text lines (e.g., exact duplicates,
    near-identical rephrased short lines, or trailing evaluative-filler echoes like "刚醒也好" + "倒也挺好的"
    produced by partial consistency rewrites) without harming legitimate short 2-line replies."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if out and out[-1].get("type") == "text" and m.get("type") == "text":
            prev_text = (out[-1].get("content") or "").strip()
            curr_text = (m.get("content") or "").strip()
            na = re.sub(r"[^\w]", "", prev_text)
            nb = re.sub(r"[^\w]", "", curr_text)
            if na and nb:
                if na == nb and len(na) >= 3:
                    continue
                if len(na) >= 4 and len(nb) >= 4:
                    ga, gb = _bigrams(prev_text), _bigrams(curr_text)
                    if ga and gb:
                        shared = len(ga & gb)
                        if shared / min(len(ga), len(gb)) >= 0.75 and shared / max(len(ga), len(gb)) >= 0.65:
                            continue
                if len(nb) <= 8 and _EVAL_FILLER_RE.match(curr_text) and _EVAL_SUFFIX_RE.search(prev_text):
                    continue
        out.append(m)
    return out


def said_once(messages: list[dict[str, Any]], overlap: float = 0.4) -> list[dict[str, Any]]:
    """2026-11-12 (virtual test, AI persona: a text "鸡腿饭好，批准了。去排队吧，别急着回我…" then two voice messages saying
    the same): a voice message is the thing said; a text line of the same reply that the voice already says (most of
    its character pairs are in the voice) is not sent again. Measured on that reply: the repeated line 0.48, the others
    under 0.1."""
    spoken = set().union(*(_bigrams(m["content"]) for m in messages if m.get("type") == "voice")) \
        if any(m.get("type") == "voice" for m in messages) else set()
    if not spoken:
        return messages
    out = []
    for m in messages:
        if m.get("type") == "text":
            own = _bigrams(m["content"])
            if own and len(own & spoken) / len(own) >= overlap:
                continue
        out.append(m)
    return out


def reply_limit() -> int:
    """2026-11-03 (user: 可自由配置每次回答发送的消息条数上限): VIOLET_REPLY_MAX_MESSAGES, 0 = no limit."""
    from ai.settings import env_int
    return max(0, env_int("VIOLET_REPLY_MAX_MESSAGES", 0))


def cap_messages(messages: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """At most `limit` text / voice messages (images and the sticker do not count). The lines over the limit are not
    dropped: they are joined into the last allowed text message, so nothing she said is lost."""
    if limit <= 0:
        return messages
    out: list[dict[str, Any]] = []
    spoken = 0
    last: int | None = None                                 # the last allowed text / voice message
    for msg in messages:
        if msg.get("type") not in ("text", "voice"):
            out.append(msg)
            continue
        if spoken < limit:
            out.append(msg)
            spoken += 1
            last = len(out) - 1
            continue
        joined = out[last]                                  # over the limit: goes into the last allowed one
        out[last] = {**joined, "content": f"{joined['content']}\n{msg['content']}"}
    return out


def attach_images(payload: dict[str, Any], allowed_asset_ids: list[int], turn_key: str | None = None) -> dict[str, Any]:
    """Keep only images produced in this turn; images the reply forgot to place go at the end, once.

    Every kept image carries the turn key; the outbox sends it only if the image belongs to a
    succeeded image task of exactly that turn (MessageSender._authorize_image). Without a turn
    key, no image survives.
    """
    allowed = [int(a) for a in allowed_asset_ids or []] if turn_key else []
    messages, placed = [], set()
    for msg in payload.get("messages") or []:
        if msg.get("type") == "image":
            if msg.get("asset_id") not in allowed or msg["asset_id"] in placed:
                continue
            placed.add(msg["asset_id"])
            msg = {**msg, "turn_key": turn_key}
        messages.append(msg)
    for asset_id in allowed:
        if asset_id not in placed:
            messages.append({"type": "image", "asset_id": asset_id, "content": None, "media_id": None,
                             "turn_key": turn_key})
    return {**payload, "messages": messages, "should_send": bool(messages)}


def strip_images(payload: dict[str, Any]) -> dict[str, Any]:
    """Proactive messages, fixed-time tasks and reminders never send images."""
    messages = [m for m in payload.get("messages") or [] if m.get("type") != "image"]
    return {**payload, "messages": messages, "should_send": bool(messages)}
