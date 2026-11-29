"""Violet's visual identity and life-consistent scenes (phase 6).

VisualIdentityManager
  persona/visual_profile.json: appearance (no beauty template), wardrobe,
  palette, art style, things to avoid, optional reference images (asset ids in
  the media store), version + history. The dashboard may edit it (a human
  change): every save bumps the version, appends history and is also recorded
  in visual_profile_versions.
  prompt_for(scene) builds the provider-neutral text. Reference images are
  passed only to models whose reference_images capability is verified; other
  models get the text alone (consistency across models is best effort).

scene_for_eve(db, mode, ...) -- built from recorded facts only:
  "life_event"   a happened, virtual life event (by id)        -> historical scene
  "current"      a happened event of the last hours, else an active thread
                 (shown as in progress, never as finished), else a quiet
                 everyday moment marked hypothetical
  "hypothetical" anything else the user imagines -> always marked hypothetical
Plans that have not happened are never drawn as having happened. The image
model only receives text; it cannot touch the life database.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import timedelta
from typing import Any

from ai.memory_model import parse_time
from ai.persona import persona_dir

CAPTION_AI = "AI 生成的插画"
CAPTION_AI_PHOTO = "AI 生成的图片"
CAPTION_PHOTO = "照片"
CAPTION_ILLUSTRATION = "插画"
CAPTION_ANIME = "图片"

# 2026-10-30 (user: 生的图没有规则，很像 AI 生的那种动漫图，尽量靠近现实的情境): VIOLET_IMAGE_STYLE
#   photo (default)  like a life photo taken with a phone, in a real setting and the real time of day
#   illustration     the soft digital illustration of the visual profile (the old default)
#   anime            Japanese anime style
STYLES = ("photo", "illustration", "anime")
STYLE_RULES = {
    "photo": ("像用手机随手拍的真实生活照：真实的光源（窗外天光、台灯、路灯、屏幕光），光线和时间、天气一致；"
              "普通手机镜头的视角和景深，轻微自然噪点，构图自然随性、不刻意摆拍；真实材质（布料褶皱、木纹、纸张、玻璃反光）、"
              "真实生活环境，东西有一点生活气息也没关系；人物神态自然真实，皮肤质感通透自然，不过度磨皮。",
              ["动漫或二次元画风", "插画或 CG 渲染感", "过度磨皮和塑料感", "影棚灯光和商业硬照构图", "过饱和的颜色",
               "水印、文字、相机参数", "真实品牌标志", "画面畸变或多余肢体"]),
    "anime": ("日系动漫画风：干净流畅的线条和通透光影上色，背景是具体的生活场景，光线和时间一致。",
              ["照片级写实", "水印或文字", "真实品牌标志", "画面畸变或多余肢体"]),
}
SHOTS = {
    "selfie": "她用手机前置摄像头自拍：手臂长度的距离，略微俯拍或平视，画面里看得到她身后的真实环境",
    "candid": "像朋友在旁边随手拍下她的样子：她没看镜头或刚转过头，自然的动作",
    "scene": "只拍她眼前的东西或场景（桌上的东西、窗外、路上看到的），画面里没有她本人",
}


# 2026-10-31 (user's server, task 38): the chat model wrote its own English addition -- "non-human digital persona
# ... silver-violet hair ... tasteful anime-inspired illustration" -- and gpt-image followed it, not the life-photo
# style or her appearance. The addition may describe the scene, expression and pose; style words go in photo mode,
# and for a picture of her only explicit non-human / hair-colour overrides go (never normal expression or pose words
# like eyes/face/hair/lips/眼睛/头发).
STYLE_WORDS = re.compile(r"(anime|manga|cartoon|chibi|illustrat|drawing|painting|painted|sketch|cel[- ]?shad|comic|"
                         r"\bcg\b|3d render|render(ed|ing)?|digital art|concept art|artstation|stylized|semi-realistic|"
                         r"watercolou?r|vector|pixel art|动漫|二次元|插画|漫画|卡通|手绘|绘画|画风|水彩|厚涂|立绘|渲染|CG|赛璐璐|Q版)", re.I)
LOOK_WORDS = re.compile(
    r"(non-human|not human|digital (persona|being|avatar|girl)|virtual|hologram|holographic|glowing|"
    r"robot|android|cyborg|fictional|"
    r"(?:silver[- ]?violet|silver|white|pink|blue|purple|green|blonde|red|black|brown)\s+hair|"
    r"(?:发色|银发|白发|蓝发|粉发|紫发|红发|金发|虚拟|数字人|全息|机器人|非人类))",
    re.I,
)

# Exact shipped v1.0.0 visual_profile.json strings for non-destructive migration of existing <data>/control/visual/*.json.
_LEGACY_VISUAL_DEFAULTS: dict[str, Any] = {
    "identity_note": {
        "Violet 是虚拟人物。所有关于她的图片都是 AI 生成的插画，不是照片，也不是摄像头拍摄。",
    },
    "appearance": {
        "overall": {"看起来二十多岁的普通年轻人，神情温和、安静，带一点好奇"},
        "hair": {"深色及肩短发，发尾自然，不做夸张造型"},
        "face": {"五官柔和自然，不刻意修饰，不按任何审美模板美化"},
        "build": {"普通身形，不强调身材"},
    },
    "wardrobe": {
        "style": {"宽松舒适的日常衣服：针织衫、棉质衬衫、帆布外套"},
        "accessories": {"很少：一块旧手表，偶尔一个帆布包"},
    },
}
_LEGACY_AVOID_STRIP = frozenset({"夸张身材或性感化", "影视或游戏角色的样子"})
_LEGACY_AVOID_EXACT = [
    "照片级写实", "相机水印或拍摄参数", "真实品牌标志", "夸张身材或性感化", "影视或游戏角色的样子",
]


def _current_core():
    try:
        from ai.persona import PersonaCore
        return PersonaCore.load()
    except Exception:                                     # noqa: BLE001
        return None


def _image_ai_disclosure(core=None) -> bool:
    from ai import persona_policy
    return persona_policy.image_ai_disclosure(core if core is not None else _current_core())


def clean_extra(text: str, about_her: bool) -> str:
    """The model's addition without conflicting style words (and, for a picture of her, without non-human / hair-colour
    overrides), preserving natural expression and pose descriptions."""
    style = image_style()
    clauses = re.split(r"[,，;；。\n]+", text or "")
    kept = []
    for c in clauses:
        c = c.strip()
        if not c:
            continue
        if style == "photo" and STYLE_WORDS.search(c):
            continue
        if about_her and LOOK_WORDS.search(c):
            continue
        kept.append(c)
    return "，".join(kept)[:300]


FINAL = {"photo": "最终效果：一张真实的手机照片（photorealistic candid smartphone photo, natural light, real skin texture）。"
                  "不是动漫、不是插画、不是 CG（not anime, not illustration, not 3D render）。",
         "anime": "最终效果：日系动漫画风（anime style）。"}


def image_style() -> str:
    value = (os.environ.get("VIOLET_IMAGE_STYLE") or "photo").strip().lower()
    return value if value in STYLES else "photo"


def moment_line(now_iso: str) -> str:
    """The real time of day and season, so the light and the clothes match (a 10 pm picture is not a sunny park)."""
    from datetime import datetime
    try:
        now = datetime.fromisoformat(now_iso[:19])
    except ValueError:
        return ""
    h = now.hour
    part = ("深夜" if h < 5 else "清晨" if h < 8 else "上午" if h < 11 else "中午" if h < 13 else "下午" if h < 17
            else "傍晚" if h < 19 else "晚上" if h < 23 else "深夜")
    season = {12: "冬天", 1: "冬天", 2: "冬天", 3: "春天", 4: "春天", 5: "春天", 6: "夏天", 7: "夏天", 8: "夏天"}.get(
        now.month, "秋天")
    light = {"深夜": "室内灯光或屏幕光，窗外是黑的", "清晨": "清晨偏冷的天光", "晚上": "室内灯光，窗外天黑",
             "傍晚": "傍晚的暖色天光"}.get(part, "白天的自然光")
    return f"时间：{now.month} 月{season}，{part} {now:%H:%M}，{light}；衣服和环境要符合这个季节"


class SceneError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class VisualIdentityManager:
    """2026-11-02 (user: 锦上添花也做): her look belongs to the persona -- Eve or 大肥鱼 drawing a selfie used to come
    out looking like Violet -- and an edit lives in the data folder (the program folder is replaced by every update):
        <data>/control/visual/<memory scope>.json   edited on the persona page
        else the persona template's own "visual" (e.g. dafeiyu: blue hair, whale ears, maid dress) over the shipped one
        else persona/visual_profile.json (the shipped Violet)."""
    FILE = "visual_profile.json"

    def __init__(self, db=None, scope: str | None = None):
        self.db = db
        from ai import memory_scope
        self.scope = memory_scope.clean(scope or memory_scope.current())

    @property
    def shipped_path(self):
        return persona_dir() / self.FILE

    @property
    def path(self):
        from ai.persona_templates import control_dir
        return control_dir() / "visual" / f"{self.scope}.json"

    def persona(self) -> dict[str, Any]:
        """The persona of this scope (its name, and its template's own look if it has one)."""
        from ai import memory_scope
        from ai.persona import PersonaCore
        # 0.7.55: main is not always the main persona's (memory_scope.template_scope) -- a channel of it says whose
        channel = next(iter(memory_scope.channels_of(self.scope)), "")
        try:
            return PersonaCore.load(channel=channel).data
        except Exception:                                 # noqa: BLE001
            return {}

    def name(self) -> str:
        return str((self.persona().get("identity") or {}).get("name") or "Violet")

    def _shipped_baseline(self) -> dict[str, Any]:
        data = json.loads(self.shipped_path.read_text(encoding="utf-8"))
        own = self.persona().get("visual")
        if isinstance(own, dict):
            for key, value in own.items():
                data[key] = {**data[key], **value} if isinstance(value, dict) and isinstance(data.get(key), dict) else value
        return data

    def _migrate_legacy_profile(self, data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Non-destructively migrate exact v1.0.0 shipped defaults in <data>/control/visual/<scope>.json.
        Any field edited by the user is preserved untouched."""
        baseline = self._shipped_baseline()
        changed: list[str] = []
        if data.get("identity_note") in _LEGACY_VISUAL_DEFAULTS["identity_note"]:
            data["identity_note"] = baseline.get("identity_note", data["identity_note"])
            changed.append("identity_note")
        for group in ("appearance", "wardrobe"):
            legacy_map = _LEGACY_VISUAL_DEFAULTS.get(group, {})
            section = data.get(group)
            base_sec = baseline.get(group)
            if isinstance(section, dict) and isinstance(base_sec, dict):
                sec_changed = False
                for field_key, legacy_vals in legacy_map.items():
                    if section.get(field_key) in legacy_vals and field_key in base_sec:
                        section[field_key] = base_sec[field_key]
                        sec_changed = True
                if sec_changed:
                    changed.append(group)
        history = data.get("history") if isinstance(data.get("history"), list) else []
        art_user_edited = any(
            isinstance(h, dict)
            and "art_style" in (h.get("fields") or [])
            and not str(h.get("actor") or "").startswith("system")
            for h in history
        )
        art_style = data.get("art_style")
        if isinstance(art_style, dict) and not art_user_edited:
            avoid = art_style.get("avoid")
            if isinstance(avoid, list):
                if avoid == _LEGACY_AVOID_EXACT:
                    art_style["avoid"] = list((baseline.get("art_style") or {}).get("avoid") or [])
                    changed.append("art_style")
                elif any(item in _LEGACY_AVOID_STRIP for item in avoid):
                    art_style["avoid"] = [item for item in avoid if item not in _LEGACY_AVOID_STRIP]
                    changed.append("art_style")
        return data, changed

    def _persist_migrated(self, data: dict[str, Any], changed: list[str]) -> None:
        old_version = str(data.get("version", "1.0.0"))
        major, minor, *_ = (old_version.split(".") + ["0", "0"])
        try:
            data["version"] = f"{major}.{int(minor) + 1}.0"
        except ValueError:
            data["version"] = "2.0.0"
        history = list(data.get("history") or [])
        history.append({
            "version": data["version"],
            "changed_at": (self.db.now() if self.db else "")[:19],
            "actor": "system:migration",
            "note": "自动迁移旧版默认视觉限制字段（保留用户手改项）",
            "fields": sorted(changed),
        })
        data["history"] = history[-50:]
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            return
        if self.db is not None:
            try:
                self.db.execute(
                    "INSERT INTO visual_profile_versions (version, sha256, content, actor, note, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (data["version"], self.sha(data), json.dumps(data, ensure_ascii=False), "system:migration",
                     f"[{self.scope}] 自动迁移旧版默认视觉限制字段"[:200], self.db.now()),
                )
            except Exception:                             # noqa: BLE001 -- minimal DBs without the table
                pass

    def load(self) -> dict[str, Any]:
        if self.path.is_file():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            data, changed = self._migrate_legacy_profile(data)
            if changed:
                self._persist_migrated(data, changed)
            return data
        return self._shipped_baseline()

    def sha(self, data: dict[str, Any] | None = None) -> str:
        raw = json.dumps(data or self.load(), ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def reference_asset_ids(self) -> list[int]:
        return [int(i) for i in self.load().get("reference_images") or [] if str(i).isdigit()]

    def prompt_for(self, scene: dict[str, Any], extra: str = "", shot: str | None = None) -> str:
        p = self.load()
        a, w, s = p.get("appearance", {}), p.get("wardrobe", {}), p.get("art_style", {})
        style = image_style()
        shot = shot if shot in SHOTS else None
        lines = [f"画面：{scene['description']}" + ("（这是想象的画面，不是真实发生的事）" if scene.get("hypothetical") else "")]
        if scene.get("moment"):
            lines.append(scene["moment"])
        if shot:
            lines.append(f"拍法：{SHOTS[shot]}")
        if shot != "scene":
            lines += [f"人物（{self.name()}）：{a.get('overall', '')}；发型：{a.get('hair', '')}；{a.get('face', '')}；"
                      f"{a.get('build', '')}",
                      f"服饰：{w.get('style', '')}；颜色：{'、'.join(w.get('colors', []))}；配饰：{w.get('accessories', '')}"]
        if style == "illustration":
            profile_avoid = list(dict.fromkeys([*(s.get("avoid") or []), "照片级写实"]))
            lines += [f"画风：{s.get('medium', '')}；光线：{s.get('lighting', '')}；构图：{s.get('composition', '')}；"
                      f"整体色调：{'、'.join(p.get('palette', []))}",
                      "这是一张插画，不是照片：不要照片写实效果、相机水印或拍摄参数。避免：" + "、".join(profile_avoid)]
        else:
            rule, base_avoid = STYLE_RULES[style]
            custom_avoid = [x for x in (s.get("avoid") or []) if x and not (style == "photo" and "写实" in x)]
            merged_avoid = list(dict.fromkeys([*base_avoid, *custom_avoid]))
            lines += [f"风格：{rule}", "避免：" + "、".join(merged_avoid)]
        extra = clean_extra(extra, about_her=shot != "scene")
        if extra:
            lines.append(f"情境补充（描述在做什么、在哪里、表情动作；基本设定和画风以上面为准）：{extra}")
        if style in FINAL:
            lines.append(FINAL[style])               # last, so it is what the model reads last
        return "\n".join(lines)


    def update(self, patch: dict[str, Any], actor: str = "dashboard", note: str = "") -> dict[str, Any]:
        allowed = {"appearance", "wardrobe", "palette", "art_style", "reference_images", "identity_note"}
        bad = set(patch) - allowed
        if bad:
            raise ValueError(f"not editable: {', '.join(sorted(bad))}")
        if "reference_images" in patch and not all(str(i).isdigit() for i in patch["reference_images"]):
            raise ValueError("reference_images must be media asset ids")
        data = self.load()
        old_version = str(data.get("version", "1.0.0"))
        major, minor, *_ = (old_version.split(".") + ["0", "0"])
        data.update(patch)
        data["version"] = f"{major}.{int(minor) + 1}.0"
        history = list(data.get("history") or [])
        history.append({"version": data["version"], "changed_at": (self.db.now() if self.db else "")[:19],
                        "actor": actor, "note": note[:200], "fields": sorted(patch)})
        data["history"] = history[-50:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)
        if self.db is not None:
            self.db.execute("INSERT INTO visual_profile_versions (version, sha256, content, actor, note, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (data["version"], self.sha(data), json.dumps(data, ensure_ascii=False), actor,
                             f"[{self.scope}] {note}"[:200],
                             self.db.now()))
        return data


def other_prompt(text: str, now_iso: str = "") -> str:
    """A picture of something else, in the chosen style (2026-10-30: was always "插画风格")."""
    style = image_style()
    moment = moment_line(now_iso) if now_iso and style != "illustration" else ""
    if style == "illustration":
        return text + "\n（插画风格，不要伪装成照片）"
    rule, avoid = STYLE_RULES[style]
    text = clean_extra(text, about_her=False) or text
    return "\n".join(x for x in [f"画面：{text}", moment, f"风格：{rule}", "避免：" + "、".join(avoid), FINAL[style]] if x)


def scene_for_eve(db, mode: str = "current", life_event_id: int | None = None, imagined: str | None = None,
                  recent_hours: float = 12) -> dict[str, Any]:
    scene = _scene(db, mode, life_event_id, imagined, recent_hours)
    if image_style() != "illustration":                # 2026-10-30: the light and the season of that moment
        at = db.now()
        if scene.get("life_event_id") and scene["kind"] == "life_event":
            from ai.life_store import LifeStore
            event = LifeStore(db).event(scene["life_event_id"]) or {}
            at = str(event.get("occurred_at") or at)
        scene["moment"] = moment_line(at)
    return scene


def _scene(db, mode: str, life_event_id: int | None, imagined: str | None, recent_hours: float) -> dict[str, Any]:
    from ai.life_store import LifeStore
    store = LifeStore(db)
    name = VisualIdentityManager(db).name()
    now = parse_time(db.now())
    if mode == "life_event":
        event = store.event(life_event_id) if life_event_id else None
        if not event or event["status"] != "happened" or not event["is_virtual"] or parse_time(event["occurred_at"]) > now:
            raise SceneError("event_not_happened", "only a recorded, happened life event can be drawn as having happened")
        return {"kind": "life_event", "life_event_id": event["id"], "hypothetical": False,
                "description": f"{name} {event['content']}（{event['occurred_at'][:10]} 发生过的事）"}
    if mode == "hypothetical":
        text = (imagined or "").strip()[:120] or "一个安静的日常时刻"
        return {"kind": "hypothetical", "life_event_id": None, "hypothetical": True, "description": f"{name} {text}"}
    if mode != "current":
        raise SceneError("invalid_scene", f"unknown scene mode {mode!r}")
    recent = [e for e in store.recent_happened(days=recent_hours / 24)
              if now - parse_time(e["occurred_at"]) <= timedelta(hours=recent_hours)]
    if recent:
        event = recent[-1]
        return {"kind": "life_event", "life_event_id": event["id"], "hypothetical": False,
                "description": f"{name} 刚才{event['content']}"}
    return {"kind": "hypothetical", "life_event_id": None, "hypothetical": True,
            "description": f"{name} 在一个安静的日常时刻（没有记录的具体活动，这是想象的画面）"}


def caption_for(scene: dict[str, Any] | None, *, core=None) -> str:
    style = image_style()
    if _image_ai_disclosure(core):
        base = CAPTION_AI if style == "illustration" else CAPTION_AI_PHOTO
    else:
        base = CAPTION_ILLUSTRATION if style == "illustration" else CAPTION_ANIME if style == "anime" else CAPTION_PHOTO
    if scene and scene.get("hypothetical"):
        return f"{base}（想象的画面）"
    return base
