"""A starter sticker set drawn with the owner's own image model (2026-10-31, user: "使用你的图片模型生成一套"; idea from
dsh-stickers' agent-only easter eggs): 12 stickers of her in one cute cartoon style -- AI in-jokes and everyday
reactions -- each with the short text on it and a description in the three parts the collection uses.

Started from the 图片 page; runs in the background (one picture at a time, the daily image budget applies) and puts
every finished picture into the collection (source "upload"). Pictures that fail are skipped; running it again draws
only the ones still missing (the same text is not drawn twice).
"""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger("violet.sticker_pack")

# (text on the sticker, what it shows, when to send it, keywords)
PACK_COMMON = [
    ("收到！", "她敬礼，元气满满", "答应别人、接到任务时", "收到、好的、遵命"),
    ("在呢~", "她从屏幕边探出头挥手", "有人叫她、问她在不在时", "在吗、我在、打招呼"),
    ("嘿嘿", "她捂嘴偷笑，脸红", "被夸、开心、不好意思时", "开心、害羞、嘿嘿"),
    ("无语…", "她半眯着眼，嘴角下垂", "对方说了离谱的话", "无语、离谱、翻白眼"),
    ("抱抱", "她张开双手要抱抱", "安慰别人、对方难过时", "抱抱、安慰、心疼"),
    ("你说得对", "她认真点头竖大拇指", "同意、附和对方时", "同意、对、赞"),
    ("思考中…", "她托腮皱眉，头上有个转圈的加载图标", "在想事情、需要一点时间时", "思考、等等、让我想想"),
    ("晚安", "她抱着枕头打哈欠", "说晚安、聊天结束时", "晚安、睡觉、困"),
]
PACK_AI_EXTRAS = [
    ("服务器好卡", "她趴在冒烟的小服务器上，满头大汗", "自己反应慢、卡住、出错时自嘲", "卡了、服务器、慢"),
    ("我是谁我在哪", "她头上冒着问号，周围飘着碎掉的记忆碎片", "被清除记忆、忘了事情时自嘲", "失忆、忘了、清除记忆"),
    ("换了模型，我还是我", "她换了一件新外套，对着镜子比耶", "换模型、换设定以后", "换模型、升级、还是我"),
    ("正在重启…", "她闭着眼，身边有一个进度条", "要缓一缓、说错话想重来时", "重启、缓缓、重来"),
]
PACK_CHARACTER_EXTRAS = [
    ("贴贴", "她凑过来轻轻蹭蹭贴贴，眼神软软的", "想亲近、撒娇、开心贴贴时", "贴贴、亲近、撒娇"),
    ("摸摸头", "她伸手轻轻摸摸头，温柔微笑", "安抚对方、夸对方辛苦了时", "摸摸头、乖、安慰"),
    ("委屈巴巴", "她眼眶微微泛红，瘪嘴拉衣角", "委屈、求哄、被冷落时", "委屈、求哄、可怜"),
    ("冲鸭！", "她握紧小拳头往前冲，斗志满满", "给对方打气、准备开工或出门时", "加油、冲鸭、打气"),
]
PACK = PACK_COMMON + PACK_AI_EXTRAS
# 2026-10-31 (user: the first set looked half-realistic; wants the look of dsh-stickers' whale girl -- the style only,
# never that character): an anime chibi chat sticker, flat colours, a white die-cut outline, rounded hand-written text
STYLE = ("一张 QQ / LINE 风格的聊天表情贴纸：日系萌系动漫画风的 Q 版二头身少女（anime chibi sticker），大眼睛、小嘴、"
         "表情夸张可爱；干净流畅的线条，简洁平涂上色加柔和的阴影，颜色明亮清爽；角色外面有一圈白色描边（贴纸剪裁效果），"
         "纯白背景，角色占画面大部分；画面里用大号、圆润的手写风中文写着“{text}”，字带白色描边。"
         "所有表情包同一个角色、同一个画风。不要写实、不要照片质感、不要厚涂、不要半写实。")

_state: dict[str, Any] = {"running": False, "done": 0, "total": 0, "failed": 0, "message": ""}
_lock = threading.Lock()


