/**
 * View 5: Media — Stickers Gallery (Upload, QQ Sync, Export/Import Pack, Bottom Sheet
 * Description Editor) + Image Generation & Vision Panel (Visual Profile, Paid Test,
 * Assets Gallery with Shared Element Lightbox).
 */

import { api, del, get, post, put } from "../core/api.js";
import { badge, clear, el, emptyState } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { setViewHeader, toast } from "../core/store.js";
import { applyCascade } from "../motion/cascade.js";
import { openSharedDetail } from "../motion/shared.js";
import { openBottomSheet } from "../motion/sheet.js";
import { attachTiltCards } from "../motion/tilt.js";

let activeSub = "stickers";

export async function renderMedia(root) {
  setViewHeader("表情与画图");
  clear(root);

  const tabs = el(
    "div",
    { className: "v-tabs" },
    ...[
      ["stickers", "表情包收藏"],
      ["images", "画图与识图"],
    ].map(([k, label]) =>
      el(
        "button",
        {
          type: "button",
          className: `v-tab ${activeSub === k ? "is-active" : ""}`,
          onClick: () => {
            activeSub = k;
            renderMedia(root);
          },
        },
        tr(label),
      ),
    ),
  );

  const host = el("div", { className: "v-col" });
  root.append(tabs, host);

  if (activeSub === "stickers") {
    await renderStickers(host);
  } else {
    await renderImages(host);
  }
  attachTiltCards(host);
  applyCascade(host, { selector: ".v-card, .v-media-card", stepMs: 26 });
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
          const fd = new FormData();
          fd.append("file", fileIn.files[0]);
          await api("/api/control/stickers", { method: "POST", body: fd });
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
        try {
          await post("/api/control/stickers/import-qq", {});
          toast(tr("已触发 QQ 表情同步"), "ok");
          renderStickers(clear(host));
        } catch (err) {
          toast(err.message, "err");
        }
      },
    },
    tr("同步 QQ 表情"),
  );
  const packLink = el("a", { className: "v-btn v-btn-ghost v-btn-sm", href: "/api/control/stickers/pack", download: "violet-stickers.zip" }, tr("导出表情包"));

  host.appendChild(
    el(
      "div",
      { className: "v-card" },
      el(
        "div",
        { className: "v-card-head" },
        el("div", null, el("h3", { className: "v-card-title" }, tr("表情包库（共 {0} 张）", items.length)), el("p", { className: "v-card-sub" }, tr("支持动图多帧语义识别；点击任意表情在底部抽屉修改含义或启停"))),
        el("div", { className: "v-row" }, fileIn, uploadBtn, qqSyncBtn, packLink),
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
    subtitle: sticker.source || "",
    initialSnap: "half",
    renderBody: (body, { close }) => {
      const descIn = el("textarea", { className: "v-textarea", value: sticker.description || "", placeholder: tr("准确描述表情包的动作、语气和适用场景…") });
      const enCheck = el("input", { type: "checkbox", checked: Boolean(sticker.enabled) });
      const enSwitch = el("label", { className: "v-switch" }, enCheck, el("span", { className: "v-switch-track" }), el("span", { className: "v-switch-thumb" }));
      const saveBtn = el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-primary v-btn-sm",
          onClick: async () => {
            await post(`/api/control/stickers/${sticker.id}`, { description: descIn.value.trim(), enabled: enCheck.checked });
            toast(tr("表情包已更新"), "ok");
            close();
            reload();
          },
        },
        tr("保存修改"),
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
          el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("表情语义说明")), descIn),
          el("div", { className: "v-row" }, saveBtn, delBtn),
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

  // Visual profile card
  const lookText = (vprof && (vprof.appearance_prompt || vprof.description || (vprof.profile && vprof.profile.appearance))) || "";
  const lookIn = el("textarea", { className: "v-textarea", value: lookText, placeholder: tr("描述角色的外貌特征、发色穿搭，保证自拍/生活照形象一致…") });
  const saveLook = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: async () => {
        try {
          await put("/api/images/visual-profile", { appearance_prompt: lookIn.value.trim() });
          toast(tr("角色外观设定已保存"), "ok");
        } catch (err) {
          toast(err.message, "err");
        }
      },
    },
    tr("保存外观设定"),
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
          el("div", null, el("h3", { className: "v-card-title" }, tr("画图与识图状态")), el("p", { className: "v-card-sub" }, tr("画图模型：{0} · 识图模型：{1}", gen.model || tr("未配置"), vis.model || tr("跟随 Chat")))),
          badge(panel && panel.enabled ? tr("画图已启用") : tr("仅识图"), panel && panel.enabled ? "ok" : ""),
        ),
        el("div", { className: "v-row" }, testGenBtn, testVisBtn),
      ),
      el(
        "div",
        { className: "v-card", dataset: { tilt: "1" } },
        el("div", { className: "v-card-head" }, el("h3", { className: "v-card-title" }, tr("角色外观描述"))),
        el("div", { className: "v-col" }, lookIn, el("div", { className: "v-row" }, saveLook)),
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
