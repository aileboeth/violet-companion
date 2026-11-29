"""Minimalist technical consistency guard.

Trusts strong LLMs for ordinary conversational phrasing; enforces only hard
technical / safety invariants in code:
  1. leaked_draft          -- English model drafting notes leaking into replies
  2. unbacked_media_send   -- claiming a photo/screenshot/file was sent when turn_sent_media=False
  3. forbidden_backstory   -- persona core's explicit forbidden patterns & school/work ownership
  4. identity_conflict     -- policy-gated via ai/persona_policy.py (AI persona / transparent mode)
  5. camera_claim          -- policy-gated via ai/persona_policy.py (AI persona / transparent mode)
  6. promised_later_lookup -- promising to search later when proactive turns have no web tools
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from ai.memory_model import parse_time
from ai.persona import PersonaCore, life_config
from ai.settings import env_str

EXTREME_DRAMA_RE = re.compile(r"(车祸|事故|住院|手术|分手|失业|辞职|中奖|出国|移民|去世|死了|打架|被偷)")
DRAMATIC_RE = EXTREME_DRAMA_RE

_LEANING_START_RE = re.compile(r"^(不过|但是|可是|只是|而且|所以|然后|另外|再说)[，,、\s]*")
_MEDIA_MARKER_EXTRACT_RE = re.compile(r"\[\[(?:图片|表情)[:：]\s*\d+\]\]")
CLAUSE_SPLIT_RE = re.compile(r"[，,。！!？?；;~～…]+")
_QUESTION_END_RE = re.compile(r"(?:吗|呢|么|嘛|吧|了没|没有)\s*$")
_ASKING_WORD_RE = re.compile(r"(?:有没有|是不是|要不要|能不能|可不可以|怎么|咋|为什么|为啥|哪儿|哪里|啥时候|什么时候)")

# 1. Leaked English drafting notes
_ENGLISH_RUN_RE = re.compile(r"[A-Za-z][A-Za-z'’\-]*(?:[\s,.;:!?\"“”'()/]+[A-Za-z][A-Za-z'’\-]*){4,}")
_DRAFT_WORDS = frozenset({
    "maybe", "perhaps", "don't", "dont", "should", "shouldn't", "use", "line", "lines",
    "question", "questions", "reply", "replies", "tone", "mechanical", "service", "service-y",
    "draft", "output", "user", "avoid", "natural", "sounds", "emoji", "instead",
    "options", "option", "version",
})

# 2. Unbacked media send claim
_MEDIA_NOUN = r"(?:照片|图片|截图|视频|文件|单据|合同|附件|原图)"
MEDIA_SEND_CLAIM_RE = re.compile(
    rf"(?:{_MEDIA_NOUN}[^，,。！!？?；;\n]{{0,6}}?(?:发给?你|发过去|传给?你|传过去|发出来|发出去)[了啦]"
    rf"|(?:发|传)了(?:一?[张份个段条])?{_MEDIA_NOUN}(?:给你|过去))"
)
_MEDIA_SEND_BLOCK_RE = re.compile(
    r"(?:没|没有|还没|未|不能|发不了|传不了|发不出|传不出|发不过去|传不过去|没办法发|没法发|别|不要|不是|并非|"
    r"待会儿?|等会儿?|等下|一会儿|回头|晚点|晚些|稍后|马上|明天|下次|以后|到时候|准备|打算|想|要(?:把|发|传)|"
    r"可以|能(?:把|发|传)|如果|要是|假如|假设|万一|的话|怕|担心|好像|以为|差点|等(?:我|一下))"
)
_MEDIA_OTHER_SENDER_RE = re.compile(
    r"(?:(?:你|他|她|对方|他们|她们|别人|老师|老板|房东|朋友|同学)(?:刚|刚刚|刚才|已经|昨天|今天|都|也)?把"
    r"|(?:你|他|她|对方|他们|她们|别人|老师|老板|房东|朋友|同学)(?:刚|刚刚|刚才|已经|昨天|今天|都|也)?$)"
)

# 3. Persona backstory / owned role
_OWNED_ROLE_RE = re.compile(r"(我们|我的)的?([一-鿿]{0,4}?)(老师|导师|同学|室友|班主任|辅导员|学校|班上|公司|单位|老板|同事|领导)")
_NOT_A_MODIFIER = set("去问找跟和给让叫说告帮请见想要会能起也都还就是像当被把对向天")
_WORK_BACKSTORY_RE = re.compile(r"我(?:今天|明天|昨天)?(?:要|得|在)?去?(?:上班|下班|加班|出差)")

# 4. Policy-gated identity / camera claim
CLAIMS_HUMAN_RE = re.compile(
    r"我(?:真的|确实|本来|当然|肯定|明明|绝对)?(是|也是|就是|可是)(个|一个)?(?:活生生(?:的)?)?(真人|真实的人|人类|活人|活生生的人)"
)
CAMERA_CLAIM_RE = re.compile(
    r"(我的?自拍|我(?:刚|刚刚|刚才|今天|昨天)?(?:用手机)?(?:拍|照)(?:的|了|下|给你)|(?:用|我的)摄像头|实拍|"
    r"这是(?:一张)?真实的?照片|真人照片|现拍|原图直出|手机拍的)"
)
CAMERA_NEGATED_RE = re.compile(r"(不是|并非|不算|没有|没|不能算)[^，,。！!？?]{0,6}(自拍|拍|照片|摄像头|实拍)")
_PAT_GESTURE_RE = re.compile(r"拍(?:了(?:拍|一下|下)|拍)(?:桌子|大腿|脑门|胸口|脸|头|肩|肩膀|手|你)")

# 5. Promised later web lookup
_LATER = r"(?:晚点|晚些|回头|等会儿?|等下|待会儿?|过会儿?|一会儿)"
_LOOKUP = r"(?:查|搜|瞅|瞄|再试|试一次|试试|看一眼|帮你(?:看|查|找|搜|瞅|瞄|问|盯))"
PROMISED_LOOKUP_RE = re.compile(
    rf"我[^，,。！!？?；;\n]{{0,4}}?{_LATER}[^，,。！!？?；;\n]{{0,4}}?{_LOOKUP}"
    rf"|{_LATER}[^，,。！!？?；;\n]{{0,2}}?(?:我|帮你)[^，,。！!？?；;\n]{{0,3}}?{_LOOKUP}"
)
LATER_WIDE_RE = re.compile(r"(再|晚点|晚些|回头|等会|等下|待会|过会|一会儿|晚上)")
LOOK_RE = re.compile(r"(查|搜|瞅|瞄|看|找|试|刷|盯|问问)")
DONE_NOW_RE = re.compile(r"(刚|已经|又|了|过|不到|没|不着|不了)")


@dataclass(frozen=True)
class CheckSpec:
    name: str
    layer: str
    action: str


CHECK_SPECS: dict[str, CheckSpec] = {
    "leaked_draft": CheckSpec("leaked_draft", "technical", "certain_drop"),
    "unbacked_media_send": CheckSpec("unbacked_media_send", "technical", "certain_drop"),
    "promised_later_lookup": CheckSpec("promised_later_lookup", "technical", "certain_drop"),
    "forbidden_backstory": CheckSpec("forbidden_backstory", "technical", "certain_drop"),
    "identity_conflict": CheckSpec("identity_conflict", "policy", "certain_drop"),
    "camera_claim": CheckSpec("camera_claim", "policy", "certain_drop"),
}


def check_spec(name: str) -> CheckSpec:
    return CHECK_SPECS.get(name, CheckSpec(name, "technical", "certain_drop"))


@dataclass
class Violation:
    check: str
    detail: str
    line: str | None = None
    semantic: str | None = None


def guard_mode() -> str:
    return env_str("VIOLET_PERSONA_REPLY_GUARD", "enforce").lower()


def leaked_draft(line: str) -> bool:
    for run in _ENGLISH_RUN_RE.finditer(line or ""):
        words = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z'’\-]*", run.group(0))}
        if len(words & _DRAFT_WORDS) >= 3:
            return True
    return False


def owned_role_claim(text: str) -> str | None:
    for match in _OWNED_ROLE_RE.finditer(text or ""):
        if not set(match.group(2)) & _NOT_A_MODIFIER:
            return match.group(0)
    return None


def promised_lookup(line: str, searched: bool) -> bool:
    if PROMISED_LOOKUP_RE.search(line):
        return True
    if not searched:
        return False
    return any(
        re.search(r"我|帮你", c) and LATER_WIDE_RE.search(c) and LOOK_RE.search(c) and not DONE_NOW_RE.search(c)
        for c in CLAUSE_SPLIT_RE.split(line)
    )


def _unbacked_media_send(line: str) -> str | None:
    pieces = re.split(f"({CLAUSE_SPLIT_RE.pattern})", line or "")
    for i in range(0, len(pieces), 2):
        clause = pieces[i].strip()
        after = pieces[i + 1] if i + 1 < len(pieces) else ""
        if not clause:
            continue
        if re.search(r"[?？]", after) or _QUESTION_END_RE.search(clause) or _ASKING_WORD_RE.search(clause):
            continue
        m = MEDIA_SEND_CLAIM_RE.search(clause)
        if m is None:
            continue
        prefix = clause[:m.start()]
        if _MEDIA_SEND_BLOCK_RE.search(prefix) or _MEDIA_OTHER_SENDER_RE.search(prefix.strip()):
            continue
        return m.group(0)
    return None


def _owner_call() -> str:
    try:
        from ai.channels.context import current
        from ai.persona_templates import relationship
        return relationship(current().channel).get("call") or ""
    except Exception:                                     # noqa: BLE001
        return ""


class ConsistencyGuard:
    def __init__(self, db, core: PersonaCore | None = None, config: dict[str, Any] | None = None):
        self.db = db
        self.core = core or PersonaCore.load()
        self.config = config or life_config()
        self.check_weather = False
        self.turn_used_web = False
        self.turn_used_schedule = False
        self.turn_sent_media = False

    def _persona_violations(self, text: str) -> list[Violation]:
        found: list[Violation] = []
        call = _owner_call()
        for pattern in self.core.forbidden_backstory():
            match = pattern.search(text)
            kin = re.sub(r"^我(们家|们|的|和|跟|家)?", "", match.group(0)) if match else ""
            if match and not (call and kin and kin in call and call in text):
                found.append(Violation("forbidden_backstory", f"matches {pattern.pattern}"))
        if not found and any("上班" in p.pattern for p in self.core.forbidden_backstory()):
            work_match = _WORK_BACKSTORY_RE.search(text)
            if work_match:
                found.append(Violation("forbidden_backstory", f"matches {_WORK_BACKSTORY_RE.pattern}"))
        if not found and not self.core.has_school:
            claim = owned_role_claim(text)
            if claim:
                found.append(Violation("forbidden_backstory", f"owns a school / work role: {claim}"))
        from ai import persona_policy
        if persona_policy.enforce_human_claim_guard(self.core):
            match = CLAIMS_HUMAN_RE.search(text)
            if match:
                found.append(Violation("identity_conflict", f"claims to be human: {match.group(0)}"))
        return found

    def check_event(self, proposal: dict[str, Any], now: str) -> list[Violation]:
        """Lightweight validation for daily life event generation."""
        v: list[Violation] = []
        content = (proposal.get("content") or "").strip()
        now_dt = parse_time(now)
        occurred = parse_time(proposal.get("occurred_at"))
        duration = timedelta(minutes=int(proposal.get("duration_minutes") or 60))
        if not content or occurred is None:
            v.append(Violation("invalid", "content and occurred_at are required"))
            return v
        if now_dt is not None and occurred > now_dt:
            v.append(Violation("future_event", f"{proposal['occurred_at']} is after now"))
        for other in self.db.fetch_all("SELECT id, occurred_at, duration_minutes FROM life_events WHERE status = 'happened'"):
            start = parse_time(other["occurred_at"])
            if start is None:
                continue
            end = start + timedelta(minutes=int(other["duration_minutes"] or 60))
            if occurred < end and start < occurred + duration:
                v.append(Violation("time_conflict", f"overlaps event {other['id']}"))
                break
        seen: set[str] = set()
        for item in self._persona_violations(content) + self._persona_violations("我" + content):
            if item.check not in seen:
                seen.add(item.check)
                v.append(item)
        if EXTREME_DRAMA_RE.search(content):
            v.append(Violation("too_dramatic", "ordinary life only"))
        return v

    def check_reply(
        self,
        text: str,
        now: str | None = None,
        turn_sent_media: bool | None = None,
        user_message: str = "",
    ) -> list[Violation]:
        from ai import persona_policy

        sent_media = bool(self.turn_sent_media) if turn_sent_media is None else bool(turn_sent_media)
        violations: list[Violation] = []
        for line in [l.strip() for l in (text or "").splitlines() if l.strip()]:
            if leaked_draft(line):
                violations.append(Violation("leaked_draft", "the model's drafting notes in the reply", line))
            for pv in self._persona_violations(line):
                pv.line = line
                violations.append(pv)
            if (
                persona_policy.enforce_camera_claim_guard(self.core)
                and CAMERA_CLAIM_RE.search(line)
                and not CAMERA_NEGATED_RE.search(line)
                and not _PAT_GESTURE_RE.search(line)
            ):
                violations.append(Violation("camera_claim", "an AI-generated picture told as a photo", line))
            if not sent_media:
                media_claim = _unbacked_media_send(line)
                if media_claim:
                    violations.append(
                        Violation("unbacked_media_send", f"claimed to have sent media ({media_claim}) without sending any", line)
                    )
            if promised_lookup(line, self.turn_used_web):
                violations.append(Violation("promised_later_lookup", "a lookup promised for later", line))
        return violations

    @staticmethod
    def drop_lines(text: str, violations: list[Violation]) -> str:
        """Drop violated lines while preserving inline [[图片:N]] / [[表情:N]] markers."""
        bad = {v.line for v in violations if v.line}
        kept: list[str] = []
        dropped_before = False
        has_text = False
        for line in (text or "").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if stripped in bad:
                for marker in _MEDIA_MARKER_EXTRACT_RE.findall(stripped):
                    kept.append(marker)
                dropped_before = True
                continue
            if dropped_before and not has_text:
                stripped = _LEANING_START_RE.sub("", stripped) or stripped
            kept.append(stripped)
            if not _MEDIA_MARKER_EXTRACT_RE.fullmatch(stripped):
                has_text = True
            dropped_before = False
        return "\n".join(kept)
