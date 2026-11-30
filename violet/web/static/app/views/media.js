/**
 * View 5: Media — Stickers Gallery (Upload, QQ Sync, Export/Import Pack, Bottom Sheet
 * Description Editor) + Image Generation & Vision Panel (Visual Profile, Paid Test,
 * Assets Gallery with Shared Element Lightbox).
 */

import { del, get, post, put } from "../core/api.js";
import { badge, clear, el, emptyState } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { setViewHeader, toast } from "../core/store.js";
import { applyCascade } from "../motion/cascade.js";
import { openSharedDetail } from "../motion/shared.js";
import { openBottomSheet } from "../motion/sheet.js";
import { attachTiltCards } from "../motion/tilt.js";

let activeSub = "stickers";

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error(tr("读取图片文件失败")));
    reader.readAsDataURL(file);
  });
}

export async function renderMedia(root) {
  setViewHeader("表情与画图");
  clear(root);

  let renderSeq = 0;
  const host = el("div", { className: "v-col" });
  const tabBtns = {};

  const loadSub = async () => {
    const seq = ++renderSeq;
    for (const [k, b] of Object.entries(tabBtns)) {
      b.classList.toggle("is-active", k === activeSub);
    }
    const staging = el("div", { className: "v-col" });
    if (activeSub === "stickers") {
      await renderStickers(staging);
    } else {
      await renderImages(staging);
    }
    if (seq !== renderSeq || !root.isConnected) return;
    clear(host);
    while (staging.firstChild) {
      host.appendChild(staging.firstChild);
    }
    attachTiltCards(host);
    applyCascade(host, { selector: ".v-card, .v-media-card", stepMs: 26 });
  };

  const tabs = el(
    "div",
    { className: "v-tabs" },
    ...[
      ["stickers", "表情包收藏"],
      ["images", "画图与识图"],
    ].map(([k, label]) => {
      const btn = el(
        "button",
        {
          type: "button",
          className: `v-tab ${activeSub === k ? "is-active" : ""}`,
          onClick: () => {
            if (activeSub === k) return;
            activeSub = k;
            loadSub();
          },
        },
        tr(label),
      );
      tabBtns[k] = btn;
      return btn;
    }),
  );

  root.append(tabs, host);
  await loadSub();
}

async function renderStickers(host) {
  let data = null;
  try {
    data = await get("/api/control/stickers");
  } catch (err) {
    host.appendChild(emptyState(tr("加载表情包失败：{0}", err.message)));
    return;
  }

  const items = (data && data.stickers) || [];
  const fileIn = el("input", { type: "file", accept: "image/*", className: "v-input", style: { maxWidth: "240px" } });
  const uploadBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: async () => {
        if (!fileIn.files || !fileIn.files[0]) {
          toast(tr("请先选择图片或 GIF 表情包"), "err");
          return;
        }
        uploadBtn.disabled = true;
        try {
          const dataUrl = await readFileAsDataUrl(fileIn.files[0]);
          await post("/api/control/stickers", { data: dataUrl });
          toast(tr("表情包已上传"), "ok");
          renderStickers(clear(host));
        } catch (err) {
          toast(err.message, "err");
        } finally {
          uploadBtn.disabled = false;
        }
      },
    },
    tr("上传表情包"),
  );
  const qqSyncBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: async () => {
        qqSyncBtn.disabled = true;
        try {
          await post("/api/control/stickers/import-qq", {});
          toast(tr("已触发 QQ 表情同步"), "ok");
          renderStickers(clear(host));
        } catch (err) {
          toast(err.message, "err");
        } finally {
          qqSyncBtn.disabled = false;
        }
      },
    },
    tr("同步 QQ 表情"),
  );
  const packBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-ghost v-btn-sm",
      onClick: async () => {
        packBtn.disabled = true;
        try {
          await post("/api/control/stickers/pack", {});
          toast(tr("已开始绘制预设表情包，稍后刷新查看"), "ok");
        } catch (err) {
          toast(err.message, "err");
        } finally {
          packBtn.disabled = false;
        }
      },
    },
    tr("生成预设表情"),
  );

  host.appendChild(
    el(
      "div",
      { className: "v-card" },
      el(
        "div",
        { className: "v-card-head" },
        el("div", null, el("h3", { className: "v-card-title" }, tr("表情包库（共 {0} 张）", items.length)), el("p", { className: "v-card-sub" }, tr("支持动图多帧语义识别；点击任意表情自定义含义、AI 重识或启停"))),
        el("div", { className: "v-row" }, fileIn, uploadBtn, qqSyncBtn, packBtn),
      ),
      items.length
        ? el(
            "div",
            { className: "v-media-grid" },
            ...items.slice(0, 80).map((s) =>
              el(
                "article",
                {
                  className: "v-media-card",
                  onClick: () => openStickerSheet(s, () => renderStickers(clear(host))),
                },
                el("img", { className: "v-media-thumb", src: `/api/control/stickers/${s.id}/file`, alt: s.description || `#${s.id}`, loading: "lazy" }),
                el("div", { className: "v-media-cap", title: s.description || "" }, s.description || tr("未填写说明")),
              ),
            ),
          )
        : emptyState(tr("收藏夹里还没有表情包")),
    ),
  );
}

