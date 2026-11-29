"""Image understanding for incoming pictures (the "看图" model of the Control Center's 图片 page).

0.7.6: the call goes through the same OpenAI SDK client as the chat agents (same address, key, proxy handling and
request shape), instead of a hand-made requests.post that a relay could treat differently. The model is
VISION_LLM_MODEL, or the Chat model when that is empty (the old default "vision" exists on almost no service).
A request the service rejects (HTTP 400, e.g. a parameter it does not take) is tried once more with only model and
messages. Failures raise VisionError with the HTTP status and the service's own message, so the page and the log
say why.
"""

from __future__ import annotations

import base64
import io
import logging
import os
import struct
import zlib

from dotenv import load_dotenv

from ai.model_params import strip_think
from ai.settings import ENV_PATH, env_float, env_str

logger = logging.getLogger("violet.vision")

_MIME_MAP = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_MAGIC = ((b"\x89PNG", "image/png"), (b"\xff\xd8", "image/jpeg"), (b"GIF8", "image/gif"))

VISION_PROMPT = (
    "请仔细观察这张图片，只描述你实际看到的内容。"
    "不要猜测图片中没有明确看到的信息。"
    "请用简洁自然的中文描述，方便另一个聊天模型继续理解用户发来的图片。"
)


class VisionError(RuntimeError):
    pass


def vision_model() -> str:
    """VISION_LLM_MODEL, else the Chat model. "vision" was the old env_example placeholder (copied into installs'
    .env), not a real model name: it counts as not chosen."""
    chosen = env_str("VISION_LLM_MODEL", "")
    return chosen if chosen and chosen != "vision" else env_str("CHAT_LLM_MODEL", "")


def _mime(file_path: str, data: bytes) -> str:
    for magic, mime in _MAGIC:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return _MIME_MAP.get(os.path.splitext(file_path)[1].lower(), "image/jpeg")


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)