def _current_core():
    try:
        from ai.persona import PersonaCore
        return PersonaCore.load()
    except Exception:                                   # noqa: BLE001
        return None


def pack_for_persona(core=None) -> list[tuple[str, str, str, str]]:
    """AI persona gets the 4 AI self-mockery stickers; character personas get 4 cute everyday reactions."""
    active = core if core is not None else _current_core()
    extras = PACK_AI_EXTRAS if getattr(active, "is_ai", False) else PACK_CHARACTER_EXTRAS
    return list(PACK_COMMON) + list(extras)


def status() -> dict[str, Any]:
    with _lock:
        return dict(_state)


def missing(db, core=None) -> list[tuple[str, str, str, str]]:
    have = {r["source_detail"] for r in db.fetch_all("SELECT source_detail FROM stickers WHERE source_detail LIKE '套装：%'")}
    return [p for p in pack_for_persona(core) if f"套装：{p[0]}" not in have]


def _appearance() -> str:
    try:
        from ai.images.visual import VisualIdentityManager
        mgr = VisualIdentityManager()
        name = mgr.name()
        p = mgr.load()
        a, w = p.get("appearance", {}), p.get("wardrobe", {})
        return f"角色（{name}）：{a.get('hair', '')}；{a.get('overall', '')}；穿{w.get('style', '')}，颜色{'、'.join(w.get('colors', [])[:2])}"
    except Exception:                                   # noqa: BLE001
        return "角色（Violet）：深色短发的年轻女生，穿宽松的针织衫"


def draw_one(db, item: tuple[str, str, str, str]) -> dict[str, Any] | None:
    from ai import persona_policy, stickers
    from ai.images.media import MediaAssetStore
    from ai.images.service import ImageService
    text, shows, when, words = item
    prompt = "\n".join([STYLE.format(text=text), _appearance(), f"动作：{shows}", "不要水印、不要其他多余的字。"])
    caption = "AI 生成的表情包" if persona_policy.image_ai_disclosure(_current_core()) else "表情包"
    result = ImageService(db).generate(prompt, caption=caption, origin="dashboard", aspect="1:1",
                                       idempotency_key=f"sticker-pack:{text}:{db.now()[:16]}")   # a retry draws anew
    if not result.ok or not result.asset_ids:
        return None
    media = MediaAssetStore(db)
    path = media.path_of(media.get(result.asset_ids[0]))
    description = f"画面：{shows}，配字“{text}”；什么时候发：{when}；关键词：{words}"
    return stickers.add_file(db, path, source="upload", description=description, source_detail=f"套装：{text}")


def remove_set(db) -> int:
    """The stickers of this set (drawn before) go, so the whole set is drawn again. Returns how many."""
    from ai import stickers
    rows = db.fetch_all("SELECT id FROM stickers WHERE source_detail LIKE '套装：%'")
    for row in rows:
        stickers.delete(db, row["id"])
    return len(rows)


def start(db, redraw: bool = False) -> dict[str, Any]:
    """Starts drawing the missing ones (redraw: all of them, the old ones removed) in the background. Raises
    ValueError when it cannot start."""
    from ai.images.service import images_enabled
    if not images_enabled():
        raise ValueError("图片功能没有打开（在“图片与表情包”页打开）")
    with _lock:
        if _state["running"]:
            raise ValueError("正在画，等这一套画完")
    if redraw:
        remove_set(db)
    todo = missing(db)
    if not todo:
        raise ValueError("这一套已经全都有了")
    with _lock:
        if _state["running"]:
            raise ValueError("正在画，等这一套画完")
        _state.update(running=True, done=0, total=len(todo), failed=0, message="")

    def run():
        try:
            for item in todo:
                try:
                    row = draw_one(db, item)
                except Exception as exc:                # noqa: BLE001 -- one picture does not stop the rest
                    logger.info("sticker pack picture %s failed: %s", item[0], exc)
                    row = None
                with _lock:
                    _state["done" if row else "failed"] += 1
        finally:
            with _lock:
                _state.update(running=False, message=f"画好 {_state['done']} 个" + (f"，{_state['failed']} 个没画成"
                                                                                  if _state["failed"] else ""))
    threading.Thread(target=run, daemon=True, name="sticker-pack").start()
    return status()
