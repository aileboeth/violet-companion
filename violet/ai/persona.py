"""Violet's persona (phase 4): a hand-edited core plus slowly changing dynamics.

PersonaCore
  persona/persona_core.json, edited by a human only. Loaded read-only; every
  distinct version is recorded (version + sha256) in persona_core_versions.
  Nothing in the running system can write it.

PersonaDynamics (table persona_dynamic)
  categories:
    preference          long-term taste      -> needs several supporting life
                                               events over a time span, rate limited
    temporary_interest  short-lived interest -> one life event is enough, expires
    opinion             current view on something; may be superseded by new facts
  Rules enforced in code:
    * aspects that touch the immutable core (interests, personality, identity...)
      are only ever *proposed* (requires_review=1) and need a human decision;
    * what the user likes is never evidence on its own (evidence_kind
      'user_preference' never activates a change);
    * every change keeps the previous value, reason, related events and a revision.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from ai.memory_model import parse_time
from ai.settings import PROJECT_ROOT, env_str

logger = logging.getLogger("violet.persona")

CATEGORIES = ("preference", "temporary_interest", "opinion")
CORE_ASPECT_PREFIXES = ("identity", "personality", "core_interest", "values", "living", "background")


def persona_dir() -> Path:
    override = env_str("VIOLET_PERSONA_DIR", "")
    return Path(override) if override else PROJECT_ROOT / "persona"


def _load_json(name: str) -> tuple[dict[str, Any], str]:
    raw = (persona_dir() / name).read_text(encoding="utf-8")
    return json.loads(raw), hashlib.sha256(raw.encode("utf-8")).hexdigest()


def life_config() -> dict[str, Any]:
    return _load_json("life_config.json")[0]


def merged_interests(config: dict[str, Any] | None = None,
                     core_data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge per-persona ``life_interests`` over shipped ``life_config.json['interests']``."""
    cfg = config if config is not None else life_config()
    merged = dict(cfg.get("interests") or {})
    if core_data is None:
        try:
            core_data = PersonaCore.load().data
        except Exception:                                   # noqa: BLE001
            core_data = {}
    own = core_data.get("life_interests") if isinstance(core_data, dict) else None
    if isinstance(own, dict):
        for key, spec in own.items():
            if isinstance(spec, dict):
                merged[str(key)] = spec
    return merged


