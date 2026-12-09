"""What the owner's phone says right now (2026-11-03, user: 主动发消息和平常消息的时候可以用 mcp 知道用户在干嘛，
再判断要不要开口、要怎么开口; 还想让她知道手机软件的使用时长).

The code -- not the model -- reads the phone's read-only MCP tools (Violet MCP: get_screen_state,
get_foreground_app, battery, get_app_usage_stats; since Violet MCP 1.4.1 also now_playing, audio_output,
network_state, step_count, next_alarm, calendar_events) and turns them into ONE short line, cached for two minutes:

    【主人手机此刻（14:05 读取）】屏幕亮着、已解锁，正在用「哔哩哔哩」（约 25 分钟）；电量 43%，没在充电；
    今天亮屏用了 4 小时 12 分：哔哩哔哩 1 小时 50 分、微信 1 小时、王者荣耀 40 分

VIOLET_PHONE_CONTEXT (default on): the line goes to the proactive decision and the proactive message.
VIOLET_PHONE_CONTEXT_CHAT (default off): also to ordinary replies (some people find that watched).
No phone server, phone offline, a tool switched off on the phone or no usage access: those parts are left out; with
nothing at all there is no line. Do-not-disturb is never read (user: 我几乎一直开免打扰，靠手表提醒).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from ai.settings import env_bool, env_float, env_str

logger = logging.getLogger("violet.phone_state")

SENSING_MODES = ("auto", "silent_dnd", "light", "full")
DEFAULT_SENSING_MODE = "auto"

TOOLS = ("get_screen_state", "get_foreground_app", "battery", "get_app_usage_stats",
         # Violet MCP 1.4.1: life state (each one switched on by the owner on the phone)
         "now_playing", "audio_output", "network_state", "step_count", "next_alarm", "calendar_events")
ARGS = {"get_foreground_app": {"lookbackMinutes": 120}, "get_app_usage_stats": {"range": "today", "limit": 5},
        "calendar_events": {"days": 2}}
CACHE_SECONDS = 120
TIMEOUT_SECONDS = 12
_cache: dict[str, Any] = {"at": 0.0, "line": ""}     # line: {"_data", "_now", kind -> text} of the last read
_lock = threading.Lock()

GUIDE = ("（手机状态只作参考：判断现在合不合适说话、怎么开口更自然。不要每次都提，更不要逐条复述；"
         "可以偶尔顺口说一句“又在刷某某呀”，但不要让对方觉得被监视。"
         "打游戏、刷视频、刷手机或平时上课都不算勿扰，照常可以发一句简短轻松的消息；"
         "无论深夜还是白天/上午补觉，只要屏幕连续熄灭数小时（尤其在充电、步数为 0 或对方提过睡懒觉）疑似仍在睡觉，或对方亲口说过正忙/开会/别打扰时才避开。"
         # 2026-11-09 (real chat): "戴着耳机" every turn beat the owner's "不是耳机是手表，你要记住哦" twice, and the next
         # morning; the alarm in every line made her nag about it for twenty minutes
         "对方亲口说过的事（聊天记录、记忆里的）比手机数据准，对不上时按对方说的来；"
         "手机上的同一件事，这次聊天里提过一次就别再提。）")
# 2026-11-26: chat replies don't need proactive do-not-disturb rules; keep the per-turn background block lean
GUIDE_CHAT = "（仅供参考，别逐条复述或提过再提；对不上时按对方说的来。）"
# 2026-11-09: in replies the alarm is shown only when it is near (VIOLET_PHONE_CHAT_ALARM_HOURS); proactive runs see it
# up to 24 hours ahead (a morning message)
CHAT_ALARM_HOURS = 3.0
AUDIO_KINDS = {"wired_headphones": "插着有线耳机", "usb_headset": "插着 USB 耳机"}


def configured_sensing_mode() -> str:
    """Configured phone sensing participation mode: auto | silent_dnd | light | full."""
    raw = (env_str("VIOLET_PHONE_SENSING_MODE", DEFAULT_SENSING_MODE) or DEFAULT_SENSING_MODE).strip().lower()
    return raw if raw in SENSING_MODES else DEFAULT_SENSING_MODE


def effective_sensing_mode(core: Any = None) -> str:
    """Resolved phone sensing mode after applying persona default when configured as 'auto'.

    - silent_dnd: phone MCP only runs code-level sleep/DND timing checks; never injects app/music/battery into prompts.
    - light     : phone snapshot goes into proactive prompt (and chat only if VIOLET_PHONE_CONTEXT_CHAT=1).
    - full      : phone snapshot goes into both proactive and ordinary chat prompts.
    """
    cfg = configured_sensing_mode()
    if cfg in ("silent_dnd", "light", "full"):
        return cfg
    if core is None:
        try:
            from ai.persona import PersonaCore
            core = PersonaCore.load()
        except Exception:                                   # noqa: BLE001
            return "light"
    default_mode = getattr(core, "default_phone_sensing", None)
    if default_mode in ("silent_dnd", "light", "full"):
        return str(default_mode)
    return "light"


def allows_prompt_context(kind: str = "proactive", core: Any = None) -> bool:
    """Whether phone snapshot text may be injected into LLM prompts for `kind` ('proactive' | 'chat')."""
    mode = effective_sensing_mode(core)
    if mode == "silent_dnd":
        return False
    if kind == "chat":
        if mode == "full":
            return env_bool("VIOLET_PHONE_CONTEXT", True) or env_bool("VIOLET_PHONE_CONTEXT_CHAT", False)
        return env_bool("VIOLET_PHONE_CONTEXT_CHAT", False)
    return env_bool("VIOLET_PHONE_CONTEXT", True)


def enabled_for(kind: str) -> bool:
    return allows_prompt_context(kind)


def _minutes(seconds: Any) -> str:
    try:
        total = int(float(seconds) // 60)
    except (TypeError, ValueError):
        return ""
    if total < 1:
        return "不到 1 分钟"
    hours, minutes = divmod(total, 60)
    return (f"{hours} 小时" if hours else "") + (f" {minutes} 分钟" if minutes and hours else f"{minutes} 分钟" if minutes else "")


def _ms(value: Any) -> str:
    try:
        return _minutes(int(value) / 1000)
    except (TypeError, ValueError):
        return ""


def compose(data: dict[str, dict[str, Any]], read_at: str, now: datetime | None = None, kind: str = "proactive") -> str:
    """One line from the tools' JSON results (missing / failed ones are left out). kind: "chat" (a reply) or
    "proactive"; replies leave out an alarm that is still far away."""
    if now is None:
        from ai.proactive_scheduler import now_china
        now = now_china()
    parts: list[str] = []
    screen = data.get("get_screen_state") or {}
    fg = data.get("get_foreground_app") or {}
    if "screenOn" in screen:
        since = _minutes(screen.get("stateDurationSeconds")) if screen.get("stateDurationSeconds") is not None else ""
        if not screen.get("screenOn"):
            parts.append("屏幕熄灭" + (f"了约 {since}" if since else ""))
        elif screen.get("keyguardLocked"):
            parts.append("屏幕亮着，在锁屏界面")
        else:
            parts.append("屏幕亮着、已解锁" + (f"（亮了约 {since}）" if since and fg.get("state") != "current" else ""))
    if fg.get("state") == "current" and fg.get("app"):
        stay = _minutes(fg.get("age_seconds"))
        parts.append(f"正在用「{fg['app']}」" + (f"（约 {stay}）" if stay else ""))
    battery = data.get("battery") or {}
    try:
        percent = int(battery.get("percent", -1))
    except (TypeError, ValueError):
        percent = -1
    if percent >= 0:
        parts.append(f"电量 {percent}%" + ("，在充电" if battery.get("charging") else "，没在充电"))
    usage = data.get("get_app_usage_stats") or {}
    apps = [a for a in usage.get("apps") or [] if isinstance(a, dict) and (a.get("appName") or a.get("packageName"))]
    if usage.get("totalForegroundMs") is not None:
        top = "、".join(f"{a.get('appName') or a.get('packageName')} {_ms(a.get('foregroundMs'))}" for a in apps[:5]
                        if _ms(a.get("foregroundMs")))
        total = _ms(usage.get("totalForegroundMs"))
        if total:
            parts.append(f"今天用手机约 {total}" + (f"：{top}" if top else ""))
    parts += _life_parts(data, now, kind)
    if not parts:
        return ""
    guide = GUIDE_CHAT if kind == "chat" else GUIDE
    return f"【主人手机此刻（{read_at} 读取）】" + "；".join(parts) + "\n" + guide


def _when(stamp: Any, now: datetime) -> tuple[datetime | None, str]:
    """A phone time stamp ({epochMs, iso}) as (datetime, "今天 15:00" / "明天 07:30")."""
    try:
        at = datetime.fromisoformat(str((stamp or {}).get("iso") or ""))
    except (TypeError, ValueError, AttributeError):
        return None, ""
    local = at.astimezone(now.tzinfo) if now.tzinfo else at
    days = (local.date() - now.date()).days
    word = {0: "今天", 1: "明天"}.get(days, local.strftime("%m-%d"))
    return local, f"{word} {local.strftime('%H:%M')}"


def audio_text(audio: dict[str, Any]) -> str:
    """What the sound goes to, as the phone reports it. 2026-11-09: a Bluetooth device is not necessarily headphones
    (the owner's was a watch) -- the device name is given and the type is not guessed."""
    if not audio.get("headphonesOrBluetooth"):
        return ""
    words: list[str] = []
    for device in audio.get("devices") or []:
        if not isinstance(device, dict):
            continue
        name = str(device.get("name") or "").strip()[:30]
        if device.get("type") in AUDIO_KINDS:
            word = AUDIO_KINDS[device["type"]]
        else:
            word = f"连着蓝牙设备「{name}」" if name else "连着蓝牙设备"
        if word not in words:
            words.append(word)
    if not words:
        words = ["连着耳机或蓝牙设备"]
    text = "、".join(words[:2])
    if any(w.startswith("连着蓝牙") for w in words):
        text += "（不一定是耳机，也可能是手表、音箱）"
    return text


def _life_parts(data: dict[str, dict[str, Any]], now: datetime, kind: str = "proactive") -> list[str]:
    parts: list[str] = []
    music = data.get("now_playing") or {}
    playing = [s for s in music.get("sessions") or [] if isinstance(s, dict) and s.get("playing") and s.get("title")]
    if playing:
        s = playing[0]
        parts.append(f"在听「{s['title']}」" + (f"（{s['artist']}）" if s.get("artist") else ""))
    audio = audio_text(data.get("audio_output") or {})
    if audio:
        parts.append(audio)
    net = data.get("network_state") or {}
    if net.get("type") == "wifi":
        parts.append(f"连着「{net['place']}」的 Wi-Fi" if net.get("place") else "连着 Wi-Fi")
    elif net.get("type") == "cellular":
        parts.append("用的是流量（没连 Wi-Fi）")
    steps = data.get("step_count") or {}
    if isinstance(steps.get("stepsToday"), int):
        parts.append(f"今天走了 {steps['stepsToday']} 步")
    alarm = data.get("next_alarm") or {}
    if alarm.get("hasAlarm"):
        at, text = _when(alarm.get("time"), now)
        ahead = env_float("VIOLET_PHONE_CHAT_ALARM_HOURS", CHAT_ALARM_HOURS) if kind == "chat" else 24.0
        if at is not None and (at - now) <= timedelta(hours=ahead):
            parts.append(f"下一个闹钟 {text}")
    calendar = data.get("calendar_events") or {}
    upcoming = []
    for e in calendar.get("events") or []:
        if not isinstance(e, dict) or not e.get("title"):
            continue
        at, text = _when(e.get("start"), now)
        end, _ = _when(e.get("end"), now)
        if at is None or (end or at) < now or at - now > timedelta(hours=36):
            continue
        when = text.split(" ")[0] + "全天" if e.get("allDay") else text
        upcoming.append(f"{when} {e['title'][:20]}")
    if upcoming:
        parts.append("日程：" + "、".join(upcoming[:3]))
    return parts


def _unwrap(text: str) -> str:
    """The tool's own text inside the bridge's 【外部工具数据｜…】 … 【外部工具数据结束】 frame (ai/mcp.wrap_untrusted)."""
    text = str(text or "").strip()
    if text.startswith("【外部工具数据"):
        body = text.split("\n", 1)[1] if "\n" in text else ""
        end = body.rfind("【外部工具数据结束】")
        return body[:end].strip() if end >= 0 else body.strip()
    return text


def _read(calls: dict[str, dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """{tool: JSON result} for the phone tools found (default: TOOLS with ARGS). Tools missing on the phone, switched
    off there or answering an error are left out."""
    calls = calls if calls is not None else {t: dict(ARGS.get(t) or {}) for t in TOOLS}
    from ai.chat import get_mcp_servers
    from ai.mcp import MCPToolBridge
    from ai.tool_manager import _run_sync
    servers = [s for s in get_mcp_servers() if isinstance(s, dict)]
    if not servers:
        return {}

    async def run():
        bridge = MCPToolBridge(servers, agent_name=None)
        out: dict[str, dict[str, Any]] = {}
        try:
            await bridge.connect()
            for tool, args in calls.items():
                name = next((n for n, b in bridge.tool_to_session.items()
                             if n.endswith("__" + tool) and getattr(b, "permission", "read") == "read"), None)
                if name is None:
                    continue
                text = await bridge.call_tool(name, dict(args))
                try:
                    value = json.loads(_unwrap(text))
                except (TypeError, ValueError):
                    continue
                if isinstance(value, dict) and not value.get("error_code") and not value.get("error"):
                    out[tool] = value
        finally:
            await bridge.close()
        return out

    async def bounded():
        return await asyncio.wait_for(run(), timeout=env_float("VIOLET_PHONE_CONTEXT_TIMEOUT", TIMEOUT_SECONDS))

    try:
        return _run_sync(bounded) or {}
    except Exception as exc:                                # noqa: BLE001 -- the phone is optional
        logger.info("phone state unavailable: %s", exc.__class__.__name__)
        return {}


def likely_sleeping(data: dict[str, Any], now: datetime, *, sleep_in_hint: bool = False) -> tuple[bool, str]:
    """Infer whether phone telemetry strongly indicates the owner is currently asleep.

    Fail-open when ``data`` or ``get_screen_state`` is missing, or when the screen is on.
    """
    if not isinstance(data, dict) or not data:
        return False, ""
    screen = data.get("get_screen_state")
    if not isinstance(screen, dict) or screen.get("screenOn") is not False:
        return False, ""
    try:
        dur = float(screen.get("stateDurationSeconds"))
    except (TypeError, ValueError):
        return False, ""
    if dur < 0:
        return False, ""

    extras: list[str] = []
    battery = data.get("battery")
    if isinstance(battery, dict) and battery.get("charging"):
        extras.append("charging")
    steps = data.get("step_count")
    if isinstance(steps, dict) and steps.get("stepsToday") == 0:
        extras.append("steps=0")
    usage = data.get("get_app_usage_stats")
    if isinstance(usage, dict) and usage.get("totalForegroundMs") == 0:
        extras.append("fg=0")
    dur_label = _minutes(dur) or f"{int(dur // 3600)} 小时"
    detail = f", {', '.join(extras)}" if extras else ""

    if dur >= 4 * 3600 and now.hour < 15:
        return True, f"user likely sleeping (screen off {dur_label} at {now.strftime('%H:%M')}{detail})"
    if dur >= 2 * 3600 and (now.hour >= 22 or now.hour < 9):
        return True, f"user likely sleeping (night screen off {dur_label} at {now.strftime('%H:%M')}{detail})"
    if sleep_in_hint and dur >= 3 * 3600 and now.hour < 16:
        return True, f"user likely sleeping in (screen off {dur_label} at {now.strftime('%H:%M')}{detail})"
    return False, ""


def _cached_snapshot(now: datetime | None = None) -> tuple[dict[str, dict[str, Any]], datetime, dict[str, Any]]:
    with _lock:
        cached = _cache["line"] if time.monotonic() - _cache["at"] < CACHE_SECONDS else None
    if isinstance(cached, dict) and "_data" in cached and "_now" in cached:
        return cached["_data"], cached["_now"], cached
    data = _read()
    if now is None:
        from ai.proactive_scheduler import now_china
        current = now_china()
    else:
        current = now
    fresh: dict[str, Any] = {"_data": data, "_now": current}
    with _lock:
        _cache.update(at=time.monotonic(), line=fresh)
    return data, current, fresh


def sleep_check(now: datetime | None = None, *, sleep_in_hint: bool = False) -> tuple[bool, str]:
    """Cached, fail-open check for whether the owner is likely sleeping right now.

    Active whenever VIOLET_PHONE_CONTEXT is enabled, including in 'silent_dnd' mode (so campus personas
    still avoid disturbing a sleeping user without injecting phone telemetry text into chat prompts).
    """
    if not env_bool("VIOLET_PHONE_CONTEXT", True):
        return False, ""
    try:
        data, cached_now, _ = _cached_snapshot(now)
        return likely_sleeping(data, now or cached_now, sleep_in_hint=sleep_in_hint)
    except Exception:                                       # noqa: BLE001 -- phone is optional
        return False, ""


def line(kind: str = "proactive") -> str:
    """The phone line for this use, or "" (switched off / nothing readable). The phone is read at most once every
    CACHE_SECONDS; the line is written for each use (2026-11-09: a reply leaves out a far-away alarm)."""
    if not enabled_for(kind):
        return ""
    with _lock:
        cached = _cache["line"] if time.monotonic() - _cache["at"] < CACHE_SECONDS else None
    if isinstance(cached, dict) and kind in cached:
        return cached[kind]
    if isinstance(cached, dict) and "_data" in cached and "_now" in cached:
        data, current = cached["_data"], cached["_now"]
    else:
        data, current, cached = _cached_snapshot()
    text = compose(data, current.strftime("%H:%M"), current, kind)
    try:                                                    # the phone's recent events (ai/phone_events.py)
        from ai import phone_events
        recent = phone_events.recent_text(current)
    except Exception:                                       # noqa: BLE001
        recent = ""
    if recent:
        head, _, guide = text.partition("\n")
        text = (head + "；" + recent if head else f"【主人手机此刻（{current.strftime('%H:%M')} 读取）】{recent}") \
            + "\n" + (guide or (GUIDE_CHAT if kind == "chat" else GUIDE))
    cached[kind] = text
    with _lock:
        if not isinstance(_cache["line"], dict) or _cache["line"].get("_data") is not data:
            _cache.update(at=time.monotonic())             # a fresh read starts the two minutes
        _cache["line"] = cached
    from ai import trace
    trace.step("读取手机状态", 用途=kind, 结果=text.split("\n", 1)[0] if text else "没有读到")
    return text


def clear_cache() -> None:
    with _lock:
        _cache.update(at=0.0, line="")
