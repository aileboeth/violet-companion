/**
 * View 2: Persona & World — 3D Tilt Persona Gallery with Shared Element Transition
 * into Persona Detail/Editor, Relationship & Stage, About You, Live Sandbox Chat,
 * and Unified Daily Life + Interactive Story Arc Director.
 */

import { get, post, put } from "../core/api.js";
import { badge, clear, el, emptyState } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { setViewHeader, toast } from "../core/store.js";
import { applyCascade } from "../motion/cascade.js";
import { openFluidMorphModal } from "../motion/morph.js";
import { openSharedDetail } from "../motion/shared.js";
import { attachTiltCards } from "../motion/tilt.js";

export async function renderPersona(root) {
  setViewHeader("人设与世界");
  clear(root);

  let tplData = null;
  let lifeData = null;
  let storyData = null;

  try {
    [tplData, lifeData, storyData] = await Promise.all([
      get("/api/persona/templates"),
      get("/api/life").catch(() => null),
      get("/api/persona/story").catch(() => null),
    ]);
  } catch (err) {
    root.appendChild(emptyState(tr("加载人设数据失败：{0}", err.message)));
    return;
  }

  const templates = [...(tplData.templates || [])];
  const activeKey =
    (tplData.current && typeof tplData.current === "object" ? tplData.current.template : tplData.current) ||
    (tplData.in_effect && tplData.in_effect.template) ||
    tplData.current_template ||
    "violet";
  if (tplData.custom && tplData.custom.exists && !templates.some((t) => t.key === "custom")) {
    templates.push({
      key: "custom",
      title: tplData.custom.title || tplData.custom.name || tr("自定义人设"),
      summary: tplData.custom.summary || tr("你创建的自定义角色设定"),
    });
  }
  const rel = tplData.relationship || {};
  const about = (tplData.about && tplData.about.fields) || {};

  // 1. Persona Template Gallery — Click any card for Shared Element Transition (Interaction #3)
  const customPill = el(
    "button",
    {
      type: "button",
      className: "v-pill v-pill-primary",
      onClick: (ev) => openCustomPersonaMorph(ev.currentTarget, () => renderPersona(root)),
    },
    tr("新建自定义人设"),
  );

  const gallery = el("div", { className: "v-grid v-grid-auto" });
  for (const tpl of templates) {
    const isActive = tpl.key === activeKey;
    const card = el(
      "article",
      {
        className: `v-card v-card-interactive ${isActive ? "v-card-featured" : ""}`,
        dataset: { tilt: "1", personaKey: tpl.key },
        onClick: (ev) =>
          openPersonaSharedDetail(ev.currentTarget, tpl, isActive, () => renderPersona(root)),
      },
      el(
        "div",
        { className: "v-row-between" },
        el("h3", { className: "v-card-title" }, tpl.title || tpl.name || tpl.key),
        isActive ? badge(tr("使用中"), "ok") : badge(tpl.key),
      ),
      el("p", { className: "v-card-sub", style: { marginTop: "8px" } }, tpl.summary || tr("点击展开人设详情与切换选项")),
      tpl.relation && tpl.relation.label
        ? el("div", { style: { marginTop: "12px" } }, badge(tpl.relation.label, "accent"))
        : null,
    );
    gallery.appendChild(card);
  }

  root.appendChild(
    el(
      "section",
      { className: "v-col" },
      el(
        "div",
        { className: "v-row-between" },
        el(
          "div",
          null,
          el("h2", { className: "v-card-title", style: { fontSize: "17px" } }, tr("人设库")),
          el("p", { className: "v-card-sub" }, tr("点击任意人设卡片平滑展开详情、切换策略与试聊")),
        ),
        customPill,
      ),
      gallery,
    ),
  );

  // 2. Relationship & About You (2-col)
  root.appendChild(
    el(
      "section",
      { className: "v-grid v-grid-2" },
      buildRelationshipCard(tplData, rel, () => renderPersona(root)),
      buildAboutCard(about, () => renderPersona(root)),
    ),
  );

  // 3. Unified Daily Life & Interactive Story Arc Director + Sandbox Chat
  root.appendChild(
    el(
      "section",
      { className: "v-grid v-grid-2" },
      buildWorldStoryCard(lifeData, storyData, () => renderPersona(root)),
      buildSandboxCard(),
    ),
  );

  attachTiltCards(root);
  applyCascade(root, { selector: ".v-card", stepMs: 36 });
}

