"""Violet Control Center settings (phase 9.0): a whitelist of settings the admin may change from the dashboard.

Only settings listed in ``SETTINGS`` exist here -- each with a type, a range, a default and when it takes effect
("now": read on every use or reloaded right after saving; "restart": read once at start). Nothing else from the
environment is shown or editable.

Storage (``<data_dir>/control/``, git-ignored with the rest of data/):
  settings.json   the overridden values (no secrets)
  secrets.json    secret values (API key) and up to 3 previous ones for "restore previous", file mode 0600;
                  a secret is never returned, only "set / not set" and a short fingerprint
  history.jsonl   one line per save: who, why, which keys, old -> new (secrets as fingerprints), and the full
                  non-secret snapshot after the save -- rollback restores such a snapshot

The overrides sit on top of .env: ``reload_env()`` reads .env (override=True, as the agents always did) and then
applies them, so an agent reload never silently drops a value saved here. Removing an override returns the key to
whatever .env (or the code default) says. A save is validated completely before anything is written; the files are
replaced atomically; if applying the new values fails, the previous files are put back.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import secrets as _secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ai.settings import ENV_PATH, PROJECT_ROOT
from tools import violet_sources as _sources

logger = logging.getLogger("violet.control")

ROLES = (("CHAT", "ChatAgent（聊天与主动发消息）"), ("MEMORY", "MemoryAgent（记忆）"))
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,119}$")
HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
PROMPT_DIRS = {"chat": PROJECT_ROOT / "persona" / "chat_prompt_versions"}


@dataclass
class Setting:
    key: str
    label: str
    group: str
    kind: str                       # url | secret | model | float | int | bool | hhmm | prompt_version | choice | text
    #                                 | timezone
    effect: str                     # now | restart
    help: str = ""
    default: Any = None
    min: float | None = None
    max: float | None = None
    optional: bool = False          # empty value allowed (model fallback; text: "" = say nothing)
    target: str = "env"             # env | proactive (proactive_config.json) | prompt
    path: tuple = field(default_factory=tuple)
    choices: tuple = ()             # choice: ((value, label), ...)

    def public(self) -> dict[str, Any]:
        out = {k: getattr(self, k) for k in ("key", "label", "group", "kind", "effect", "help", "default", "min", "max",
                                              "optional")}
        out["common"] = self.key in COMMON_KEYS
        if self.kind == "prompt_version":
            out["choices"] = prompt_versions(self.key.split(".")[1])
        elif self.kind == "choice":
            out["choices"] = [{"value": v, "label": label} for v, label in self.choices]
        return out


def _agent_settings() -> list[Setting]:
    out = []
    for role, label in ROLES:
        default_temp = 0.85 if role == "CHAT" else 0.2
        out += [
            Setting(f"{role}_LLM_MODEL", f"{label} 模型", "models", "model", "now", "模型标识，按中转服务里的名字填写"),
            Setting(f"{role}_LLM_FALLBACK_MODEL", f"{label} 备用模型", "models", "model", "now",
                    "主模型重试用完后各试一次；留空表示不用", optional=True),
            Setting(f"{role}_LLM_MODEL_TEMPERATURE", f"{label} 温度", "models", "float", "now",
                    "代码里只有温度这一个可调的采样参数；max_tokens / reasoning_effort 没有按 Agent 发送", default_temp, 0.0, 2.0),
        ]
    return out


SETTINGS: list[Setting] = [
    # 1. models — 模型与接口
    Setting("LLM_API_URL", "API 地址", "models", "url", "now", "OpenAI 兼容接口，例如 https://relay.example/v1"),
    Setting("LLM_API_KEY", "API Key", "models", "secret", "now", "只能替换，不能查看；保存后立即用于新的调用"),
    Setting("VIOLET_LLM_PROVIDER", "模型服务商（用于缓存）", "models", "choice", "now",
            "自动识别按模型名启用对应服务商的提示词缓存路由；中转站不识别时会自动回退", "auto",
            choices=(("auto", "自动识别"), ("openai", "OpenAI（GPT）"), ("grok", "xAI（Grok）"), ("deepseek", "DeepSeek"),
                     ("claude", "Claude"), ("gemini", "Google（Gemini）"), ("other", "其他"))),
    *_agent_settings(),
    Setting("VIOLET_DECISION_MODEL", "前置决断 / 故事大纲模型", "models", "model", "now",
            "可选：单独指定更快的模型负责故事大纲与前置决断；留空则复用 Memory / Chat 模型", optional=True),
    Setting("VISION_LLM_MODEL", "识图模型", "models", "model", "now",
            "看懂发来的图片与表情包用的模型；留空 = 和 Chat 共用", optional=True),
    Setting("VIOLET_MODEL_QQ", "QQ 专用聊天模型", "models", "model", "now",
            "留空 = 用 Chat 模型；填写后 QQ 渠道单独使用此模型", optional=True),
    Setting("VIOLET_MODEL_WECHAT", "微信专用聊天模型", "models", "model", "now",
            "留空 = 用 Chat 模型；填写后微信渠道单独使用此模型", optional=True),
    Setting("VIOLET_MODEL_TELEGRAM", "Telegram 专用聊天模型", "models", "model", "now",
            "留空 = 用 Chat 模型；填写后 Telegram 渠道单独使用此模型", optional=True),
    Setting("LLM_REQUEST_TIMEOUT_SECONDS", "单次请求超时（秒）", "models", "float", "now", "", 90.0, 5, 600),
    Setting("LLM_MAX_RETRY_ATTEMPTS", "最多尝试次数", "models", "int", "now", "包括第一次", 3, 1, 6),

    # 2. chat — 聊天与行为
    Setting("prompt.chat", "Chat 提示词版本", "chat", "prompt_version", "now",
            "留空 = 用默认提示词；选择版本则使用 persona/chat_prompt_versions 中的对应文件", target="prompt"),
    Setting("DEBOUNCE_NORMAL", "等对方说完再回（秒）", "chat", "float", "now",
            "对方连发几条时，最后一条之后等多久再一起处理", 5.0, 0, 120),
    Setting("DEBOUNCE_EXTRA", "对方像没说完时多等（秒）", "chat", "float", "now", "", 10.0, 0, 300),
    Setting("VIOLET_SIMULATE_TYPING", "模拟打字间隔", "chat", "bool", "now", "多条消息之间按长度自然停顿", True),
    Setting("VIOLET_REPLY_MAX_MESSAGES", "每次回复最多几条消息", "chat", "int", "now",
            "0 = 不限；设为 N 时超出部分并入第 N 条，图片和表情包不计在内", 0, 0, 20),
    Setting("VIOLET_REPLY_RECHECK", "写回复时收到新消息则合并重回", "chat", "bool", "now",
            "避免交叉回复；用过工具的回复照常发出", True),
    Setting("VIOLET_REPLY_INTERRUPT", "分段发送中途对方说话则停下余下几条", "chat", "bool", "now",
            "已发出的照常保留，未发出的改在下一轮结合新消息回复", True),
    Setting("VIOLET_OWN_PERSONA_FRAME", "整段人设按其自身说话方式", "chat", "bool", "now",
            "整段自定义人设只附带诚实与格式规则，不叠套 Violet 陪聊习惯", True),
    Setting("VIOLET_AI_NATURAL", "AI 人设使用模型原生表达", "chat", "bool", "now",
            "使用 AI 人设时不额外施加陪聊口癖限制", True),
    Setting("VIOLET_CONTEXT_HISTORY_TURNS", "聊天历史保留轮数", "chat", "int", "now", "同一方连发算一轮", 24, 0, 60),
    Setting("VIOLET_MOOD", "模型自主情绪", "chat", "bool", "now",
            "由角色自己通过 note_feeling 判断情绪变化，并按时间自然平复（无关键词猜情绪）", True),
    Setting("VIOLET_FOLLOW_UP_CHECK", "少追问保护", "chat", "bool", "now",
            "用户明确要求少追问时，若回复仍以提问结尾则重写一次", True),
    Setting("VIOLET_IDENTITY_POLICY", "私聊身份沉浸度", "chat", "choice", "now",
            "控制非 AI 人设在私聊中对待 AI 身份与自拍口吻的方式（AI 人设始终按自身设定回应）", "immersive",
            choices=(("immersive", "完全沉浸（默认）"), ("in_character", "柔和回避"), ("transparent", "透明声明"))),
    Setting("VIOLET_PERSONA_REPLY_GUARD", "回复硬性安全检查", "chat", "choice", "now",
            "检查草稿泄露、未发图却声称已发、禁写设定与身份政策红线", "enforce",
            choices=(("enforce", "发现红线即改写"), ("flag", "只记录"), ("off", "关闭"))),
    Setting("VIOLET_FALLBACK_REPLY", "出错时的兜底回复", "chat", "text", "now",
            "整轮调用失败时发给对方的一句话；留空 = 静默不发",
            "我这边刚刚卡了一下，没接上你的话，你再说一次好不好", optional=True),

    # 3. proactive — 主动联系与记忆
    Setting("proactive.enabled", "主动联系", "proactive", "bool", "now",
            "关闭后不再主动找对方（约定的提醒不受影响）", True, target="proactive", path=("enabled",)),
    Setting("proactive.quiet_start", "静默时段开始", "proactive", "hhmm", "now",
            "静默时段内不主动发消息", "01:00", target="proactive", path=("quiet_hours", "start")),
    Setting("proactive.quiet_end", "静默时段结束", "proactive", "hhmm", "now", "", "08:00",
            target="proactive", path=("quiet_hours", "end")),
    Setting("proactive.daily_limit", "每天最多主动几次", "proactive", "int", "now", "", 3, 0, 100,
            target="proactive", path=("daily_message_limit",)),
    Setting("proactive.after_user_minutes", "对方说话后至少隔多久（分钟）", "proactive", "int", "now", "", 90, 0, 1440,
            target="proactive", path=("min_minutes_after_user_message",)),
    Setting("proactive.between_minutes", "两次主动之间至少隔多久（分钟）", "proactive", "int", "now", "", 180, 0, 1440,
            target="proactive", path=("min_minutes_between_proactive_messages",)),
    Setting("proactive.max_cold_streak", "连续未回几次后先等待", "proactive", "int", "now", "", 2, 1, 10,
            target="proactive", path=("max_cold_streak",)),
    Setting("VIOLET_PHONE_CONTEXT", "主动联系前看一眼手机状态", "proactive", "bool", "now",
            "接入手机 MCP 后，用于睡眠勿扰判断；是否将手机状态写入提示词由下方「手机感知参与度」决定", True),
    Setting("VIOLET_PHONE_SENSING_MODE", "手机感知参与度", "proactive", "choice", "now",
            "控制手机 MCP 状态是否进入聊天与主动提示词；动漫校园模板在自动模式下默认静默勿扰（仅判睡眠/勿扰时机）", "auto",
            choices=(
                ("auto", "跟随人设自动（校园模板静默勿扰，其余低频轻提及）"),
                ("silent_dnd", "静默勿扰（仅判睡眠/勿扰，不写入提示词）"),
                ("light", "低频轻提及（主动联系前参考手机状态）"),
                ("full", "高参与（主动联系与日常聊天都参考）"),
            )),
    Setting("VIOLET_PHONE_EVENTS", "响应手机动静事件", "proactive", "bool", "now",
            "早上首次解锁、到达命名地点等动静触发一次主动判断", True),
    Setting("VIOLET_HOLIDAY_GREETING", "节日与生日祝福", "proactive", "bool", "now",
            "按关系类型在重要节日/生日当天送上祝福，不占日常主动额度", False),
    Setting("VIOLET_PROFILE_STORE_SENSITIVE", "允许记录高敏隐私", "proactive", "bool", "now",
            "默认关闭：不自动存储手机号、身份证、银行卡、精确住址与密码", False),
    Setting("VIOLET_COMMITMENT_DEFAULT_TIME", "提醒默认时刻", "proactive", "hhmm", "now",
            "只说了日期未说时间时默认使用此钟点", "09:00"),

    # 4. world — 日常与故事线
    Setting("VIOLET_LIFE_ENGINE", "角色生活调度器", "world", "bool", "now",
            "总开关：驱动每日日常作息与多幕连续故事线", True),
    Setting("VIOLET_DAILY_LIFE", "每日日常作息", "world", "bool", "now",
            "按日期与人设生成今日普通日常（零模型消耗），聊天和主动联系时自然引用", True),
    Setting("VIOLET_STORY_MODE", "故事线浓度", "world", "choice", "now",
            "跨天多幕连续剧情（AI 与空白人设不启用）", "drama",
            choices=(("off", "关闭（纯平淡日常）"), ("light", "轻起伏（偏写实日常波折）"), ("drama", "小说感（都市/身世/强剧情）"))),
    Setting("VIOLET_STORY_PACE", "故事线推进节奏", "world", "choice", "now",
            "控制伏笔与转折推进速度", "slow",
            choices=(("slow", "慢热（1–3 天自然连载）"), ("normal", "标准（半天–1 天推进）"), ("fast", "快速测试（每 2 轮推进）"))),
    Setting("VIOLET_STORY_BOUNDARY", "故事线内容尺度", "world", "choice", "now",
            "控制故事大纲的内容过滤程度", "relaxed",
            choices=(("relaxed", "自由创作（默认）"), ("standard", "仅拦极端自伤"), ("mild", "温和过滤"))),
    Setting("VIOLET_STORY_ENDING", "故事线结局倾向", "world", "choice", "now",
            "控制故事线的收束方式", "open",
            choices=(("open", "自然发展（默认）"), ("he", "偏向温暖 HE"))),
    Setting("VIOLET_STORY_PREFERENCE", "故事题材偏好 / 避雷", "world", "text", "now",
            "可选：填写偏爱的题材或避雷桥段，留空按人设自由发挥", "", optional=True),
    Setting("VIOLET_DECISION_MODE", "双层回合决断模式", "world", "choice", "now",
            "智能混合（推荐）：普通闲聊零额外调用，仅在活跃故事线命中时启用前置决断", "smart",
            choices=(("smart", "智能混合双层（推荐）"), ("always", "每轮同步双层"), ("off", "关闭前置决断"))),

    # 5. capabilities — 扩展能力与 QQ 社交
    Setting("VIOLET_WEB_ENABLED", "按需联网搜索与阅读", "capabilities", "bool", "now",
            "聊天或群聊需要实时信息时按需搜索并阅读网页", False),
    Setting("VIOLET_WEB_SEARCH_PROVIDER", "搜索服务", "capabilities", "choice", "now",
            "必应直连免安装；SearXNG 为自建开源搜索；博查/Brave 为付费 API", "searxng",
            choices=(("bing", "必应直连（不用安装）"), ("searxng", "SearXNG（自建）"), ("bocha", "博查（付费 API）"),
                     ("brave", "Brave Search（付费 API）"), ("none", "不搜索"))),
    Setting("VIOLET_WEB_SEARXNG_URL", "SearXNG 地址", "capabilities", "url", "now",
            "例如 http://127.0.0.1:18089", optional=True),
    Setting("VIOLET_WEB_SEARCH_ENDPOINT", "搜索 API 自定义地址", "capabilities", "url", "now",
            "仅对博查 / Brave 生效；留空使用官方地址", optional=True),
    Setting("VIOLET_STICKERS", "表情包功能", "capabilities", "bool", "now",
            "聊天中按语义自选已启用的表情包发送", True),
    Setting("VIOLET_STICKER_FILTER", "表情包入库初筛", "capabilities", "choice", "now",
            "自动收藏或批量识别时的初筛方式；管理员手动上传与启用始终放行", "quality",
            choices=(("quality", "仅质量初筛（默认）"), ("off", "关闭过滤"), ("strict", "质量与内容初筛"))),
    Setting("VIOLET_IMAGE_ENABLED", "图片生成与编辑", "capabilities", "bool", "now",
            "关闭时收到的图片仍用识图模型理解，聊天不启用画图工具", False),
    Setting("VIOLET_IMAGE_STYLE", "画图风格", "capabilities", "choice", "now", "", "photo",
            choices=(("photo", "生活照（像手机拍的）"), ("illustration", "插画"), ("anime", "动漫"))),
    Setting("VIOLET_IMAGE_QUALITY", "画图质量", "capabilities", "choice", "now", "", "medium",
            choices=(("low", "低（最快）"), ("medium", "中"), ("high", "高（最慢）"), ("auto", "不指定"))),
    Setting("VIOLET_IMAGE_GEN_MODEL", "画图模型", "capabilities", "model", "now",
            "留空 = 不画图；修改后需通过测试生效", optional=True),
    Setting("VIOLET_IMAGE_GEN_PROTOCOL", "画图接口协议", "capabilities", "choice", "now", "", "openai_images",
            choices=(("openai_images", "图片接口（/images/generations）"),
                     ("responses", "Responses 画图工具（/responses）"),
                     ("chat_completions", "对话接口返回图片"))),
    Setting("VIOLET_IMAGE_DAILY_LIMIT", "每天最多画几张", "capabilities", "int", "now", "", 10, 1, 200),
    Setting("VIOLET_IMAGE_API_URL", "画图专用 API 地址", "capabilities", "url", "now",
            "留空 = 复用模型服务地址", optional=True),
    Setting("VIOLET_IMAGE_API_KEY", "画图专用 API Key", "capabilities", "secret", "now",
            "留空 = 复用模型服务 Key", optional=True),
    Setting("VIOLET_SCHEDULE_ENABLED", "高校课表查询", "capabilities", "bool", "now",
            "允许 Violet 查询录入的学期课表", False),
    Setting("VIOLET_SCHEDULE_CONTEXT", "聊天时参考课表", "capabilities", "bool", "now",
            "聊天时知道你此刻是否在上课", False),
    Setting("VIOLET_SCHEDULE_PROACTIVE", "主动联系避开上课", "capabilities", "bool", "now",
            "上课或考试期间不主动打扰", False),
    Setting("VIOLET_MCP_AUTO_CLASSIFY", "MCP 工具自动分类", "capabilities", "bool", "now",
            "未分类的只读工具自动开放查询，写操作需批准", True),
    Setting("MCP_CALL_RETRIES", "MCP 断线重试次数", "capabilities", "int", "now", "", 1, 0, 5),
    Setting("VIOLET_SOCIAL_ENABLED", "开启 QQ 群聊与陌生人互动", "capabilities", "bool", "now",
            "主推个人 1v1 使用，默认关闭；关闭后只回复主人私聊，不处理群消息与陌生人私聊", False),
    Setting("VIOLET_SOCIAL_PRIVATE", "陌生人私聊策略", "capabilities", "choice", "now",
            "开启 QQ 社交后生效", "off",
            choices=(("off", "不理"), ("known", "只回群里认识的人"), ("all", "谁都回"))),
    Setting("VIOLET_SOCIAL_OBEY_OWNER", "群里听主人的话", "capabilities", "bool", "now",
            "主人在群里让其发言或发表情包时优先响应，仍严格隔离私聊隐私", True),
    Setting("VIOLET_SOCIAL_TOOLS", "群聊允许只读工具", "capabilities", "bool", "now",
            "允许在群聊联网查资料；绝不开放写操作工具", True),
    Setting("VIOLET_SOCIAL_MODEL", "群聊专用模型", "capabilities", "model", "now",
            "留空 = 与 Chat 共用", optional=True),
    Setting("VIOLET_SOCIAL_IDENTITY_POLICY", "群聊与陌生人身份策略", "capabilities", "choice", "now", "", "follow",
            choices=(("follow", "跟随主策略（默认）"), ("transparent", "群聊与陌生人透明声明"))),
    Setting("VIOLET_QZONE_ENABLED", "QQ 空间动态", "capabilities", "bool", "now",
            "开启后偶尔在 QQ 空间发一条角色自己的生活说说", False),

    # 6. system — 系统、日志与更新
    Setting("VIOLET_TIMEZONE", "时区", "system", "timezone", "restart",
            "提醒、静默时段、课表和每日记忆整理按此 IANA 时区计算", "Asia/Shanghai"),
    Setting("VIOLET_STARTUP_MESSAGE", "启动通知", "system", "text", "restart",
            "Violet 启动后发给你的一句话；留空 = 不发", "", optional=True),
    Setting("VIOLET_TRACE", "排查日志", "system", "bool", "now",
            "记录每轮处理链路、工具调用与耗时；排查完毕建议关闭", False),
    Setting("VIOLET_TRACE_CONTENT", "排查日志内容粒度", "system", "choice", "now", "", "short",
            choices=(("short", "记录前 200 字"), ("full", "记录完整内容（最多 2000 字）"), ("none", "不记录内容，只记字数"))),
    Setting("VIOLET_LOG_LEVEL", "日志详细程度", "system", "choice", "restart", "", "INFO",
            choices=(("WARNING", "只记问题"), ("INFO", "标准"), ("DEBUG", "详细（含底层库信息）"))),
    Setting("VIOLET_UPDATE_MODE", "更新方式", "system", "choice", "now", "", "auto",
            choices=(("auto", "自动更新"), ("notify", "自动检查，只提醒"), ("manual", "手动检查"))),
    Setting(_sources.SETTING, "下载来源", "system", "choice", "now",
            "检查更新及一键安装组件时的下载来源", "auto", choices=_sources.CHOICES),
    Setting(_sources.CUSTOM_SETTING, "自定义加速地址", "system", "url", "now",
            "下载来源选“自定义加速地址”时填写前缀 URL", "", optional=True),
]
BY_KEY = {s.key: s for s in SETTINGS}
COMMON_KEYS = frozenset({
    "LLM_API_URL", "LLM_API_KEY", "CHAT_LLM_MODEL", "MEMORY_LLM_MODEL",
    "DEBOUNCE_NORMAL", "VIOLET_SIMULATE_TYPING", "VIOLET_MOOD", "VIOLET_IDENTITY_POLICY",
    "proactive.enabled", "proactive.quiet_start", "proactive.quiet_end", "proactive.daily_limit",
    "VIOLET_PHONE_CONTEXT", "VIOLET_PHONE_SENSING_MODE", "VIOLET_HOLIDAY_GREETING",
    "VIOLET_LIFE_ENGINE", "VIOLET_DAILY_LIFE", "VIOLET_STORY_MODE",
    "VIOLET_WEB_ENABLED", "VIOLET_STICKERS", "VIOLET_IMAGE_ENABLED", "VIOLET_SCHEDULE_ENABLED",
    "VIOLET_SOCIAL_ENABLED", "VIOLET_SOCIAL_OBEY_OWNER",
    "VIOLET_TIMEZONE", "VIOLET_TRACE",
})
GROUPS = {
    "models": "模型与接口",
    "chat": "聊天与行为",
    "proactive": "主动联系与记忆",
    "world": "日常与故事线",
    "capabilities": "扩展能力与 QQ 社交",
    "system": "系统、日志与更新",
}
GROUP_CHANNEL: dict[str, str] = {}
TEXT_MAX = 200
RESET_KEEPS = ("models",)          # "清除所有配置" keeps the model service


def prompt_versions(kind: str) -> list[str]:
    folder = PROMPT_DIRS.get(kind)
    prefix = f"{kind}."
    if not folder or not folder.is_dir():
        return []
    return sorted(p.stem[len(prefix):] for p in folder.glob(f"{prefix}v*.txt"))


def fingerprint(value: str) -> str:
    return "sha256:" + hashlib.sha256(("violet-control:" + value).encode("utf-8")).hexdigest()[:10] if value else ""


class StoreError(RuntimeError):
    """The settings files could not be read safely; nothing was saved."""


class ValidationError(ValueError):
    def __init__(self, problems: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in problems.items()))
        self.problems = problems


def validate(key: str, value: Any) -> Any:
    """The value to store, or ValueError with a reason. None / "" removes the override (back to .env / default)."""
    s = BY_KEY.get(key)
    if s is None:
        raise ValueError("不允许修改这个设置")
    if value is None or (isinstance(value, str) and value.strip() == "" and s.kind not in ("model", "text")):
        return None
    if s.kind == "text":
        value = str(value).strip()
        if not value and not s.optional:
            raise ValueError("不能为空")
        if len(value) > TEXT_MAX or any(ord(c) < 32 for c in value):
            raise ValueError(f"最多 {TEXT_MAX} 个字，只能写一行")
        return value
    if s.kind == "choice":
        value = str(value).strip()
        if value not in {v for v, _label in s.choices}:
            raise ValueError("没有这个选项")
        return value
    if s.kind == "timezone":
        value = str(value).strip()
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}", value) or len(value) > 64:
            raise ValueError("请填写 IANA 时区名称，例如 Asia/Shanghai")
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(value)
        except Exception:
            raise ValueError("没有这个时区（例如 Asia/Shanghai、Europe/London、America/New_York）")
        return value
    if s.kind == "secret":
        value = str(value).strip()
        if len(value) < 8 or len(value) > 512 or any(c.isspace() for c in value):
            raise ValueError("Key 的长度或格式不对")
        return value
    if s.kind == "url":
        value = str(value).strip()
        if not re.match(r"^https?://[^\s/?#@]+(/[^\s?#@]*)?$", value) or len(value) > 300:
            # no query string and no user:password@ -- a credential must never end up in the change history
            raise ValueError("请填写 http:// 或 https:// 开头的地址，不带查询参数，也不能在地址里写用户名或密码")
        if key == _sources.CUSTOM_SETTING:
            checked = _sources.custom_checked(value)
            if not checked:
                raise ValueError("请填写加速站的地址，例如 https://gh.example.com/（不是 github.com 本身）")
            return checked
        return value.rstrip("/")
    if s.kind == "model":
        value = str(value).strip()
        if not value:
            if s.optional:
                return ""
            raise ValueError("模型不能为空")
        if not MODEL_RE.match(value):
            raise ValueError("模型标识只能包含字母、数字和 . _ : / @ + -")
        return value
    if s.kind in ("float", "int"):
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError("请填数字")
        if isinstance(value, bool) or not math.isfinite(number):      # NaN passes every range check; inf has no int
            raise ValueError("请填数字")
        if s.kind == "int":
            if number != int(number):
                raise ValueError("请填整数")
            number = int(number)
        if (s.min is not None and number < s.min) or (s.max is not None and number > s.max):
            raise ValueError(f"范围是 {s.min:g}–{s.max:g}")
        return number
    if s.kind == "bool":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
        raise ValueError("请选择开或关")
    if s.kind == "hhmm":
        value = str(value).strip()
        if not HHMM_RE.match(value):
            raise ValueError("格式是 HH:MM")
        return value
    if s.kind == "prompt_version":
        value = str(value).strip()
        if value not in prompt_versions(key.split(".")[1]):
            raise ValueError("没有这个提示词版本")
        return value
    raise ValueError("未知类型")


def _env_text(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float) and value == int(value):
        return str(int(value))                                   # 4.0 -> "4", as it would be written in .env
    return str(value)


class ControlStore:
    """settings.json / secrets.json / history.jsonl under <data_dir>/control."""

    _lock = threading.RLock()

    def __init__(self, data_dir: str | os.PathLike[str] | None = None):
        base = Path(data_dir or os.environ.get("VIOLET_DATA_DIR") or "./data")
        self.dir = base / "control"
        self.settings_path = self.dir / "settings.json"
        self.secrets_path = self.dir / "secrets.json"
        self.history_path = self.dir / "history.jsonl"

    # -- files
    def _read(self, path: Path, strict: bool = False) -> dict:
        """The file's content. Unreadable: at run time the overrides are skipped (.env stays in effect); when saving
        (strict) nothing is written, so a damaged file is never silently replaced by a partial one."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            pass
        logger.error("control settings file %s is unreadable; .env values stay in effect", path)
        if strict:
            raise StoreError(f"{path.name} 无法读取，为了不覆盖它，这次没有保存")
        return {}

    def _write(self, path: Path, data: dict, secret: bool = False) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{_secrets.token_hex(4)}.tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            if secret:
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    def _restore(self, path: Path, raw: bytes | None, secret: bool = False) -> None:
        """Put a file back exactly as it was (or remove it if it did not exist)."""
        if raw is None:
            path.unlink(missing_ok=True)
            return
        tmp = path.with_name(path.name + f".{_secrets.token_hex(4)}.tmp")
        try:
            tmp.write_bytes(raw)
            if secret:
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    @staticmethod
    def _raw(path: Path) -> bytes | None:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None

    def values(self) -> dict[str, Any]:
        return dict(self._read(self.settings_path).get("values") or {})

    def secret_values(self) -> dict[str, str]:
        return dict(self._read(self.secrets_path).get("values") or {})

    def revision(self) -> int:
        return int(self._read(self.settings_path).get("revision") or 0)

    def history(self, limit: int = 50) -> list[dict]:
        if not self.history_path.exists():
            return []
        rows = []
        for line in self.history_path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        return rows[-limit:][::-1]

    # -- saving
    def save(self, changes: dict[str, Any], actor: str, reason: str = "",
             apply: Callable[[], None] | None = None, snapshot: dict | None = None) -> dict:
        """Validate every change, then write both files, apply and append the history line as one unit: if any step
        fails, both files are put back byte for byte, the previous values are applied again and nothing is recorded."""
        problems, cleaned = {}, {}
        for key, value in (changes or {}).items():
            try:
                cleaned[key] = validate(key, value)
            except ValueError as exc:
                problems[key] = str(exc)
        if problems:
            raise ValidationError(problems)
        with self._lock:
            settings_doc = self._read(self.settings_path, strict=True)
            secrets_doc = self._read(self.secrets_path, strict=True)
            raw_settings, raw_secrets = self._raw(self.settings_path), self._raw(self.secrets_path)
            raw_history = self._raw(self.history_path)
            values = dict(snapshot) if snapshot is not None else dict(settings_doc.get("values") or {})
            secret_values = dict(secrets_doc.get("values") or {})
            previous = dict(secrets_doc.get("previous") or {})
            record = []
            for key, value in cleaned.items():
                s = BY_KEY[key]
                if s.kind == "secret":
                    old = secret_values.get(key)
                    if value is None:
                        secret_values.pop(key, None)
                    else:
                        secret_values[key] = value
                    if old and old != value:
                        previous[key] = ([old] + [p for p in previous.get(key, []) if p != old])[:3]
                    record.append({"key": key, "old": fingerprint(old or ""), "new": fingerprint(value or "")})
                else:
                    old = values.get(key)
                    if value is None:
                        values.pop(key, None)
                    else:
                        values[key] = value
                    record.append({"key": key, "old": old, "new": value})
            if snapshot is not None:                      # rollback: record exactly what differs from before
                old_values = settings_doc.get("values") or {}
                record = [{"key": k, "old": old_values.get(k), "new": values.get(k)}
                          for k in sorted(set(old_values) | set(values)) if old_values.get(k) != values.get(k)]
            revision = int(settings_doc.get("revision") or 0) + 1
            entry = {"revision": revision, "at": int(time.time()), "actor": actor, "reason": (reason or "")[:200],
                     "changes": record, "snapshot": values}
            try:
                self._write(self.settings_path, {"revision": revision, "values": values, "updated_at": int(time.time())})
                self._write(self.secrets_path, {"values": secret_values, "previous": previous}, secret=True)
                if apply is not None:
                    apply()
                with self.history_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except Exception:
                logger.exception("saving control settings failed; the previous settings were put back")
                for path, raw, is_secret in (
                    (self.settings_path, raw_settings, False),
                    (self.secrets_path, raw_secrets, True),
                    (self.history_path, raw_history, False),
                ):
                    try:
                        self._restore(path, raw, secret=is_secret)
                    except Exception:
                        logger.exception("restoring %s failed", path.name)
                if apply is not None:
                    try:
                        apply()
                    except Exception:
                        logger.exception("re-applying the previous control settings failed")
                raise
            return {"revision": revision, "changes": record}

    def rollback(self, revision: int, actor: str, apply: Callable[[], None] | None = None) -> dict:
        """Put back the non-secret settings exactly as they were right after ``revision``. Secrets are not touched."""
        entry = next((h for h in self.history(limit=10_000) if h.get("revision") == revision), None)
        if entry is None:
            raise ValueError("没有这个修改记录")
        snapshot = {k: v for k, v in (entry.get("snapshot") or {}).items() if k in BY_KEY}
        problems = {}
        for key, value in list(snapshot.items()):          # history.jsonl is a file: re-check before trusting it
            try:
                snapshot[key] = validate(key, value)
            except ValueError as exc:
                problems[key] = str(exc)
        if problems:
            raise ValidationError(problems)
        snapshot = {k: v for k, v in snapshot.items() if v is not None}
        return self.save({}, actor, f"回滚到第 {revision} 次修改", apply=apply, snapshot=snapshot)

    def reset(self, actor: str, keep_groups: tuple[str, ...] = RESET_KEEPS,
              apply: Callable[[], None] | None = None) -> dict:
        """0.7.9 (设置 → 清除数据 → 配置): every setting saved on the dashboard back to its default, except the model
        service (address, key, models) so Violet can still talk. Recorded like any save: it can be rolled back."""
        values = self.values()
        snapshot = {k: v for k, v in values.items() if k in BY_KEY and BY_KEY[k].group in keep_groups}
        result = self.save({}, actor, "清除所有配置（恢复默认）", apply=apply, snapshot=snapshot)
        return {**result, "reset": sorted(k for k in values if k not in snapshot)}

    def restore_previous_secret(self, key: str, actor: str, apply: Callable[[], None] | None = None) -> dict:
        """The value before the last replacement. If the dashboard replaced a key that came from .env (no earlier
        dashboard value), "previous" is the .env key: the override is removed (phase 9.0.1)."""
        doc = self._read(self.secrets_path, strict=True)
        previous = (doc.get("previous") or {}).get(key) or []
        current = (doc.get("values") or {}).get(key)
        if previous:
            return self.save({key: previous[0]}, actor, "恢复上一个值", apply=apply)
        if current:
            return self.save({key: None}, actor, "恢复为 .env 里的值", apply=apply)
        raise ValueError("没有可以恢复的旧值")

    # -- applying
    def migrate_installer_v1_prompts(self) -> dict[str, None]:
        """2026-11-18: violet_setup used to seed prompt.chat / prompt.proactive = 'v1' (actor='installer'), which locked
        CHAT_LLM_PROMPT onto the legacy v1 prompt and bypassed chat.v4 / ai_prompt. Clear a 'v1' override once when its
        latest change in history.jsonl was written by 'installer'; keep any choice saved from the dashboard."""
        if not self.settings_path.exists():
            return {}
        doc = self._read(self.settings_path)
        rev = int(doc.get("revision") or 0)
        key_id = str(self.settings_path)
        if _CHECKED_INSTALLER_V1.get(key_id) == rev:
            return {}
        values = doc.get("values") or {}
        candidates = [k for k in ("prompt.chat",) if values.get(k) == "v1"]
        if not candidates:
            _CHECKED_INSTALLER_V1[key_id] = rev
            return {}
        history = self.history(limit=10_000)
        to_clear: dict[str, None] = {}
        for key in candidates:
            last = next((h for h in history
                         if any(isinstance(c, dict) and c.get("key") == key for c in (h.get("changes") or []))), None)
            if last is not None and last.get("actor") == "installer":
                to_clear[key] = None
        if to_clear:
            self.save(to_clear, "migration", "auto: clear installer v1 prompt")
            _CHECKED_INSTALLER_V1[key_id] = self.revision()
        else:
            _CHECKED_INSTALLER_V1[key_id] = rev
        return to_clear

    def environ_values(self) -> dict[str, str]:
        """Environment variable -> value for every override (prompt versions become the prompt text)."""
        out: dict[str, str] = {}
        for key, value in self.values().items():
            s = BY_KEY.get(key)
            if s is None:
                continue
            if s.target == "env":
                out[key] = _env_text(value)
            elif s.target == "prompt":
                kind = key.split(".")[1]
                path = PROMPT_DIRS[kind] / f"{kind}.{value}.txt"
                if path.is_file():
                    out[f"{kind.upper()}_LLM_PROMPT"] = path.read_text(encoding="utf-8")
        for key, value in self.secret_values().items():
            if key in BY_KEY:
                out[key] = value
        return out

    def apply_to_environ(self, environ: dict | None = None) -> None:
        """Set every override. A variable this store set before but no longer overrides goes back to .env, or to
        the value the process had before the first override, or is removed -- never left at the old override."""
        environ = os.environ if environ is None else environ
        try:
            self.migrate_installer_v1_prompts()
        except Exception:
            logger.exception("migrating installer v1 prompt setting failed")
        wanted = self.environ_values()
        with self._lock:
            originals = _ORIGINALS.setdefault(id(environ), {})
            dotenv = None
            for name in [n for n in originals if n not in wanted]:
                if dotenv is None:
                    dotenv = _dotenv_values()
                original = originals.pop(name)
                if name in dotenv:
                    environ[name] = dotenv[name]
                elif original is not None:
                    environ[name] = original
                else:
                    environ.pop(name, None)
            for name, value in wanted.items():
                if name not in originals:
                    originals[name] = environ.get(name)
                environ[name] = value

    def proactive_overrides(self) -> dict:
        out: dict = {}
        for key, value in self.values().items():
            s = BY_KEY.get(key)
            if s is None or s.target != "proactive":
                continue
            node = out
            for part in s.path[:-1]:
                node = node.setdefault(part, {})
            node[s.path[-1]] = value
        return out

    # -- reading for the page
    def describe(self, runtime: dict[str, Any] | None = None) -> list[dict]:
        """Every setting with the value Violet is USING now (phase 9.0.1): ``runtime`` holds what the running objects
        report (agent configs, the scheduler's merged proactive config, the prompt version in use); everything else
        is read from the process environment exactly the way the code reads it (env_float / env_int / env_bool with
        the code default). ``saved`` is the dashboard override, if any."""
        from ai.settings import env_bool, env_float, env_int
        runtime = runtime or {}
        values, secret_values = self.values(), self.secret_values()
        out = []
        for s in SETTINGS:
            row = s.public()
            row["saved"] = values.get(s.key)
            if s.kind == "secret":
                current = os.environ.get(s.key, "")
                row.update(value=None, saved=None, is_set=bool(current), fingerprint=fingerprint(current),
                           source="dashboard" if s.key in secret_values else ("env" if current else "unset"))
            elif s.key in runtime:
                row.update(value=runtime[s.key], source="dashboard" if s.key in values else
                           ("file" if s.target == "proactive" else ("env" if s.target == "prompt" or s.key in os.environ
                                                                    else "default")))
            elif s.target == "env":
                if s.kind == "float":
                    value = env_float(s.key, s.default)
                elif s.kind == "int":
                    value = env_int(s.key, s.default)
                elif s.kind == "bool":
                    value = env_bool(s.key, s.default)
                elif s.kind == "text":
                    value = os.environ[s.key].strip() if s.key in os.environ else s.default   # "" is a real value
                else:
                    value = (os.environ.get(s.key) or "").strip() or s.default
                row.update(value=value, source="dashboard" if s.key in values else
                           ("env" if s.key in os.environ else "default"))
            elif s.target == "prompt":
                row.update(value=values.get(s.key, ""), source="dashboard" if s.key in values else "env")
            else:
                row.update(value=values.get(s.key, s.default), source="dashboard" if s.key in values else "file")
            out.append(row)
        return out


def _dotenv_values() -> dict[str, str]:
    try:
        from dotenv import dotenv_values
        return {k: v for k, v in dotenv_values(ENV_PATH).items() if v is not None}
    except Exception:
        return {}


_DEFAULT_STORE: ControlStore | None = None
_ORIGINALS: dict[int, dict[str, str | None]] = {}     # per environ: value before this module first overrode a name
_CHECKED_INSTALLER_V1: dict[str, int] = {}


def store() -> ControlStore:
    global _DEFAULT_STORE
    data_dir = os.environ.get("VIOLET_DATA_DIR") or "./data"
    if _DEFAULT_STORE is None or Path(data_dir) / "control" != _DEFAULT_STORE.dir:
        _DEFAULT_STORE = ControlStore(data_dir)
    return _DEFAULT_STORE


def apply_overrides() -> None:
    """Put the dashboard's settings on top of the environment (after .env was read). Never raises."""
    try:
        store().apply_to_environ()
    except Exception:
        logger.exception("applying control center settings failed; .env values stay in effect")


def reload_env() -> None:
    """Read .env again (override=True, as before) and put the dashboard's settings back on top."""
    from dotenv import load_dotenv
    load_dotenv(ENV_PATH, override=True)
    apply_overrides()