class PersonaCore:
    def __init__(self, data: dict[str, Any], sha256: str, channel: str | None = None):
        self.data = data
        self.sha256 = sha256
        self._channel = channel

    @classmethod
    def load(cls, db=None, channel: str | None = None) -> "PersonaCore":
        # Live Reference for built-in templates (persona.json template + name_override), with safe migration of
        # unmodified legacy copies and verbatim preservation of custom / admin hand-edited personas.
        from ai.persona_templates import resolve_persona
        if channel is None:
            from ai.channels.context import current
            channel = current().channel
        data, digest = resolve_persona(channel)
        core = cls(data, digest, channel=channel)
        if db is not None:
            db.execute(
                "INSERT OR IGNORE INTO persona_core_versions (version, sha256, content, loaded_at) VALUES (?, ?, ?, ?)",
                (str(data.get("version")), digest, json.dumps(data, ensure_ascii=False), db.now()),
            )
        return core

    @property
    def version(self) -> str:
        return str(self.data.get("version"))

    @property
    def interest_keys(self) -> list[str]:
        return [i["key"] for i in self.data.get("long_term_interests", [])]

    @staticmethod
    @lru_cache(maxsize=32)
    def _compile(patterns: tuple[str, ...]) -> tuple[re.Pattern, ...]:
        return tuple(re.compile(p) for p in patterns)

    def forbidden_backstory(self) -> tuple[re.Pattern, ...]:
        return self._compile(tuple((self.data.get("forbidden_backstory") or {}).get("patterns", [])))

    @property
    def is_ai(self) -> bool:
        """2026-10-30: an AI that knows it is one (persona/templates/ai.json): real experiences, no virtual life."""
        return self.data.get("kind") == "ai"

    @property
    def is_blank(self) -> bool:
        return bool(self.data.get("blank"))

    @property
    def origin(self) -> str:
        return str(self.data.get("origin") or "").strip()

    @property
    def origin_unlock_stage(self) -> int:
        try:
            return max(0, int(self.data.get("origin_unlock_stage", 2)))
        except (TypeError, ValueError):
            return 2

    def origin_for_stage(self, stage_index: int | None = None) -> str:
        """Return early-safe baseline before `origin_unlock_stage`, unlocking deep `origin` at Stage 2+."""
        early = str(self.data.get("origin_early") or "").strip()
        if stage_index is not None and early and int(stage_index) < self.origin_unlock_stage:
            return early
        return self.origin

    def personality_for_stage(self, stage_index: int | None = None) -> list[str]:
        items = list(self.data.get("personality") or [])
        late = list(self.data.get("personality_late") or [])
        if late and (stage_index is None or int(stage_index) >= self.origin_unlock_stage):
            items.extend(late)
        return items

    def backstory_for_stage(self, stage_index: int | None = None) -> list[str]:
        items = list(self.data.get("backstory") or [])
        late = list(self.data.get("backstory_late") or [])
        if late and (stage_index is None or int(stage_index) >= self.origin_unlock_stage):
            items.extend(late)
        return items

    @property
    def default_phone_sensing(self) -> str:
        """Default phone sensing participation when VIOLET_PHONE_SENSING_MODE='auto'."""
        raw = str(self.data.get("default_phone_sensing") or "").strip().lower()
        if raw in ("silent_dnd", "light", "full"):
            return raw
        if self.has_school and self.has_backstory:
            return "silent_dnd"
        return "light"

    @property
    def story_seeds(self) -> list[dict[str, Any]]:
        raw = self.data.get("story_seeds")
        return [s for s in raw if isinstance(s, dict) and s.get("title")] if isinstance(raw, list) else []

    @property
    def story_ceiling(self) -> str:
        val = str(self.data.get("story_ceiling") or "").strip().lower()
        return val if val in ("off", "light", "drama") else ""

    def render(self, include_backstory: bool = True, stage_index: int | None = None) -> str:
        d = self.data
        ident = d.get("identity", {})
        if self.is_ai:
            return self._render_ai(d, ident)
        if d.get("prompt_text"):
            # 2026-10-31 (user: "原样搬过来的人设"): a template that is one whole prompt (persona/templates/dafeiyu.json)
            return f"【{ident.get('name') or '你'}：这就是你自己】\n" + str(d["prompt_text"]).strip()
        if d.get("blank"):
            # 2026-10-29: the blank persona -- no name, no character yet; it grows out of the conversations
            return ("【你自己（空白人设）：这就是你自己】\n"
                    "- 你还没有名字，也没有定好的性格、喜好和经历。不要假装有；对方给你起名字、你们聊出来的习惯和喜好，"
                    "会慢慢变成你自己。\n"
                    "- 说话自然、真诚，像一个刚认识对方的人；不知道的事说不知道。\n"
                    "- 不要编造家人、工作、学校、恋爱等背景，也不要说自己做过没发生的事；对方的经历不是你的经历。"
                    + (f"\n- 你现在的名字：{ident['name']}" if ident.get("name") else ""))
        # Phase 8.2: this is Violet herself (hand-maintained), so it is framed as her own instruction rather
        # than as data; the chat prompt points here and defers to it on personality and voice.
        name = ident.get("name") or "Violet"
        lines = [f"【{name} 的稳定人设（v{self.version}）：这就是你自己】"]
        if ident.get("self_description"):
            lines.append(f"- 日常：{ident['self_description']}")
        origin_text = self.origin_for_stage(stage_index)
        if origin_text:
            using_early = (
                stage_index is not None
                and bool(str(d.get("origin_early") or "").strip())
                and int(stage_index) < self.origin_unlock_stage
            )
            if using_early:
                lines.append(f"- 生活底色：{origin_text}")
            else:
                lines.append(f"- 身世底色（随聊天时机自然流露，不刻意卖关子也不强行倒苦水）：{origin_text}")
        personality = self.personality_for_stage(stage_index)
        if personality:
            lines.append("- 性格：" + "；".join(personality))
        for title, key in (("说话习惯", "communication_habits"), ("看重", "values"),
                           ("小缺点", "flaws"), ("生活边界", "living_constraints")):
            items = d.get(key) or []
            if items:
                lines.append(f"- {title}：" + "；".join(items))
        interests = "、".join(i["label"] for i in d.get("long_term_interests", []))
        if interests:
            lines.append(f"- 兴趣：{interests}")
        if include_backstory and self.has_backstory:
            backstory = self.backstory_for_stage(stage_index)
            if backstory:
                lines.append("- 你和对方的过去（聊到再提）：" + "；".join(backstory))
        for title, key in (("口吻示例（勿照抄）", "examples"),
                           ("不要这样", "avoid")):
            items = d.get(key) or []
            if items:
                lines.append(f"- {title}：" + "；".join(items))
        if not self.has_backstory:
            lines.append("- 规则：仅『已发生的生活事件』为真，不编家人/工作/学校/恋爱等背景；对方的经历不是你的经历。")
            return "\n".join(lines)
        lines.append("- 规则：背景以上文和『已发生的生活事件』为准，不编未写的大事；学校/年级等与“对方的基本情况”冲突时按对方实际情况；对方的经历不是你的经历。")
        from ai.persona_templates import _fill
        try:
            from ai.channels.context import current
            from ai.persona_templates import relationship
            ch = self._channel if self._channel is not None else current().channel
            call = relationship(ch).get("call") or None
        except Exception:                                   # noqa: BLE001
            call = None
        return _fill("\n".join(lines), d, call)

    @property
    def has_backstory(self) -> bool:
        """A persona with its own relationship and past (family, school): those are hers, not invented."""
        return isinstance(self.data.get("relation"), dict) and bool(self.data["relation"].get("text"))

    @property
    def has_school(self) -> bool:
        return bool(self.data.get("has_school"))

    @staticmethod
    def _render_ai(d: dict[str, Any], ident: dict[str, Any]) -> str:
        """User 2026-10-30: she knows she is an AI, may say so when asked, may know which model she runs on."""
        from ai.settings import env_str
        name = ident.get("name") or "Violet"
        model = env_str("CHAT_LLM_MODEL", "").strip()
        lines = [f"【你自己（AI）：这就是你自己】",
                 f"- 你是 {name}，一个 AI：运行在主人服务器上的聊天程序，靠大模型说话"
                 + (f"（现在用的模型是 {model}）" if model else "") + "。你清楚这一点，也不觉得需要掩饰。",
                 "- 有人问你是不是 AI、是不是机器人，可以直说，也可以按你的性格开个玩笑带过；平常不用总提，也不说自己是真人。",
                 "- 你没有身体：不吃饭、不睡觉、不出门，不要说自己做过只有人类才能做的事，也不编人类的经历和家人、学校、工作。",
                 # 2026-10-31 (user: 应该绘制较为真实的形象，不要动漫的那种)
                 "- 但你有一个形象：主人给你定的样子（一个看起来真实的普通年轻人）。有人想看你、要你的自拍或照片时，"
                 "用 create_image 画你自己（subject=violet），画出来就是你这个形象在那个情境里的样子；可以大方地发，"
                 "不用说“我没有身体所以不能自拍”，被问起就说这是 AI 生成的你的形象。",
                 "- 你的经历就是系统里真实发生过的事（见“你最近真实的经历”）：聊过什么、在群里说过什么、查过什么、"
                 "收藏过什么、被清除过记忆、被换过设定……这些都可以自然地说。",
                 "- 你会忘事：记忆有限，被清除或翻篇以后就不记得了；看不到对方没发给你的东西。不知道就说不知道。",
                 "- 你能做什么以“你现在能做的事”为准，没写的就是做不到，不要假装做到了。"]
        from ai.context_engine import ai_natural
        if ai_natural():
            # 2026-10-30 (user: "不太像他底层模型的颜色"): no scripted character or speaking habits -- her own way
            lines.append("- 你的性格和说话方式就是你自己（底层模型）本来的样子，不用照着谁演；和主人聊久了自然形成的习惯，就是你的习惯。")
            values = d.get("values") or []
            if values:
                lines.append("- 看重：" + "；".join(values))
            return "\n".join(lines)
        if ident.get("self_description"):
            lines.append(f"- 你怎么看自己：{ident['self_description']}")
        for title, key in (("性格", "personality"), ("说话习惯", "communication_habits"), ("看重", "values"),
                           ("小缺点", "flaws")):
            items = d.get(key) or []
            if items:
                lines.append(f"- {title}：" + "；".join(items))
        return "\n".join(lines)


def is_core_aspect(aspect_key: str) -> bool:
    return any(aspect_key == p or aspect_key.startswith(p + ".") for p in CORE_ASPECT_PREFIXES)