function openPersonaSharedDetail(sourceCard, tpl, isActive, reload) {
  openSharedDetail({
    sourceCard,
    title: tpl.title || tpl.name || tpl.key,
    subtitle: tpl.summary || tpl.key,
    maxWidth: 680,
    renderDetail: (body, { close }) => {
      const memMode = el(
        "select",
        { className: "v-select" },
        el("option", { value: "keep" }, tr("保留现有记忆")),
        el("option", { value: "clear" }, tr("清空当前记忆（会先归档备份）")),
      );
      const switchBtn = el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-primary",
          onClick: async () => {
            switchBtn.disabled = true;
            try {
              await post("/api/persona/switch", { template: tpl.key, memory: memMode.value });
              toast(tr("已切换人设"), "ok");
              close();
              reload();
            } catch (err) {
              toast(err.message, "err");
            } finally {
              switchBtn.disabled = false;
            }
          },
        },
        isActive ? tr("重新应用此人设") : tr("切换到此人设"),
      );
      const syncBtn = isActive
        ? el(
            "button",
            {
              type: "button",
              className: "v-btn v-btn-soft",
              onClick: async () => {
                try {
                  await post("/api/persona/sync-template", {});
                  toast(tr("已同步模板最新设定"), "ok");
                  reload();
                } catch (err) {
                  toast(err.message, "err");
                }
              },
            },
            tr("同步最新模板"),
          )
        : null;

      body.append(
        el(
          "div",
          { className: "v-col" },
          el("div", { className: "v-row" }, isActive ? badge(tr("当前人设"), "ok") : badge(tr("候选人设")), badge(tpl.key)),
          tpl.summary ? el("p", { style: { margin: 0 } }, tpl.summary) : null,
          el(
            "div",
            { className: "v-field" },
            el("label", { className: "v-label" }, tr("切换时的记忆处理")),
            memMode,
          ),
          el("div", { className: "v-row" }, switchBtn, syncBtn),
        ),
      );
    },
  });
}

function openCustomPersonaMorph(triggerEl, reload) {
  openFluidMorphModal({
    triggerEl,
    title: tr("新建自定义人设"),
    width: 600,
    height: 520,
    renderBody: (body, { close }) => {
      const nameIn = el("input", { className: "v-input", placeholder: tr("例如：林晚 / 温柔学姐") });
      const summaryIn = el("input", { className: "v-input", placeholder: tr("一句话简介") });
      const promptIn = el("textarea", {
        className: "v-textarea",
        style: { minHeight: "190px" },
        placeholder: tr("直接粘贴你的整段角色设定提示词…"),
      });
      const saveBtn = el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-primary",
          onClick: async () => {
            if (!nameIn.value.trim() || !promptIn.value.trim()) {
              toast(tr("请填写名称和人设提示词"), "err");
              return;
            }
            saveBtn.disabled = true;
            try {
              await post("/api/persona/custom", {
                name: nameIn.value.trim(),
                summary: summaryIn.value.trim(),
                prompt: promptIn.value.trim(),
              });
              toast(tr("自定义人设已创建"), "ok");
              close();
              reload();
            } catch (err) {
              toast(err.message, "err");
            } finally {
              saveBtn.disabled = false;
            }
          },
        },
        tr("创建人设"),
      );

      body.append(
        el(
          "div",
          { className: "v-col" },
          el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("角色名称")), nameIn),
          el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("简介（可选）")), summaryIn),
          el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("完整设定提示词")), promptIn),
          el("div", { className: "v-row" }, saveBtn),
        ),
      );
    },
  });
}

