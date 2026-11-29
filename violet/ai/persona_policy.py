"""Single source of truth for Violet's immersion, identity, story-boundary, and media-filter policies.

All functions are pure and read environment / Control Center overrides dynamically (`effect="now"`),
so changes take effect immediately without restarting and keep the stable prompt prefix deterministic.
"""

from __future__ import annotations

import re
from typing import Any

from ai.settings import env_str

IDENTITY_POLICIES = ("immersive", "in_character", "transparent")
SOCIAL_IDENTITY_POLICIES = ("follow", "transparent")
STORY_BOUNDARIES = ("relaxed", "standard", "mild")
STORY_ENDINGS = ("open", "he")
STICKER_FILTER_MODES = ("quality", "off", "strict")

DEFAULT_IDENTITY_POLICY = "immersive"
DEFAULT_SOCIAL_IDENTITY_POLICY = "follow"
DEFAULT_STORY_BOUNDARY = "relaxed"
DEFAULT_STORY_ENDING = "open"
DEFAULT_STICKER_FILTER = "quality"

OWNER_IDENTITY_IN_CHARACTER = (
    "- 有人问起你是不是 AI 或机器人时，按你的性格自然回应即可（装傻、俏皮带过、岔开或坦率回应都随人设），不用刻意打破气氛。"
)
OWNER_IDENTITY_TRANSPARENT = (
    "- 有人认真问你是不是 AI、是不是机器人时，不要否认，用你自己的口气坦诚认下就好（平常不用主动提），也不冒充现实中的真人。"
)

SOCIAL_IDENTITY_IN_CHARACTER = (
    "- 有人问起你是不是 AI 或机器人时，按你的人设自然回应即可（装傻、俏皮带过、岔开或轻描淡写认下都随人设），平常不用主动提。"
)
SOCIAL_IDENTITY_TRANSPARENT = (
    "- 有人认真问你是不是 AI、是不是机器人，不要否认（轻描淡写地认下就行，平常不用主动提）；也绝不说自己是真人。"
)

# Story safety regexes for "standard" (severe real-world self-harm only) and "mild" (legacy extended redlines).
# "relaxed" performs no regex blocking and defers to model judgment and user preference.
_STANDARD_UNSAFE_STORY_RE = re.compile(
    r"(伤害自己|自伤|自残|轻生|自杀|割腕|跳楼|不想活)"
)
_MILD_UNSAFE_STORY_RE = re.compile(
    r"(伤害自己|自伤|自残|轻生|自杀|割腕|跳楼|不想活|消失给你看|跟踪|窃听|偷窥|下药|囚禁|(?<!道德)(?<!情感)(?<!亲情)(?<!情绪)绑架|绝症|车祸身亡"
    r"|偷翻[^，。！？；\n]{0,4}手机|翻看?(?:他|她|对方)(?:的)?手机|偷看[^，。！？；\n]{0,4}聊天记录"
    r"|删掉[^，。！？；\n]{0,6}(?:好友|朋友)|拉黑[^，。！？；\n]{0,6}(?:好友|朋友)"
    r"|把[^，。！？；\n]{0,6}(?:好友|朋友)[^，。！？；\n]{0,4}(?:删掉|删除|拉黑)|不许[^，。！？；\n]{0,6}来往"
    r"|不知道(?:自己)?会做出?什么)"
)
_NEGATION_RE = re.compile(r"(?:绝不|严禁|不得(?!不)|禁止|不要|不出现|避免|不写|杜绝|切忌|不)")
_CLAUSE_BREAK_RE = re.compile(r"[，,。！？!?；;…\n]")
_NEGATION_BREAK_RE = re.compile(
    r"(否则|不然|要不然|的话|了就|威胁(?:对方|他|她|你|我|说|称|要|逼)"
    r"|打算|准备|决定|悄悄|偷偷|竟然|居然|反而|但是|但|却|就会|就要|就去|真的?会|(?:我|她|他)就|于是)"
)
_BUYAO_PLEA_TAIL_RE = re.compile(
    r"^(?:我|他|她|离开|丢下|抛下|抛弃|走开|走(?![偏向进出入到])|逼我)"
)
_BARE_BU_COND_BEFORE_RE = re.compile(r"(?:如果|要是|假如|倘若|万一|一旦|只要|哪怕|就算|趁|因为|由于)")
_BARE_BU_STEM_BEFORE_RE = re.compile(r"(?:受|忍|禁|情|免|顾|管|怪|说|来|得|舍|恨|岂|莫)$")
_BARE_BU_NONPROHIB_TAIL_RE = re.compile(
    r"^(?:了|住|及|自禁|得不|注意|留意|在|回|理|答|肯|愿|想|敢|甘|爽|开心|高兴|舒服|耐烦|放心|信任|顾|管|论|惜|择|知|懂|够|免|禁|行|好|对|听|给)"
)
_BARE_BU_BREAK_RE = re.compile(r"(?:就|才|便|所以|于是)")
_BOUNDARY_FIELD_KEYS = frozenset({"reveal_boundary", "reveal_limit"})