function openStickerSheet(sticker, reload) {
  openBottomSheet({
    title: tr("表情包 #{0}", sticker.id),
    subtitle: sticker.source_text || sticker.source || "",
    initialSnap: "expanded",
    renderBody: (body, { close }) => {
      const descIn = el("textarea", {
        className: "v-textarea",
        style: { minHeight: "104px" },
        value: sticker.description || "",
        placeholder: tr("自定义这张表情包的含义、语气与适用场景（例如：无语叹气、开心贴贴、委屈求抱）…"),
      });
      const enCheck = el("input", { type: "checkbox", checked: Boolean(sticker.enabled) });
      const enSwitch = el("label", { className: "v-switch" }, enCheck, el("span", { className: "v-switch-track" }), el("span", { className: "v-switch-thumb" }));
      const saveBtn = el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-primary v-btn-sm",
          onClick: async () => {
            saveBtn.disabled = true;
            try {
              await post(`/api/control/stickers/${sticker.id}`, { description: descIn.value.trim(), enabled: enCheck.checked });
              toast(tr("表情包含义已保存"), "ok");
              close();
              reload();
            } catch (err) {
              toast(err.message, "err");
            } finally {
              saveBtn.disabled = false;
            }
          },
        },
        tr("保存修改"),
      );
      const aiDescBtn = el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-soft v-btn-sm",
          onClick: async () => {
            aiDescBtn.disabled = true;
            try {
              const updated = await post(`/api/control/stickers/${sticker.id}`, { describe: true });
              if (updated && updated.description) {
                descIn.value = updated.description;
              }
              toast(tr("AI 已重新识别表情含义"), "ok");
            } catch (err) {
              toast(err.message, "err");
            } finally {
              aiDescBtn.disabled = false;
            }
          },
        },
        tr("AI 重新识图"),
      );
      const delBtn = el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-danger v-btn-sm",
          onClick: async () => {
            await del(`/api/control/stickers/${sticker.id}`);
            toast(tr("已删除表情包"), "ok");
            close();
            reload();
          },
        },
        tr("删除"),
      );

      body.append(
        el(
          "div",
          { className: "v-col" },
          el(
            "div",
            { className: "v-row" },
            el("img", { src: `/api/control/stickers/${sticker.id}/file`, alt: "", style: { width: "110px", height: "110px", objectFit: "contain", borderRadius: "14px", background: "var(--v-bg-elev)" } }),
            el("div", { className: "v-col", style: { flex: "1" } }, el("div", { className: "v-row-between" }, el("span", { className: "v-label" }, tr("允许聊天时选用")), enSwitch), el("div", { className: "v-help" }, tr("编号：#{0} · 已发 {1} 次", sticker.id, sticker.use_count || 0))),
          ),
          el(
            "div",
            { className: "v-field" },
            el("label", { className: "v-label" }, tr("自定义表情包含义")),
            descIn,
            el("div", { className: "v-help" }, tr("你可以自由修改这里的含义，Violet 聊天时会直接按你的描述理解并选用这张表情包")),
          ),
          el("div", { className: "v-row" }, saveBtn, aiDescBtn, delBtn),
        ),
      );
    },
  });
}