function buildRelationshipCard(tplData, rel, reload) {
  const options = tplData.relationships || [
    { key: "close", label: "亲近（默认）" },
    { key: "friend", label: "朋友" },
    { key: "partner", label: "恋人" },
    { key: "family", label: "家人" },
  ];
  const kindSel = el(
    "select",
    { className: "v-select" },
    ...options.map((o) => el("option", { value: o.key, selected: o.key === rel.kind }, o.label)),
  );
  const callIn = el("input", { className: "v-input", value: rel.call || "", placeholder: tr("例如：小周 / 哥哥 / 留空") });
  const stageSel = el(
    "select",
    { className: "v-select" },
    el("option", { value: "" }, tr("自动演进（按聊天天数）")),
    el("option", { value: "0" }, tr("阶段 0 · 初识")),
    el("option", { value: "1" }, tr("阶段 1 · 熟悉")),
    el("option", { value: "2" }, tr("阶段 2 · 亲近")),
    el("option", { value: "3" }, tr("阶段 3 · 默契")),
    el("option", { value: "4" }, tr("阶段 4 · 深度羁绊")),
  );
  if (tplData.stage && tplData.stage.pinned != null) {
    stageSel.value = String(tplData.stage.pinned);
  }

  const saveRel = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: async () => {
        try {
          await post("/api/persona/relationship", { kind: kindSel.value, call: callIn.value.trim() });
          await post("/api/persona/stage", { stage: stageSel.value === "" ? null : Number(stageSel.value) });
          toast(tr("关系与阶段已更新"), "ok");
          reload();
        } catch (err) {
          toast(err.message, "err");
        }
      },
    },
    tr("保存关系设定"),
  );

  return el(
    "div",
    { className: "v-card", dataset: { tilt: "1" } },
    el("div", { className: "v-card-head" }, el("div", null, el("h3", { className: "v-card-title" }, tr("关系与阶段")), el("p", { className: "v-card-sub" }, tr("决定她的称呼、亲密边界与语气演进")))),
    el(
      "div",
      { className: "v-card-body" },
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("你们的关系")), kindSel),
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("对你的称呼")), callIn),
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("熟悉阶段锁定")), stageSel),
      el("div", { className: "v-card-foot" }, saveRel),
    ),
  );
}

function buildAboutCard(about, reload) {
  const nameIn = el("input", { className: "v-input", value: about.name || "", placeholder: tr("你的称呼") });
  const genderSel = el(
    "select",
    { className: "v-select" },
    el("option", { value: "" }, tr("不指定")),
    el("option", { value: "male", selected: about.gender === "male" }, tr("男")),
    el("option", { value: "female", selected: about.gender === "female" }, tr("女")),
    el("option", { value: "other", selected: about.gender === "other" }, tr("其他")),
  );
  const bdayIn = el("input", { className: "v-input", value: about.birthday || "", placeholder: "YYYY-MM-DD / MM-DD" });
  const cityIn = el("input", { className: "v-input", value: about.city || "", placeholder: tr("常住城市") });
  const hobbiesIn = el("input", { className: "v-input", value: about.hobbies || "", placeholder: tr("兴趣爱好") });

  const saveBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: async () => {
        try {
          await put("/api/persona/about", {
            name: nameIn.value.trim(),
            gender: genderSel.value,
            birthday: bdayIn.value.trim(),
            city: cityIn.value.trim(),
            hobbies: hobbiesIn.value.trim(),
          });
          toast(tr("个人信息已保存"), "ok");
          reload();
        } catch (err) {
          toast(err.message, "err");
        }
      },
    },
    tr("保存关于你"),
  );

  return el(
    "div",
    { className: "v-card", id: "pl-about", dataset: { tilt: "1" } },
    el("div", { className: "v-card-head" }, el("div", null, el("h3", { className: "v-card-title" }, tr("关于你")), el("p", { className: "v-card-sub" }, tr("让她在自然聊天和生日祝福中记住你的基本情况")))),
    el(
      "div",
      { className: "v-card-body" },
      el("div", { className: "v-grid v-grid-2" },
        el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("名字")), nameIn),
        el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("性别")), genderSel),
      ),
      el("div", { className: "v-grid v-grid-2" },
        el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("生日")), bdayIn),
        el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("城市")), cityIn),
      ),
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("兴趣爱好")), hobbiesIn),
      el("div", { className: "v-card-foot" }, saveBtn),
    ),
  );
}

