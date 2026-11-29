"""Vocabulary of the user profile, situations and interaction preferences (phase 3).

Everything here is declarative; the stores (ai/profile_store.py) enforce it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Stable profile facts
# ---------------------------------------------------------------------------

CATEGORY_LABELS = {
    "address": "称呼",
    "identity": "身份背景",
    "study_work": "学习/工作",
    "routine": "生活规律",
    "interest": "兴趣爱好",
    "boundary": "边界",
    "other": "其他",
}

_STUDY_WORDS = ("学校", "大学", "上学", "上课", "下课", "课", "作业", "考试", "期末", "期中", "老师", "同学", "宿舍",
                "室友", "食堂", "图书馆", "实验", "论文", "专业", "毕业", "学期", "开学", "放假", "实习", "社团")
_WORK_WORDS = ("工作", "上班", "下班", "公司", "同事", "老板", "加班", "项目", "开会", "实习", "面试", "辞职")
_HOME_WORDS = ("住", "宿舍", "室友", "回家", "家里", "租房", "学校", "寝室", "搬")
_ROUTINE_WORDS = ("早上", "起床", "睡觉", "熬夜", "作息", "上课", "下课", "下班", "周末", "晚上", "中午", "每天")


@dataclass(frozen=True)
class FactKeySpec:
    key: str
    category: str
    label: str
    multi: bool = False
    sensitivity: str = "normal"          # normal | personal | sensitive
    always_relevant: bool = False        # small facts that shape every reply
    topics: tuple[str, ...] = ()         # message keywords that make the fact relevant
    ask_order: int | None = None         # optional onboarding question order
    ask_hint: str = ""
    # Phase 8.8 (natural context): how a user asks about this fact ("我学什么的"); makes it relevant too.
    asked_as: tuple[str, ...] = ()


PROFILE_KEYS: dict[str, FactKeySpec] = {s.key: s for s in [
    FactKeySpec("address_name", "address", "希望被称呼为", always_relevant=True, topics=("叫我", "称呼", "名字", "昵称"),
                ask_order=1, ask_hint="对方希望你怎么称呼他/她"),
    FactKeySpec("identity.status", "identity", "身份", topics=_STUDY_WORDS + _WORK_WORDS,
                ask_order=2, ask_hint="对方现在是在上学还是已经工作（只了解大概，不追问细节）"),
    FactKeySpec("identity.background", "identity", "背景", multi=True, topics=("老家", "家乡", "年纪", "岁", "小时候")),
    FactKeySpec("study.school", "study_work", "学校", sensitivity="personal", topics=_STUDY_WORDS,
                asked_as=("哪个学校", "哪所学校", "在哪上学", "在哪读书")),
    FactKeySpec("study.major", "study_work", "专业", topics=("专业", "课", "论文", "考试", "作业", "实验"),
                asked_as=("学什么", "学的什么", "学的是", "学啥", "读什么", "读的什么", "读的是", "什么系", "哪个系")),
    FactKeySpec("study.grade", "study_work", "年级", topics=("大一", "大二", "大三", "大四", "研一", "研二", "年级", "毕业", "学期"),
                asked_as=("大几", "几年级", "读几年")),
    FactKeySpec("work.role", "study_work", "工作", topics=_WORK_WORDS,
                asked_as=("做什么的", "干什么的", "做什么工作", "干什么工作", "干啥的")),
    FactKeySpec("residence.usual", "routine", "平时住", sensitivity="personal", topics=_HOME_WORDS,
                ask_order=3, ask_hint="对方平时住在哪种地方（比如学校宿舍还是家里，只问习惯，不问具体地址）",
                asked_as=("住哪", "住在哪")),
    FactKeySpec("routine.schedule", "routine", "生活规律", multi=True, topics=_ROUTINE_WORDS),
    FactKeySpec("interest", "interest", "兴趣", multi=True, ask_order=4, ask_hint="对方平时喜欢做些什么"),
    FactKeySpec("boundary", "boundary", "边界", multi=True, always_relevant=True),
    FactKeySpec("other", "other", "其他", multi=True),
]}

ASK_ORDER = sorted((s for s in PROFILE_KEYS.values() if s.ask_order), key=lambda s: s.ask_order)

# Never auto-persisted (VIOLET_PROFILE_STORE_SENSITIVE=0, the default).
# Only true high-sensitivity PII / credentials / clinical records; everyday physical & emotional care
# (e.g. stomach issues, allergies, motion sickness, colds) is allowed by default.
SENSITIVE_KEY_PREFIXES = (
    "health.clinical", "finance", "religion", "politics", "sexuality", "contact", "id", "address.exact",
)
_CAMPUS_OR_WORK_ROOM_SPAN_RE = re.compile(
    r"(?:教学|实验|自习|办公|科研|综合|行政|会议|活动|图书|琴|画|机|阶梯|报告|医务|理工|文科|理科|信息)(?:楼|馆|室)"
    r"(?:(?:\s*[A-Za-z东西南北甲乙丙丁]?(?:座|区)|\s*\d+\s*(?:号楼|栋))?(?:\s*\d+\s*(?:层|楼))?\s*[A-Za-z]?\d{1,5}(?:-\d{1,4})?\s*室"
    r"|\s*\d+\s*(?:号楼|栋))"
)
_PRECISE_RESIDENCE_RE = re.compile(
    r"(?<!\d)\d+\s*(?:号楼|栋|单元|号院|弄)"
    r"|(?:(?:宿舍|寝室|公寓|小区|家园|花园|新村|雅苑|华府|公馆|房间|住处|家里|住在)[^，,。！!？?\n]{0,10}\d+\s*室)"
)
_ROOM_NUMBER_RE = re.compile(r"(?<!\d)\d+\s*室")
_SENSITIVE_VALUE_RE = re.compile(
    r"(?<!\d)1[3-9]\d{9}(?!\d)"                       # mainland mobile number (bounded)
    r"|(?<!\d)\d{17}[\dXx](?!\d)"                     # 18-digit ID card number (bounded)
    r"|[\w.+-]+@[\w-]+\.[\w.-]+"                      # e-mail
    r"|(?<!\d)\d{16,19}(?!\d)"                        # bank card number (bounded)
    r"|(?:密码|口令|验证码|支付密码|银行卡号?|卡号|身份证号?)\s*[:：是]?\s*[A-Za-z0-9_@#*$!%^&\-]{4,}"
    r"|(?:存款|负债|余额|月薪|年薪|工资)\s*(?:大概|大约|约|有|是|为|[:：])?\s*\d+(?:\.\d+)?\s*(?:万|千|块|元|k|K|w|W)?"
)


def spec_for(key: str) -> FactKeySpec | None:
    return PROFILE_KEYS.get(key)


def is_sensitive(key: str, value: str) -> bool:
    if any(key == p or key.startswith(p + ".") for p in SENSITIVE_KEY_PREFIXES):
        return True
    text = value or ""
    if _SENSITIVE_VALUE_RE.search(text):
        return True
    # Only strip exact campus/work building+room spans (e.g. "实验楼502室", "办公室301室"),
    # never let an unrelated mention like "在实验楼上班" or "图书馆旁边" exempt a residential door number.
    address_text = _CAMPUS_OR_WORK_ROOM_SPAN_RE.sub("", text)
    if _PRECISE_RESIDENCE_RE.search(address_text):
        return True
    if (key.startswith("residence") or key.startswith("address")) and _ROOM_NUMBER_RE.search(address_text):
        return True
    return False


def sensitivity_for(key: str, value: str) -> str:
    if is_sensitive(key, value):
        return "sensitive"
    spec = spec_for(key)
    return spec.sensitivity if spec else "normal"


# ---------------------------------------------------------------------------
# Interaction preferences
# ---------------------------------------------------------------------------

PREF_VALUES: dict[str, tuple[str, ...] | None] = {
    "reply_length": ("short", "normal", "long"),
    "proactive_chat": ("welcome", "less", "no"),
    "closeness": ("normal", "distance"),
    "follow_up_questions": ("ok", "less", "no"),
    "advice": ("welcome", "only_when_asked", "no"),
    "humor": ("likes", "neutral", "no"),
    "avoid_topic": None,                       # free text, multi-valued
}
PREF_LABELS = {
    "reply_length": {"short": "喜欢简短的回复", "normal": "回复长短适中", "long": "可以多说一些"},
    "proactive_chat": {"welcome": "欢迎你主动找他/她聊天", "less": "希望你少主动发消息", "no": "不希望你主动发消息"},
    "closeness": {"normal": "正常亲近互动", "distance": "希望保持轻松友好的距离（不撒娇、少亲昵）"},
    "follow_up_questions": {"ok": "不介意被追问", "less": "不喜欢被连续追问", "no": "不希望被追问"},
    "advice": {"welcome": "愿意听建议", "only_when_asked": "只在他/她问的时候才给建议", "no": "不想要建议"},
    "humor": {"likes": "喜欢开玩笑", "neutral": "玩笑适度", "no": "不喜欢开玩笑"},
}
# Preferences that may be learnt from behaviour (low confidence, many observations).
IMPLICIT_PREF_KEYS = ("proactive_chat", "follow_up_questions")


# ---------------------------------------------------------------------------
# Situations (short-lived)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SituationSpec:
    kind: str
    label: str
    default_ttl_hours: float
    user_only: bool = True                   # only from the user's own words / dashboard
    sensitive: bool = False
    external_sources: tuple[str, ...] = field(default=())


SITUATION_KINDS: dict[str, SituationSpec] = {s.kind: s for s in [
    SituationSpec("location", "此刻所在", 6),             # never from tools or vehicles
    SituationSpec("activity", "正在做", 3),
    SituationSpec("availability", "是否方便", 3),          # busy / sleeping / free
    SituationSpec("mood", "心情", 6),
    SituationSpec("health", "身体状况", 12, sensitive=False),
    SituationSpec("device", "手机状态", 0.5, user_only=False, external_sources=("phone_mcp",)),
]}
BUSY_VALUES_RE = re.compile(r"(忙|开会|考试|上课|睡|勿扰|别打扰|不要打扰|没空|不方便|busy|sleep)", re.IGNORECASE)
# 2026-11-23: when VIOLET_SCHEDULE_PROACTIVE is OFF, ordinary class time is NOT do-not-disturb
# unless the user also says they are busy / in an exam / do-not-disturb.
BUSY_VALUES_NO_CLASS_RE = re.compile(r"(忙|开会|考试|睡|勿扰|别打扰|不要打扰|没空|不方便|busy|sleep)", re.IGNORECASE)
EXTERNAL_MAX_CONFIDENCE = 0.5
EXTERNAL_MAX_TTL_HOURS = 0.5