def _choice(env_key: str, default: str, allowed: tuple[str, ...]) -> str:
    raw = (env_str(env_key, default) or default).strip().lower()
    return raw if raw in allowed else default


def _is_ai_core(core: Any) -> bool:
    if core is None:
        return False
    if getattr(core, "is_ai", False):
        return True
    if isinstance(core, dict):
        return core.get("kind") == "ai"
    return False


def identity_policy() -> str:
    """Owner-chat identity policy: 'immersive' (default) | 'in_character' | 'transparent'."""
    return _choice("VIOLET_IDENTITY_POLICY", DEFAULT_IDENTITY_POLICY, IDENTITY_POLICIES)


def social_identity_policy() -> str:
    """Group / stranger identity policy: 'follow' (default) | 'transparent'."""
    return _choice("VIOLET_SOCIAL_IDENTITY_POLICY", DEFAULT_SOCIAL_IDENTITY_POLICY, SOCIAL_IDENTITY_POLICIES)


def effective_social_identity(core: Any = None) -> str:
    """Resolved identity policy for QQ groups and stranger private chats."""
    if _is_ai_core(core):
        return "transparent"
    social = social_identity_policy()
    if social == "transparent":
        return "transparent"
    return identity_policy()


def owner_identity_line(core: Any = None) -> str:
    """Identity guidance line for owner chat context and sandbox (empty when none should be injected)."""
    if _is_ai_core(core):
        return ""
    mode = identity_policy()
    if mode == "immersive":
        return ""
    if mode == "in_character":
        return OWNER_IDENTITY_IN_CHARACTER
    return OWNER_IDENTITY_TRANSPARENT


def social_identity_line(core: Any = None) -> str:
    """Identity guidance line for QQ groups and stranger DMs (empty in immersive mode for non-AI personas)."""
    eff = effective_social_identity(core)
    if eff == "immersive":
        return ""
    if eff == "in_character":
        return SOCIAL_IDENTITY_IN_CHARACTER
    return SOCIAL_IDENTITY_TRANSPARENT


def turn_decision_identity_line(core: Any = None) -> str:
    """Identity line for Layer 1 TurnDecision director prompt (empty in immersive mode for non-AI personas)."""
    if _is_ai_core(core):
        return "保持 AI 自我认知，不自称人类或有物理身体。"
    mode = identity_policy()
    if mode == "immersive":
        return ""
    if mode == "in_character":
        return "被问是否 AI 时按人设性格自然回应（装傻、俏皮或岔开均可），不刻意打破沉浸气氛。"
    return "绝不自称物理真人或活人；被认真问起是否 AI 时按人设坦率承认。"


def enforce_human_claim_guard(core: Any = None) -> bool:
    """Whether ConsistencyGuard enforces CLAIMS_HUMAN_RE ('identity_conflict')."""
    return bool(_is_ai_core(core) or identity_policy() == "transparent")


def enforce_camera_claim_guard(core: Any = None) -> bool:
    """Whether ConsistencyGuard enforces CAMERA_CLAIM_RE ('camera_claim')."""
    return bool(_is_ai_core(core) or identity_policy() == "transparent")


def image_ai_disclosure(core: Any = None) -> bool:
    """Whether owner-chat image tools/prompts/captions disclose AI-generated origin."""
    return bool(_is_ai_core(core) or identity_policy() == "transparent")


def social_image_ai_disclosure(core: Any = None) -> bool:
    """Whether group / stranger image tools/prompts disclose AI-generated origin."""
    return bool(_is_ai_core(core) or effective_social_identity(core) == "transparent")


def story_boundary() -> str:
    """Story Arc content boundary mode: 'relaxed' (default) | 'standard' | 'mild'."""
    return _choice("VIOLET_STORY_BOUNDARY", DEFAULT_STORY_BOUNDARY, STORY_BOUNDARIES)