async function renderImages(host) {
  let panel = null;
  let assets = null;
  let vprof = null;
  try {
    [panel, assets, vprof] = await Promise.all([
      get("/api/images/panel").catch(() => null),
      get("/api/images/assets").catch(() => null),
      get("/api/images/visual-profile").catch(() => null),
    ]);
  } catch (err) {
    host.appendChild(emptyState(err.message));
    return;
  }

  const gen = (panel && panel.gen) || {};
  const vis = (panel && panel.vision) || {};

  const testGenBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: async () => {
        testGenBtn.disabled = true;
        try {
          const r = await post("/api/images/panel/test-generate", { confirm_paid: true });
          toast(r.passed ? tr("画图测试通过") : tr("画图测试未通过"), r.passed ? "ok" : "err");
          renderImages(clear(host));
        } catch (err) {
          toast(err.message, "err");
        } finally {
          testGenBtn.disabled = false;
        }
      },
    },
    tr("测试画图（消耗 1 次额度）"),
  );
  const testVisBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: async () => {
        testVisBtn.disabled = true;
        try {
          const r = await post("/api/images/panel/test-vision", {});
          toast(r.passed || r.ok ? tr("识图测试通过") : tr("识图测试失败"), r.passed || r.ok ? "ok" : "err");
        } catch (err) {
          toast(err.message, "err");
        } finally {
          testVisBtn.disabled = false;
        }
      },
    },
    tr("测试识图"),
  );

  // Visual profile card (reads structured profile.appearance / wardrobe cleanly — never [object Object])
  const prof = (vprof && vprof.profile && typeof vprof.profile === "object") ? vprof.profile : {};
  const appObj = (prof.appearance && typeof prof.appearance === "object") ? prof.appearance : {};
  const wardrobeObj = (prof.wardrobe && typeof prof.wardrobe === "object") ? prof.wardrobe : {};
  const fallbackOverall = typeof prof.appearance === "string"
    ? prof.appearance
    : (typeof (vprof && vprof.appearance_prompt) === "string" ? vprof.appearance_prompt : "");

  const overallIn = el("input", { className: "v-input", value: appObj.overall || fallbackOverall || "", placeholder: tr("例如：二十岁出头的温柔女生，神情安静自然") });
  const hairIn = el("input", { className: "v-input", value: appObj.hair || "", placeholder: tr("例如：深色及肩长发，自然微卷") });
  const faceIn = el("input", { className: "v-input", value: appObj.face || "", placeholder: tr("例如：五官清秀柔和，眉眼安静") });
  const wardrobeIn = el("input", { className: "v-input", value: wardrobeObj.style || "", placeholder: tr("例如：宽松针织衫、棉质衬衫等日常穿搭") });

  const saveLook = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: async () => {
        saveLook.disabled = true;
        try {
          const patch = {
            appearance: {
              ...appObj,
              overall: overallIn.value.trim(),
              hair: hairIn.value.trim(),
              face: faceIn.value.trim(),
            },
            wardrobe: {
              ...wardrobeObj,
              style: wardrobeIn.value.trim(),
            },
          };
          await put("/api/images/visual-profile", { patch, note: "control-center" });
          toast(tr("角色外观设定已保存"), "ok");
        } catch (err) {
          toast(err.message, "err");
        } finally {
          saveLook.disabled = false;
        }
      },
    },
    tr("保存外观设定"),
  );

  const genInfoList = el(
    "div",
    { className: "v-list" },
    el(
      "div",
      { className: "v-item" },
      el("div", { className: "v-item-main" }, el("div", { className: "v-item-title" }, tr("画图模型")), el("div", { className: "v-item-meta v-mono" }, gen.model || tr("未配置"))),
      badge(panel && panel.enabled ? tr("已启用") : tr("未启用"), panel && panel.enabled ? "ok" : ""),
    ),
    el(
      "div",
      { className: "v-item" },
      el("div", { className: "v-item-main" }, el("div", { className: "v-item-title" }, tr("识图模型")), el("div", { className: "v-item-meta v-mono" }, vis.model || tr("跟随 Chat"))),
      badge(vis.model || gen.model ? tr("就绪") : tr("默认"), vis.model ? "ok" : ""),
    ),
  );

  host.appendChild(
    el(
      "div",
      { className: "v-grid v-grid-2" },
      el(
        "div",
        { className: "v-card", dataset: { tilt: "1" } },
        el(
          "div",
          { className: "v-card-head" },
          el("div", null, el("h3", { className: "v-card-title" }, tr("画图与识图状态")), el("p", { className: "v-card-sub" }, tr("自拍 / 生活照生成与图片/表情包理解能力"))),
          badge(panel && panel.enabled ? tr("画图已启用") : tr("仅识图"), panel && panel.enabled ? "ok" : ""),
        ),
        el(
          "div",
          { className: "v-card-body" },
          genInfoList,
          el("div", { className: "v-card-foot" }, testGenBtn, testVisBtn),
        ),
      ),
      el(
        "div",
        { className: "v-card", dataset: { tilt: "1" } },
        el(
          "div",
          { className: "v-card-head" },
          el("div", null, el("h3", { className: "v-card-title" }, tr("角色外观描述")), el("p", { className: "v-card-sub" }, tr("保持自拍与生活照中的人物形象、发色与穿搭一致"))),
          vprof && vprof.persona ? badge(vprof.persona, "accent") : null,
        ),
        el(
          "div",
          { className: "v-card-body" },
          el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("整体形象")), overallIn),
          el(
            "div",
            { className: "v-grid v-grid-2" },
            el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("发型发色")), hairIn),
            el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("五官神态")), faceIn),
          ),
          el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("穿搭风格")), wardrobeIn),
          el("div", { className: "v-card-foot" }, saveLook),
        ),
      ),
    ),
  );

  const list = (assets && (assets.assets || assets.items)) || [];
  host.appendChild(
    el(
      "div",
      { className: "v-card" },
      el("div", { className: "v-card-head" }, el("div", null, el("h3", { className: "v-card-title" }, tr("图片资产（{0} 张）", list.length)), el("p", { className: "v-card-sub" }, tr("点击缩略图平滑缩放至详情预览")))),
      list.length
        ? el(
            "div",
            { className: "v-media-grid" },
            ...list.slice(0, 48).map((a) =>
              el(
                "article",
                {
                  className: "v-media-card",
                  onClick: (ev) =>
                    openSharedDetail({
                      sourceCard: ev.currentTarget,
                      title: tr("图片 #{0}", a.id),
                      subtitle: (a.created_at || "").slice(0, 19).replace("T", " "),
                      maxWidth: 680,
                      renderDetail: (b, { close }) => {
                        b.append(
                          el(
                            "div",
                            { className: "v-col" },
                            el("img", { src: `/api/images/assets/${a.id}/file`, alt: "", style: { width: "100%", maxHeight: "460px", objectFit: "contain", borderRadius: "14px", background: "var(--v-bg-elev)" } }),
                            a.caption ? el("p", { style: { margin: 0 } }, a.caption) : null,
                            el(
                              "div",
                              { className: "v-row" },
                              el(
                                "button",
                                {
                                  type: "button",
                                  className: "v-btn v-btn-danger v-btn-sm",
                                  onClick: async () => {
                                    await del(`/api/images/assets/${a.id}`);
                                    toast(tr("已删除图片"), "ok");
                                    close();
                                    renderImages(clear(host));
                                  },
                                },
                                tr("删除图片"),
                              ),
                            ),
                          ),
                        );
                      },
                    }),
                },
                el("img", { className: "v-media-thumb", src: `/api/images/assets/${a.id}/file`, alt: `#${a.id}`, loading: "lazy" }),
                el("div", { className: "v-media-cap" }, a.direction || a.media_kind || `#${a.id}`),
              ),
            ),
          )
        : emptyState(tr("暂无收发或生成的图片资产")),
    ),
  );
}