function buildWorldStoryCard(lifeData, storyData, reload) {
  const activeArc = storyData && storyData.active;
  const events = (lifeData && lifeData.events) || [];
  const cfg = (storyData && storyData.config) || {};

  const advanceBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: async () => {
        try {
          await post("/api/persona/story/advance", {});
          toast(tr("已推进故事幕次"), "ok");
          reload();
        } catch (err) {
          toast(err.message, "err");
        }
      },
    },
    tr("推进剧情"),
  );
  const newArcBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: async () => {
        try {
          await post("/api/persona/story/new", {});
          toast(tr("已开启新故事线"), "ok");
          reload();
        } catch (err) {
          toast(err.message, "err");
        }
      },
    },
    tr("开启新故事"),
  );
  const resolveBtn = activeArc
    ? el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-ghost v-btn-sm",
          onClick: async () => {
            try {
              await post("/api/persona/story/resolve", {});
              toast(tr("已完结当前故事"), "ok");
              reload();
            } catch (err) {
              toast(err.message, "err");
            }
          },
        },
        tr("完结当前故事"),
      )
    : null;

  const LIFE_SOURCE_LABELS = {
    life_daily: tr("日常表自动生成"),
    story_director: tr("互动故事线"),
    chat: tr("对话记录"),
  };
  const evList = el("div", { className: "v-list" });
  if (events.length) {
    for (const ev of events.slice(0, 5)) {
      const srcLabel = LIFE_SOURCE_LABELS[ev.source] || ev.source || "";
      evList.appendChild(
        el(
          "div",
          { className: "v-item" },
          el(
            "div",
            { className: "v-item-main" },
            el("div", { className: "v-item-title" }, ev.content || ""),
            el("div", { className: "v-item-meta" }, `${(ev.occurred_at || "").slice(0, 16).replace("T", " ")} · ${srcLabel}`),
          ),
        ),
      );
    }
  } else {
    evList.appendChild(emptyState(tr("今日暂无日常事件")));
  }

  return el(
    "div",
    { className: "v-card" },
    el(
      "div",
      { className: "v-card-head" },
      el(
        "div",
        null,
        el("h3", { className: "v-card-title" }, tr("日常作息与互动故事线")),
        el("p", { className: "v-card-sub" }, tr("统一由日常表与多幕故事导演驱动")),
      ),
      badge(cfg.mode || "drama", "accent"),
    ),
    el(
      "div",
      { className: "v-card-body" },
      activeArc
        ? el(
            "div",
            { className: "v-item" },
            el(
              "div",
              { className: "v-item-main" },
              el("div", { className: "v-item-title" }, activeArc.title || tr("进行中的故事线")),
              el("div", { className: "v-item-meta" }, activeArc.open_hook || activeArc.premise || ""),
            ),
            badge(activeArc.status_label || activeArc.status || "active", "ok"),
          )
        : el("div", { className: "v-empty", style: { flex: "none", minHeight: "64px" } }, tr("当前没有进行中的故事线")),
      el("div", { className: "v-row" }, activeArc ? advanceBtn : null, newArcBtn, resolveBtn),
      el(
        "div",
        { style: { marginTop: "4px" } },
        el("div", { className: "v-label" }, tr("近期日常动态")),
        el("div", { className: "v-help" }, tr("按人设日常表零调用补齐近两日作息，非旧缓存")),
      ),
      evList,
    ),
  );
}

function buildSandboxCard() {
  const feed = el("div", { className: "v-chat-feed", style: { flex: "1", minHeight: "200px" } }, emptyState(tr("在沙盒中试聊一句，不会写入正式记忆")));
  const input = el("input", { className: "v-input", placeholder: tr("输入一句试聊内容…") });
  const send = async () => {
    const text = input.value.trim();
    if (!text) return;
    if (feed.querySelector(".v-empty")) clear(feed);
    feed.appendChild(el("div", { className: "v-bubble v-bubble-user" }, text));
    input.value = "";
    sendBtn.disabled = true;
    try {
      const res = await post("/api/persona/sandbox", { message: text });
      const reply = res.reply || res.content || tr("（无回复）");
      feed.appendChild(el("div", { className: "v-bubble v-bubble-ai" }, reply));
      feed.scrollTop = feed.scrollHeight;
    } catch (err) {
      toast(err.message, "err");
    } finally {
      sendBtn.disabled = false;
    }
  };
  const sendBtn = el("button", { type: "button", className: "v-btn v-btn-primary", onClick: send }, tr("试聊"));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") send();
  });

  return el(
    "div",
    { className: "v-card" },
    el("div", { className: "v-card-head" }, el("div", null, el("h3", { className: "v-card-title" }, tr("人设试聊沙盒")), el("p", { className: "v-card-sub" }, tr("实时预览当前人设的语气与风格")))),
    el(
      "div",
      { className: "v-card-body" },
      feed,
      el("div", { className: "v-card-foot" }, el("div", { style: { flex: "1" } }, input), sendBtn),
    ),
  );
}