def _encode_rgba_png(width: int, height: int, rgba: bytes | bytearray) -> bytes:
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(rgba[y * stride:(y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + _png_chunk(b"IEND", b"")
    )


_ANIMATED_GUIDANCE = (
    "【动图说明】下方图片已把这张动图按时间顺序（1→2→…→{n}，从左到右、从上到下）拼成关键帧连环画。"
    "请重点对比各帧之间人物手脚、身体、表情或特效的连续动作变化来判断真实含义，不要把静止线条误认成无关道具。\n\n"
)

# Minimal 5x7 pixel font for frame index badges ("1".."4") so multi-frame sheets work even without Pillow.
_DIGIT_5X7: dict[str, tuple[str, ...]] = {
    "1": ("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "2": (".###.", "#...#", "....#", "..##.", ".#...", "#....", "#####"),
    "3": (".###.", "#...#", "....#", "..##.", "....#", "#...#", ".###."),
    "4": ("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
}


def _pick_keyframe_indices(total: int, max_frames: int = 4) -> list[int]:
    if total <= 1 or max_frames <= 1:
        return [0] if total >= 1 else []
    if total <= max_frames:
        return list(range(total))
    picked: list[int] = []
    for i in range(max_frames):
        idx = round(i * (total - 1) / (max_frames - 1))
        if idx not in picked:
            picked.append(idx)
    return picked


def _composite_rgba_on_white(rgba: bytearray | bytes) -> bytearray:
    """Alpha-composite RGBA bytes over opaque white so transparent dark line-art never turns black."""
    out = bytearray(len(rgba))
    for i in range(0, len(rgba), 4):
        a = rgba[i + 3]
        if a == 255:
            out[i] = rgba[i]
            out[i + 1] = rgba[i + 1]
            out[i + 2] = rgba[i + 2]
            out[i + 3] = 255
        elif a == 0:
            out[i] = 255
            out[i + 1] = 255
            out[i + 2] = 255
            out[i + 3] = 255
        else:
            inv = 255 - a
            out[i] = (rgba[i] * a + 255 * inv) // 255
            out[i + 1] = (rgba[i + 1] * a + 255 * inv) // 255
            out[i + 2] = (rgba[i + 2] * a + 255 * inv) // 255
            out[i + 3] = 255
    return out


def _draw_badge_rgba(buf: bytearray, sheet_w: int, sheet_h: int, x0: int, y0: int, num: int) -> None:
    """Draw a high-contrast step badge ('1'..'4') in the top-left corner of a tile (pure stdlib)."""
    glyph = _DIGIT_5X7.get(str(num))
    if not glyph:
        return
    scale = 2
    bw, bh = 5 * scale + 8, 7 * scale + 6
    if x0 + bw > sheet_w or y0 + bh > sheet_h:
        return
    for dy in range(bh):
        row_off = (y0 + dy) * sheet_w
        for dx in range(bw):
            idx = (row_off + x0 + dx) * 4
            buf[idx:idx + 4] = b"\x28\x28\x30\xff"
    gx0, gy0 = x0 + 4, y0 + 3
    for ry, row in enumerate(glyph):
        for rx, ch in enumerate(row):
            if ch != "#":
                continue
            for sy in range(scale):
                row_off = (gy0 + ry * scale + sy) * sheet_w
                for sx in range(scale):
                    idx = (row_off + gx0 + rx * scale + sx) * 4
                    buf[idx:idx + 4] = b"\xff\xff\xff\xff"


def _stitch_frames_rgba(frames: list[tuple[int, int, bytearray]]) -> tuple[int, int, bytearray]:
    """Arrange 1..4 equal-sized opaque RGBA frames into a clean 1xN strip or 2x2 numbered contact sheet."""
    if len(frames) == 1:
        return frames[0]
    fw, fh, _ = frames[0]
    n = len(frames)
    cols = 2 if n == 4 else n
    rows = (n + cols - 1) // cols
    pad = 8
    sheet_w = cols * fw + (cols + 1) * pad
    sheet_h = rows * fh + (rows + 1) * pad
    # Neutral light gray divider (#DCDCDC) so white sticker edges stay clearly separated
    sheet = bytearray(b"\xdc\xdc\xdc\xff" * (sheet_w * sheet_h))
    row_bytes = fw * 4
    for idx, (_w, _h, pix) in enumerate(frames):
        col = idx % cols
        row = idx // cols
        ox = pad + col * (fw + pad)
        oy = pad + row * (fh + pad)
        for y in range(fh):
            src = y * row_bytes
            dst = ((oy + y) * sheet_w + ox) * 4
            sheet[dst:dst + row_bytes] = pix[src:src + row_bytes]
        _draw_badge_rgba(sheet, sheet_w, sheet_h, ox + 3, oy + 3, idx + 1)
    return sheet_w, sheet_h, sheet


def _gif_frames_stdlib(data: bytes, max_decode: int = 48, *, composite_white: bool = True) -> list[tuple[int, int, bytearray]]:
    """Decode up to `max_decode` composited RGBA frames of a GIF87a/GIF89a stream using stdlib."""
    if len(data) < 13 or data[:6] not in (b"GIF87a", b"GIF89a"):
        return []
    canvas_w, canvas_h, packed, bg_idx, _aspect = struct.unpack_from("<HHBBB", data, 6)
    max_pixels = 16_000_000
    if canvas_w <= 0 or canvas_h <= 0 or canvas_w * canvas_h > max_pixels:
        return []
    pos = 13
    gct = b""
    if packed & 0x80:
        gct_len = 3 * (1 << ((packed & 0x07) + 1))
        if pos + gct_len > len(data):
            return []
        gct = data[pos:pos + gct_len]
        pos += gct_len

    has_trans = False
    trans_idx = -1
    disposal = 0
    canvas = bytearray(b"\x00\x00\x00\x00" * (canvas_w * canvas_h))
    frames: list[tuple[int, int, bytearray]] = []

    while pos < len(data) and len(frames) < max_decode:
        intro = data[pos]
        pos += 1
        if intro == 0x3B:
            break
        if intro == 0x21:
            if pos >= len(data):
                break
            label = data[pos]
            pos += 1
            chunks = []
            while pos < len(data):
                sz = data[pos]
                pos += 1
                if sz == 0:
                    break
                if pos + sz > len(data):
                    return frames
                chunks.append(data[pos:pos + sz])
                pos += sz
            if label == 0xF9 and chunks:
                gce = b"".join(chunks)
                if len(gce) >= 4:
                    disposal = (gce[0] >> 2) & 0x07
                    has_trans = bool(gce[0] & 0x01)
                    trans_idx = gce[3]
            continue
        if intro != 0x2C:
            break
        if pos + 9 > len(data):
            break
        left, top, w, h, ipacked = struct.unpack_from("<HHHHB", data, pos)
        pos += 9
        if w <= 0 or h <= 0 or w * h > max_pixels:
            break
        palette = gct
        if ipacked & 0x80:
            lct_len = 3 * (1 << ((ipacked & 0x07) + 1))
            if pos + lct_len > len(data):
                break
            palette = data[pos:pos + lct_len]
            pos += lct_len
        if not palette or pos >= len(data):
            break
        min_code_size = data[pos]
        pos += 1
        if min_code_size < 2 or min_code_size > 8:
            break
        lzw_parts = []
        while pos < len(data):
            sz = data[pos]
            pos += 1
            if sz == 0:
                break
            if pos + sz > len(data):
                return frames
            lzw_parts.append(data[pos:pos + sz])
            pos += sz
        lzw_bytes = b"".join(lzw_parts)
        if not lzw_bytes:
            break

        # Standard GIF variable-width LSB-first LZW decompression
        clear_code = 1 << min_code_size
        eoi_code = clear_code + 1
        code_size = min_code_size + 1
        table: list[bytes] = [bytes([i]) for i in range(clear_code)] + [b"", b""]
        bit_buf = 0
        bit_count = 0
        byte_idx = 0
        n_bytes = len(lzw_bytes)
        total_pixels = w * h
        indices = bytearray()
        prev_entry: bytes | None = None

        while len(indices) < total_pixels:
            while bit_count < code_size and byte_idx < n_bytes:
                bit_buf |= lzw_bytes[byte_idx] << bit_count
                bit_count += 8
                byte_idx += 1
            if bit_count < code_size:
                break
            code = bit_buf & ((1 << code_size) - 1)
            bit_buf >>= code_size
            bit_count -= code_size

            if code == clear_code:
                table = [bytes([i]) for i in range(clear_code)] + [b"", b""]
                code_size = min_code_size + 1
                prev_entry = None
                continue
            if code == eoi_code:
                break
            if code < len(table):
                entry = table[code]
            elif code == len(table) and prev_entry is not None:
                entry = prev_entry + prev_entry[:1]
            else:
                return frames
            indices.extend(entry)
            if prev_entry is not None and len(table) < 4096:
                table.append(prev_entry + entry[:1])
                if len(table) == (1 << code_size) and code_size < 12:
                    code_size += 1
            prev_entry = entry

        if len(indices) < total_pixels:
            break
        indices = indices[:total_pixels]

        if ipacked & 0x40:
            rows_deint: list[bytes] = [b""] * h
            src_row = 0
            for start_row, step in ((0, 8), (4, 8), (2, 4), (1, 2)):
                for dst_row in range(start_row, h, step):
                    rows_deint[dst_row] = bytes(indices[src_row * w:(src_row + 1) * w])
                    src_row += 1
            indices = bytearray(b"".join(rows_deint))

        prev_canvas = bytearray(canvas) if disposal == 3 else None
        n_colors = len(palette) // 3
        rgba_lut = [
            bytes((palette[i * 3], palette[i * 3 + 1], palette[i * 3 + 2],
                   0 if (has_trans and i == trans_idx) else 255))
            for i in range(n_colors)
        ]
        fallback_px = b"\x00\x00\x00\xff"
        y_end = min(h, max(0, canvas_h - top))
        x_end = min(w, max(0, canvas_w - left))
        is_first = len(frames) == 0
        for y in range(y_end):
            row_off = y * w
            dst_row_off = ((top + y) * canvas_w + left) * 4
            for x in range(x_end):
                idx = indices[row_off + x]
                if has_trans and idx == trans_idx:
                    if is_first and not composite_white and idx < n_colors:
                        dst = dst_row_off + x * 4
                        canvas[dst:dst + 4] = rgba_lut[idx]
                    continue
                px = rgba_lut[idx] if idx < n_colors else fallback_px
                dst = dst_row_off + x * 4
                canvas[dst:dst + 4] = px

        frames.append((canvas_w, canvas_h, _composite_rgba_on_white(canvas) if composite_white else bytearray(canvas)))

        if disposal == 2:
            for y in range(y_end):
                dst_row_off = ((top + y) * canvas_w + left) * 4
                canvas[dst_row_off:dst_row_off + x_end * 4] = b"\x00\x00\x00\x00" * x_end
        elif disposal == 3 and prev_canvas is not None:
            canvas = prev_canvas

        has_trans = False
        trans_idx = -1
        disposal = 0

    return frames


def _gif_first_frame_to_png_stdlib(data: bytes) -> bytes | None:
    """Decode frame 0 of a GIF87a/GIF89a byte stream to RGBA PNG using only the Python stdlib."""
    frames = _gif_frames_stdlib(data, max_decode=1, composite_white=False)
    if not frames:
        return None
    w, h, pix = frames[0]
    return _encode_rgba_png(w, h, pix)


def gif_first_frame_to_png(data: bytes) -> bytes | None:
    """Convert a GIF's first frame to PNG bytes for Gemini Vision compatibility (which rejects image/gif)."""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as img:
            img.seek(0)
            frame = img.convert("RGBA")
            buf = io.BytesIO()
            frame.save(buf, format="PNG")
            return buf.getvalue()
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001 -- fall back to stdlib decoder
        logger.debug("PIL GIF conversion failed, trying stdlib decoder: %s", exc)
    try:
        return _gif_first_frame_to_png_stdlib(data)
    except Exception as exc:  # noqa: BLE001
        logger.debug("stdlib GIF conversion failed: %s", exc)
        return None


def _dedupe_frames(frames: list[tuple[int, int, bytearray]]) -> list[tuple[int, int, bytearray]]:
    """Collapse byte-identical frames so static single-image GIFs stay single-frame."""
    if len(frames) <= 1:
        return frames
    first_bytes = bytes(frames[0][2])
    if all(bytes(f[2]) == first_bytes for f in frames[1:]):
        return [frames[0]]
    return frames


def gif_to_vision_png(data: bytes, max_frames: int = 4) -> tuple[bytes | None, int]:
    """Render an animated GIF as a numbered keyframe contact-sheet PNG (or single frame when static).
    Returns `(png_bytes, frame_count)`. Works with Pillow when installed and pure Python stdlib otherwise."""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as img:
            n_frames = max(1, int(getattr(img, "n_frames", 1)))
            picks = _pick_keyframe_indices(n_frames, max_frames=max_frames)
            want = set(picks)
            captured: dict[int, tuple[int, int, bytearray]] = {}
            max_idx = max(picks) if picks else 0
            for idx in range(max_idx + 1):
                img.seek(idx)
                rgba = img.convert("RGBA")
                if idx in want:
                    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                    bg.alpha_composite(rgba)
                    captured[idx] = (rgba.size[0], rgba.size[1], bytearray(bg.tobytes()))
            selected = _dedupe_frames([captured[i] for i in picks if i in captured])
            if selected:
                sw, sh, sheet = _stitch_frames_rgba(selected)
                return _encode_rgba_png(sw, sh, sheet), len(selected)
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001 -- fall back to stdlib decoder
        logger.debug("PIL multi-frame GIF conversion failed, trying stdlib decoder: %s", exc)
    try:
        all_frames = _gif_frames_stdlib(data)
        if not all_frames:
            return None, 0
        picks = _pick_keyframe_indices(len(all_frames), max_frames=max_frames)
        selected = _dedupe_frames([all_frames[i] for i in picks])
        sw, sh, sheet = _stitch_frames_rgba(selected)
        return _encode_rgba_png(sw, sh, sheet), len(selected)
    except Exception as exc:  # noqa: BLE001
        logger.debug("stdlib multi-frame GIF conversion failed: %s", exc)
        return None, 0


def prepare_vision_image(data: bytes, mime: str, max_frames: int = 4) -> tuple[bytes, str, int]:
    """Normalize an image for vision models:
    - Animated GIF / animated WebP -> numbered keyframe contact-sheet PNG on white background (`frame_count > 1`)
    - Static GIF -> white-backed PNG
    - Transparent static PNG/WebP (when Pillow is available) -> white-backed PNG so dark line-art stays visible
    Returns `(image_bytes, image_mime, frame_count)`."""
    if mime == "image/gif":
        png_bytes, count = gif_to_vision_png(data, max_frames=max_frames)
        if png_bytes:
            return png_bytes, "image/png", max(1, count)
        return data, mime, 1
    if mime in ("image/webp", "image/png"):
        try:
            from PIL import Image
            with Image.open(io.BytesIO(data)) as img:
                n_frames = max(1, int(getattr(img, "n_frames", 1)))
                if n_frames > 1:
                    picks = _pick_keyframe_indices(n_frames, max_frames=max_frames)
                    want = set(picks)
                    captured: dict[int, tuple[int, int, bytearray]] = {}
                    for idx in range(max(picks) + 1):
                        img.seek(idx)
                        rgba = img.convert("RGBA")
                        if idx in want:
                            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                            bg.alpha_composite(rgba)
                            captured[idx] = (rgba.size[0], rgba.size[1], bytearray(bg.tobytes()))
                    selected = _dedupe_frames([captured[i] for i in picks if i in captured])
                    if selected:
                        sw, sh, sheet = _stitch_frames_rgba(selected)
                        return _encode_rgba_png(sw, sh, sheet), "image/png", len(selected)
                if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
                    rgba = img.convert("RGBA")
                    alpha = rgba.getchannel("A")
                    lo, _hi = alpha.getextrema()
                    if lo < 250:
                        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                        bg.alpha_composite(rgba)
                        buf = io.BytesIO()
                        bg.convert("RGB").save(buf, format="PNG")
                        return buf.getvalue(), "image/png", 1
        except ImportError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.debug("PIL image normalization skipped: %s", exc)
    return data, mime, 1


def _client(api_url: str, api_key: str):
    from openai import OpenAI, Timeout
    from ai.agents.base_agent import BaseAgent, _local_address
    if BaseAgent.client_factory is not None:              # the offline tests' fake model service
        from ai.chat import LLMConfig
        cfg = LLMConfig()
        cfg.reply_model = vision_model()
        return BaseAgent.client_factory(cfg)
    extra = {}
    if _local_address(api_url):                           # same rule as the chat agents: no system proxy for LAN
        from openai import DefaultHttpxClient
        extra["http_client"] = DefaultHttpxClient(trust_env=False)
    return OpenAI(api_key=api_key, base_url=api_url, max_retries=0,
                  timeout=Timeout(env_float("VISION_TIMEOUT_SECONDS", 60.0), connect=10.0), **extra)


def _reason(exc: Exception) -> str:
    """"HTTP 404：model vision not found" -- status and the service's message, short."""
    status = getattr(exc, "status_code", None)
    message = ""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error", body)
        message = str(err.get("message") or "") if isinstance(err, dict) else str(err)
    if not message:
        message = str(getattr(exc, "message", "") or exc)
    message = " ".join(message.split())[:240]
    if status:
        return f"HTTP {status}：{message}" if message else f"HTTP {status}"
    return f"{exc.__class__.__name__}：{message}" if message else exc.__class__.__name__


def describe_image(file_path: str | os.PathLike[str], prompt: str | None = None) -> str:
    """Return a short Chinese description of the image (prompt: another question, e.g. for a sticker).
    Raises VisionError."""
    file_path = os.fspath(file_path)
    if not os.path.exists(file_path):
        raise VisionError(f"图片文件不见了：{os.path.basename(file_path)}")

    load_dotenv(ENV_PATH, override=False)
    from ai.chat import get_llm_api_url
    api_url = get_llm_api_url().rstrip("/")
    api_key = os.getenv("LLM_API_KEY", "").strip()
    if not api_key:
        raise VisionError("还没有设置模型服务的 API Key")
    model = vision_model()
    if not model:
        raise VisionError("还没有选识图模型（也没有 Chat 模型可用）")

    with open(file_path, "rb") as f:
        data = f.read()
    mime = _mime(file_path, data)
    data, mime, frame_count = prepare_vision_image(data, mime)
    url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
    effective_prompt = prompt or VISION_PROMPT
    if frame_count > 1:
        effective_prompt = _ANIMATED_GUIDANCE.format(n=frame_count) + effective_prompt
    messages = [{"role": "user", "content": [{"type": "text", "text": effective_prompt},
                                             {"type": "image_url", "image_url": {"url": url}}]}]

    from openai import BadRequestError
    from ai import trace
    from ai.model_params import apply as apply_model_params
    client = _client(api_url, api_key)
    # 0.7.47 (user: telegram 表情包的描述只剩半句): 500 tokens cut answers ("左侧角色：露出了"), most of all on
    # thinking models whose reasoning shares the budget. 1500, and once more with 4000 when it still stops for length.
    full = apply_model_params({"model": model, "messages": messages, "reasoning_effort": "low", "max_tokens": 1500})
    try:
        try:
            response = client.chat.completions.create(**full)
            if _stopped_for_length(response):
                trace.step("识图", 模型=model, 结果="重试", 原因="回答被截断，给更多字数再看一次")
                try:
                    response = client.chat.completions.create(
                        **apply_model_params({**full, "max_tokens": 4000}))
                except Exception:                            # noqa: BLE001 -- keep the cut answer
                    pass
        except BadRequestError as exc:
            # a service that does not take max_tokens / reasoning_effort: once more with the bare request
            trace.step("识图", 模型=model, 结果="重试", 原因=_reason(exc))
            response = client.chat.completions.create(model=model, messages=messages)
    except Exception as exc:
        reason = _reason(exc)
        trace.step("识图", 模型=model, 结果="失败", 原因=reason)
        raise VisionError(f"识图模型 {model} 调用失败：{reason}") from exc

    from ai import usage
    usage.record("vision", getattr(response, "model", None) or model, getattr(response, "usage", None))
    try:
        description = strip_think(response.choices[0].message.content or "").strip()
    except (AttributeError, IndexError, TypeError):
        description = ""
    if not description:
        trace.step("识图", 模型=model, 结果="空回复")
        raise VisionError(f"识图模型 {model} 没有返回描述（这个模型可能不支持看图）")
    trace.step("识图", 模型=model, 结果="ok", 描述=trace.text(description))
    return description


def _stopped_for_length(response) -> bool:
    try:
        return str(response.choices[0].finish_reason or "").lower() in ("length", "max_tokens")
    except (AttributeError, IndexError, TypeError):
        return False