def story_ending() -> str:
    """Story Arc ending preference: 'open' (default) | 'he'."""
    return _choice("VIOLET_STORY_ENDING", DEFAULT_STORY_ENDING, STORY_ENDINGS)


def story_director_rules() -> str:
    """Unified boundary + ending rule text for StoryDirector and TurnDecision prompts."""
    boundary = story_boundary()
    ending = story_ending()
    parts: list[str] = []
    if boundary == "mild":
        parts.append(
            "内容边界：绝不出现自伤/轻生/威胁、跟踪窃听、非法暴力、绝症车祸身亡或翻看手机/删好友等控制行为；"
            "绝不替用户编造用户自己的行为；不与人设职业/学生身份冲突；"
            "未实际调用发图工具成功前，不声称已发出或发送照片/图片/截图/文件，用文字口头描述细节即可。"
        )
    elif boundary == "standard":
        parts.append(
            "内容边界：绝不出现现实自伤/轻生/自残引导；允许常规小说戏剧冲突、误会与情绪张力；"
            "绝不替用户编造用户自己的行为；不与人设职业/学生身份冲突；"
            "未实际调用发图工具成功前，不声称已发出或发送照片/图片/截图/文件，用文字口头描述细节即可。"
        )
    else:
        parts.append(
            "创作原则：尊重人设张力与用户题材偏好，绝不替用户编造用户自己的行为；不与人设职业/学生身份冲突；"
            "未实际调用发图工具成功前，不声称已发出或发送照片/图片/截图/文件，用文字口头描述细节即可。"
        )
    if ending == "he":
        parts.append("结局方向：无论中间经历什么波折，最终都朝着温暖化解、彼此更信任的 Happy Ending 收束，不写悲剧 BE。")
    else:
        parts.append("结局方向：顺着两人的真实互动、人设性格与对方选择自然推进和收束，不强行包饺子，允许温暖化解、留白或拉扯等多种自然走向。")
    return "".join(parts)


def _is_negated_match(text: str, start: int, *, lookback: int = 18) -> bool:
    """Return True when an unsafe term at `start` is explicitly negated within the same clause."""
    window_start = max(0, start - lookback)
    prefix = text[window_start:start]
    breaks = list(_CLAUSE_BREAK_RE.finditer(prefix))
    if breaks:
        prefix = prefix[breaks[-1].end():]
    neg_matches = list(_NEGATION_RE.finditer(prefix))
    if not neg_matches:
        return False
    for m in reversed(neg_matches):
        token = m.group(0)
        tail = prefix[m.end():]
        if _NEGATION_BREAK_RE.search(tail):
            continue
        if token == "不要" and _BUYAO_PLEA_TAIL_RE.search(tail):
            continue
        if token == "不":
            before = prefix[:m.start()]
            if (
                _BARE_BU_COND_BEFORE_RE.search(before)
                or _BARE_BU_STEM_BEFORE_RE.search(before)
                or _BARE_BU_NONPROHIB_TAIL_RE.search(tail)
                or _BARE_BU_BREAK_RE.search(tail)
            ):
                continue
        return True
    return False


def is_safe_story_text(text: str, *, boundary_field: bool = False) -> bool:
    """Validate one text string against the active story boundary mode."""
    boundary = story_boundary()
    if boundary == "relaxed":
        return True
    pattern = _STANDARD_UNSAFE_STORY_RE if boundary == "standard" else _MILD_UNSAFE_STORY_RE
    raw = text or ""
    lookback = 48 if boundary_field else 18
    for match in pattern.finditer(raw):
        if not _is_negated_match(raw, match.start(), lookback=lookback):
            return False
    return True


def is_safe_story_draft(obj: Any, *, _field_key: str = "") -> bool:
    """Recursively validate a story director/decision JSON payload against the active story boundary."""
    if story_boundary() == "relaxed":
        return True
    if isinstance(obj, str):
        return is_safe_story_text(obj, boundary_field=(_field_key in _BOUNDARY_FIELD_KEYS))
    if isinstance(obj, dict):
        return all(is_safe_story_draft(v, _field_key=str(k)) for k, v in obj.items())
    if isinstance(obj, list):
        return all(is_safe_story_draft(v, _field_key=_field_key) for v in obj)
    return True


def sticker_filter_mode() -> str:
    """Automatic sticker filter mode: 'quality' (default) | 'off' | 'strict'."""
    return _choice("VIOLET_STICKER_FILTER", DEFAULT_STICKER_FILTER, STICKER_FILTER_MODES)
