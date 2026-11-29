"""Violet 0.7.6: the recognition model ("看图") goes through the OpenAI SDK like the chat agents, falls back to the Chat
model (the old placeholder "vision" counts as not chosen), retries a rejected request once without the extra
parameters, and says why it failed. Fake client; no network."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest

import ai.vision as vision
from ai.images.adapters import make_png


def _error(cls, status, message):
    response = httpx.Response(status, request=httpx.Request("POST", "https://relay.example/v1/chat/completions"))
    return cls(message, response=response, body={"error": {"message": message}})


class FakeClient:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=out))])


@pytest.fixture()
def picture(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key-123")
    monkeypatch.setenv("LLM_API_URL", "https://relay.example/v1")
    monkeypatch.setenv("CHAT_LLM_MODEL", "gpt-5.4")
    monkeypatch.delenv("VISION_LLM_MODEL", raising=False)
    path = tmp_path / "photo.jpg"                     # a PNG under a .jpg name: the bytes decide the type
    path.write_bytes(make_png(8, 8, (220, 40, 40)))
    return path


def _use(monkeypatch, client):
    monkeypatch.setattr(vision, "_client", lambda url, key: client)
    return client


def test_model_falls_back_to_chat(monkeypatch, picture):
    assert vision.vision_model() == "gpt-5.4"
    monkeypatch.setenv("VISION_LLM_MODEL", "vision")                  # old env_example placeholder
    assert vision.vision_model() == "gpt-5.4"
    monkeypatch.setenv("VISION_LLM_MODEL", "gpt-4o")
    assert vision.vision_model() == "gpt-4o"


def test_describe_sends_the_image_with_its_real_type(monkeypatch, picture):
    client = _use(monkeypatch, FakeClient("一个红色方块"))
    assert vision.describe_image(picture) == "一个红色方块"
    call = client.calls[0]
    assert call["model"] == "gpt-5.4"
    image = call["messages"][0]["content"][1]["image_url"]["url"]
    assert image.startswith("data:image/png;base64,")


def test_rejected_request_is_retried_bare(monkeypatch, picture):
    client = _use(monkeypatch, FakeClient(_error(openai.BadRequestError, 400, "Unsupported parameter: 'max_tokens'"),
                                          "红色"))
    assert vision.describe_image(picture) == "红色"
    assert "max_tokens" in client.calls[0] and set(client.calls[1]) == {"model", "messages"}


def test_failure_says_why(monkeypatch, picture):
    _use(monkeypatch, FakeClient(_error(openai.NotFoundError, 404, "model gpt-5.4 not found")))
    with pytest.raises(vision.VisionError) as err:
        vision.describe_image(picture)
    assert "HTTP 404" in str(err.value) and "not found" in str(err.value) and "gpt-5.4" in str(err.value)
    _use(monkeypatch, FakeClient(""))
    with pytest.raises(vision.VisionError, match="不支持看图"):
        vision.describe_image(picture)


def test_missing_key_is_clear(monkeypatch, picture):
    monkeypatch.setenv("LLM_API_KEY", "")
    with pytest.raises(vision.VisionError, match="API Key"):
        vision.describe_image(Path(picture))


def test_setting_is_optional():
    from ai.control_config import BY_KEY, validate
    assert BY_KEY["VISION_LLM_MODEL"].optional and validate("VISION_LLM_MODEL", "") == ""


def _make_animated_gif(n_frames: int = 6, *, size: tuple[int, int] = (24, 24)) -> bytes:
    """Build a valid multi-frame GIF89a with transparent bg (index 0) and a moving colored square (pure stdlib)."""
    import struct

    w, h = size
    # 4-color GCT: 0=red(transparent), 1=green, 2=blue, 3=black
    gct = bytes([255, 0, 0, 0, 180, 0, 0, 80, 220, 20, 20, 20])
    out = bytearray(b"GIF89a" + struct.pack("<HHBBB", w, h, 0x81, 0, 0) + gct)
    for f in range(n_frames):
        # GCE: disposal=2 (restore to bg), transparent=1, delay=8, trans_idx=0
        out.extend(b"\x21\xf9\x04\x09\x08\x00\x00\x00")
        out.extend(b"\x2c" + struct.pack("<HHHHB", 0, 0, w, h, 0))
        color = 1 + (f % 3)
        x0 = 2 + f * 3
        pixels = []
        for y in range(h):
            for x in range(w):
                pixels.append(color if (6 <= y < 14 and x0 <= x < x0 + 4) else 0)
        # Uncompressed 3-bit LZW stream: emit CLEAR(4) before each pixel so code width stays 3 bits
        out.append(2)  # min_code_size
        bit_buf = 0
        bit_count = 0
        lzw = bytearray()
        for p in pixels:
            for code in (4, p):
                bit_buf |= code << bit_count
                bit_count += 3
                while bit_count >= 8:
                    lzw.append(bit_buf & 0xFF)
                    bit_buf >>= 8
                    bit_count -= 8
        bit_buf |= 5 << bit_count  # EOI
        bit_count += 3
        while bit_count > 0:
            lzw.append(bit_buf & 0xFF)
            bit_buf >>= 8
            bit_count -= 8
        for i in range(0, len(lzw), 255):
            chunk = lzw[i:i + 255]
            out.append(len(chunk))
            out.extend(chunk)
        out.append(0)
    out.append(0x3B)
    return bytes(out)


def _decode_png_rgba(png: bytes) -> tuple[int, int, bytes]:
    import struct
    import zlib

    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    pos = 8
    w = h = 0
    idat = bytearray()
    while pos < len(png):
        length = struct.unpack_from(">I", png, pos)[0]
        tag = png[pos + 4:pos + 8]
        payload = png[pos + 8:pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            w, h = struct.unpack_from(">II", payload, 0)
        elif tag == b"IDAT":
            idat.extend(payload)
    raw = zlib.decompress(bytes(idat))
    stride = w * 4
    out = bytearray()
    for y in range(h):
        assert raw[y * (stride + 1)] == 0
        out.extend(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
    return w, h, bytes(out)


def test_animated_gif_builds_numbered_multiframe_sheet_on_white_bg_pil_and_stdlib(monkeypatch, tmp_path):
    """Animated GIF stickers render 4 keyframes on opaque white (works with zero PIL dependency),
    and describe_image() prepends the multi-frame motion guidance header."""
    import base64

    gif_bytes = _make_animated_gif(6, size=(24, 24))
    gif_path = tmp_path / "doro_rub.gif"
    gif_path.write_bytes(gif_bytes)

    # 1. prepare_vision_image renders 2x2 grid on opaque white
    png_out, mime_out, n_out = vision.prepare_vision_image(gif_bytes, "image/gif")
    assert mime_out == "image/png" and n_out == 4
    sw, sh, rgba = _decode_png_rgba(png_out)
    assert (sw, sh) == (24 * 2 + 24, 24 * 2 + 24)  # 2x2 grid with 8px pad
    # Background pixel inside tile (away from badge corner) is opaque white, never black/transparent
    off = ((8 + 2) * sw + (8 + 20)) * 4
    assert rgba[off:off + 4] == b"\xff\xff\xff\xff"

    # 2. Pure stdlib multi-frame decoder handles all 6 frames cleanly
    frames_std = vision._gif_frames_stdlib(gif_bytes)
    assert len(frames_std) == 6
    picks = vision._pick_keyframe_indices(len(frames_std), 4)
    assert picks == [0, 2, 3, 5]

    # 3. describe_image() sends PNG contact sheet AND prepends 【动图说明】 for animated GIF
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key-123")
    monkeypatch.setenv("LLM_API_URL", "https://relay.example/v1")
    monkeypatch.setenv("CHAT_LLM_MODEL", "grok-4.6")
    monkeypatch.delenv("VISION_LLM_MODEL", raising=False)
    client = _use(monkeypatch, FakeClient("双手搓动，满怀期待讨好"))
    out = vision.describe_image(gif_path, prompt="描述这个表情包")
    assert "期待" in out
    sent_text = client.calls[0]["messages"][0]["content"][0]["text"]
    sent_url = client.calls[0]["messages"][0]["content"][1]["image_url"]["url"]
    assert "【动图说明】" in sent_text and "1→2→…→4" in sent_text and "描述这个表情包" in sent_text
    assert sent_url.startswith("data:image/png;base64,")
    decoded = base64.b64decode(sent_url.split(",", 1)[1])
    assert decoded.startswith(b"\x89PNG\r\n\x1a\n")

    # 4. Single-frame static PNG does NOT get 【动图说明】
    static_path = tmp_path / "static.png"
    static_path.write_bytes(make_png(12, 12, (80, 120, 200)))
    client2 = _use(monkeypatch, FakeClient("蓝色方块"))
    vision.describe_image(static_path, prompt="描述图片")
    assert "【动图说明】" not in client2.calls[0]["messages"][0]["content"][0]["text"]
