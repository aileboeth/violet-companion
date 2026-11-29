/**
 * View 3: Channels — Primary QQ (SnowLuma) Conic-Border Hero + VNC Screen Clicker,
 * WeChat QR & Telegram/OneBot Channels, Velocity Bottom Sheet for Peer Pairing,
 * and Default-Off QQ Group & Stranger Social Panel + QZone.
 */

import { get, post, put } from "../core/api.js";
import { badge, clear, el, emptyState } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { setViewHeader, toast } from "../core/store.js";
import { applyCascade } from "../motion/cascade.js";
import { openFluidMorphModal } from "../motion/morph.js";
import { openBottomSheet } from "../motion/sheet.js";
import { attachTiltCards } from "../motion/tilt.js";

export async function renderChannels(root) {
  setViewHeader("聊天渠道");
  clear(root);

  let qq = null;
  let chData = null;
  let wx = null;
  let social = null;
  let qzone = null;
  let settings = null;

  try {
    [qq, chData, wx, social, qzone, settings] = await Promise.all([
      get("/api/control/qq").catch(() => null),
      get("/api/control/channels").catch(() => null),
      get("/api/control/wechat").catch(() => null),
      get("/api/control/social").catch(() => null),
      get("/api/control/qzone").catch(() => null),
      get("/api/control/settings").catch(() => null),
    ]);
  } catch (err) {
    root.appendChild(emptyState(tr("加载渠道信息失败：{0}", err.message)));
    return;
  }

  // 1. Primary QQ (SnowLuma) Conic-Border Hero Card
  root.appendChild(buildQQHeroCard(qq, () => renderChannels(root)));

  // 2. All Configured Channels + WeChat QR Card
  const addChPill = el(
    "button",
    {
      type: "button",
      className: "v-pill v-pill-primary",
      onClick: (ev) => openAddChannelMorph(ev.currentTarget, () => renderChannels(root)),
    },
    tr("添加渠道"),
  );

  const channels = (chData && chData.channels) || [];
  const chGrid = el("div", { className: "v-grid v-grid-2" });
  if (channels.length) {
    for (const ch of channels) {
      const state = (ch.status && ch.status.state) || "idle";
      const okState = ["running", "connected", "online", "logged_in"].includes(String(state).toLowerCase());
      chGrid.appendChild(
        el(
          "div",
          { className: "v-card", dataset: { tilt: "1" } },
          el(
            "div",
            { className: "v-card-head" },
            el("div", null, el("h3", { className: "v-card-title" }, ch.label || ch.id), el("p", { className: "v-card-sub" }, ch.type || "")),
            badge(state, okState ? "ok" : ""),
          ),
          el(
            "div",
            { className: "v-row" },
            el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-soft v-btn-sm",
                onClick: () => openPeersSheet(ch),
              },
              tr("主人绑定与配对"),
            ),
            el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-ghost v-btn-sm",
                onClick: async () => {
                  try {
                    await post(`/api/control/channels/${encodeURIComponent(ch.id)}/test`, {});
                    toast(tr("通道测试成功"), "ok");
                  } catch (err) {
                    toast(err.message, "err");
                  }
                },
              },
              tr("测试"),
            ),
          ),
        ),
      );
    }
  } else {
    chGrid.appendChild(el("div", { className: "v-card" }, emptyState(tr("尚未配置额外渠道"))));
  }

  // Optional WeChat card (if enabled on backend)
  if (wx) {
    chGrid.appendChild(buildWeChatCard(wx, () => renderChannels(root)));
  }

  root.appendChild(
    el(
      "section",
      { className: "v-col" },
      el("div", { className: "v-row-between" }, el("h2", { className: "v-card-title", style: { fontSize: "17px" } }, tr("已接入渠道")), addChPill),
      chGrid,
    ),
  );

  // 3. Default-Off QQ Group & Stranger Social Panel (Personal 1v1 First!)
  const settingMap = {};
  for (const s of (settings && settings.settings) || []) {
    settingMap[s.key] = s;
  }
  const socialEnabled = Boolean(settingMap.VIOLET_SOCIAL_ENABLED && settingMap.VIOLET_SOCIAL_ENABLED.value);
  root.appendChild(buildSocialCard(socialEnabled, social, qzone, () => renderChannels(root)));

  attachTiltCards(root);
  applyCascade(root, { selector: ".v-card, .v-item", stepMs: 34 });
}

function buildQQHeroCard(qq, reload) {
  const status = qq || {};
  const loggedIn = Boolean(status.logged_in || (status.napcat && status.napcat.logged_in));
  const installed = status.installed !== false;
  const screenWrap = el("div", { hidden: true, style: { marginTop: "14px" } });

  const actionBtn = (label, action, cls = "v-btn v-btn-soft v-btn-sm") =>
    el(
      "button",
      {
        type: "button",
        className: cls,
        onClick: async () => {
          try {
            await post(`/api/control/qq/${action}`, {});
            toast(tr("已执行：{0}", tr(label)), "ok");
            reload();
          } catch (err) {
            toast(err.message, "err");
          }
        },
      },
      tr(label),
    );

  const screenBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: () => {
        screenWrap.hidden = !screenWrap.hidden;
        if (!screenWrap.hidden) renderQQScreen(screenWrap);
      },
    },
    tr("登录画面"),
  );

  return el(
    "section",
    { className: "v-card v-card-featured", dataset: { tilt: "1" } },
    el(
      "div",
      { className: "v-row-between" },
      el(
        "div",
        { className: "v-stack-sm" },
        el(
          "div",
          { className: "v-row" },
          badge(tr("主推渠道"), "accent"),
          badge(loggedIn ? tr("QQ 已在线") : installed ? tr("等待登录") : tr("未安装"), loggedIn ? "ok" : "warn"),
        ),
        el("h2", { style: { margin: "4px 0 0", fontSize: "20px" } }, "QQ (SnowLuma)"),
        el("p", { className: "v-card-sub" }, tr("个人 1v1 陪伴主渠道，支持文字、图片、语音转写与表情包收发")),
      ),
      el(
        "div",
        { className: "v-row" },
        screenBtn,
        actionBtn("重启 QQ", "restart"),
        !installed ? actionBtn("一键安装", "install", "v-btn v-btn-primary v-btn-sm") : null,
      ),
    ),
    screenWrap,
  );
}

function renderQQScreen(host) {
  clear(host);
  const img = el("img", {
    className: "v-screen-img",
    src: `/api/control/qq/screen?t=${Date.now()}`,
    alt: tr("QQ 登录画面"),
  });
  img.addEventListener("click", async (ev) => {
    const r = img.getBoundingClientRect();
    const x = Math.round(((ev.clientX - r.left) / r.width) * (img.naturalWidth || r.width));
    const y = Math.round(((ev.clientY - r.top) / r.height) * (img.naturalHeight || r.height));
    try {
      await post("/api/control/qq/click", { x, y });
      window.setTimeout(() => {
        img.src = `/api/control/qq/screen?t=${Date.now()}`;
      }, 450);
    } catch (err) {
      toast(err.message, "err");
    }
  });
  const refreshBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: () => {
        img.src = `/api/control/qq/screen?t=${Date.now()}`;
      },
    },
    tr("刷新画面"),
  );
  host.append(el("div", { className: "v-col" }, el("div", { className: "v-row" }, refreshBtn, el("span", { className: "v-help" }, tr("点击画面即可远程操作"))), img));
}

function buildWeChatCard(wx, reload) {
  const disabled = wx.enabled === false;
  const loginBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      disabled,
      onClick: async () => {
        try {
          await post("/api/control/wechat/login", {});
          toast(tr("已发起扫码登录"), "ok");
          reload();
        } catch (err) {
          toast(err.message, "err");
        }
      },
    },
    tr("扫码登录"),
  );
  const logoutBtn = wx.logged_in
    ? el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-danger v-btn-sm",
          onClick: async () => {
            try {
              await post("/api/control/wechat/logout", { confirm: true });
              toast(tr("已退出微信登录"), "ok");
              reload();
            } catch (err) {
              toast(err.message, "err");
            }
          },
        },
        tr("退出微信"),
      )
    : null;

  return el(
    "div",
    { className: "v-card", dataset: { tilt: "1" } },
    el(
      "div",
      { className: "v-card-head" },
      el("div", null, el("h3", { className: "v-card-title" }, tr("微信（可选渠道）")), el("p", { className: "v-card-sub" }, disabled ? tr("未启用微信客户端（已解耦）") : wx.account || tr("未登录"))),
      badge(wx.logged_in ? tr("已登录") : disabled ? tr("未启用") : tr("未登录"), wx.logged_in ? "ok" : ""),
    ),
    wx.qr && wx.qr.image ? el("img", { className: "v-qr-img", src: wx.qr.image, alt: tr("微信登录二维码") }) : null,
    el("div", { className: "v-row", style: { marginTop: "10px" } }, loginBtn, logoutBtn),
  );
}

function openPeersSheet(channel) {
  openBottomSheet({
    title: tr("{0} · 主人绑定与配对", channel.label || channel.id),
    subtitle: tr("向下拖动关闭，向上拖动展开完整列表"),
    initialSnap: "half",
    renderBody: async (body) => {
      body.appendChild(el("div", { className: "v-help" }, tr("正在加载绑定记录…")));
      try {
        const data = await get(`/api/control/channels/${encodeURIComponent(channel.id)}/peers`);
        clear(body);
        const codeBox = el("div", { className: "v-row" });
        const genBtn = el(
          "button",
          {
            type: "button",
            className: "v-btn v-btn-primary v-btn-sm",
            onClick: async () => {
              const res = await post("/api/control/channels/pairing-code", { channel_id: channel.id });
              toast(tr("配对码：{0}", res.code || ""), "ok");
              clear(codeBox);
              codeBox.appendChild(badge(tr("配对码：{0}", res.code || ""), "accent"));
            },
          },
          tr("生成 6 位配对码"),
        );

        const list = el("div", { className: "v-list" });
        const peers = (data && data.peers) || [];
        if (peers.length) {
          for (const p of peers) {
            list.appendChild(
              el(
                "div",
                { className: "v-item" },
                el(
                  "div",
                  { className: "v-item-main" },
                  el("div", { className: "v-item-title" }, p.display_name || p.peer_id),
                  el("div", { className: "v-item-meta" }, `${p.peer_id} · ${p.role || "owner"}`),
                ),
                badge(p.role || "peer", p.role === "owner" ? "ok" : ""),
              ),
            );
          }
        } else {
          list.appendChild(emptyState(tr("尚未绑定任何账号")));
        }

        body.append(el("div", { className: "v-col" }, el("div", { className: "v-row" }, genBtn, codeBox), list));
      } catch (err) {
        clear(body);
        body.appendChild(emptyState(err.message));
      }
    },
  });
}

function openAddChannelMorph(triggerEl, reload) {
  openFluidMorphModal({
    triggerEl,
    title: tr("添加聊天渠道"),
    width: 520,
    height: 400,
    renderBody: (body, { close }) => {
      const typeSel = el(
        "select",
        { className: "v-select" },
        el("option", { value: "telegram" }, "Telegram Bot"),
        el("option", { value: "onebot" }, "OneBot / NapCat"),
      );
      const labelIn = el("input", { className: "v-input", placeholder: tr("例如：我的 Telegram") });
      const tokenIn = el("input", { className: "v-input", type: "password", placeholder: tr("Bot Token 或访问密钥") });
      const submitBtn = el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-primary",
          onClick: async () => {
            submitBtn.disabled = true;
            try {
              await post("/api/control/channels", {
                type: typeSel.value,
                label: labelIn.value.trim() || typeSel.value,
                token: tokenIn.value.trim(),
              });
              toast(tr("渠道已添加"), "ok");
              close();
              reload();
            } catch (err) {
              toast(err.message, "err");
            } finally {
              submitBtn.disabled = false;
            }
          },
        },
        tr("保存并启用"),
      );
      body.append(
        el(
          "div",
          { className: "v-col" },
          el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("渠道类型")), typeSel),
          el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("显示名称")), labelIn),
          el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("凭据 / Token")), tokenIn),
          el("div", { className: "v-row" }, submitBtn),
        ),
      );
    },
  });
}

function buildSocialCard(socialEnabled, social, qzone, reload) {
  const toggleInput = el("input", {
    type: "checkbox",
    checked: socialEnabled,
    onChange: async () => {
      try {
        await put("/api/control/settings", { changes: { VIOLET_SOCIAL_ENABLED: toggleInput.checked } });
        toast(toggleInput.checked ? tr("已开启 QQ 群聊与陌生人互动") : tr("已切换回纯个人 1v1 模式"), "ok");
        reload();
      } catch (err) {
        toggleInput.checked = !toggleInput.checked;
        toast(err.message, "err");
      }
    },
  });
  const toggle = el("label", { className: "v-switch" }, toggleInput, el("span", { className: "v-switch-track" }), el("span", { className: "v-switch-thumb" }));

  const card = el(
    "section",
    { className: "v-card", id: "ch-social" },
    el(
      "div",
      { className: "v-card-head" },
      el(
        "div",
        null,
        el("h3", { className: "v-card-title" }, tr("QQ 群聊、陌生人私聊与空间（可选扩展）")),
        el("p", { className: "v-card-sub" }, tr("主推个人 1v1 陪伴，默认关闭；仅当你希望她参与群聊时才打开")),
      ),
      el("div", { className: "v-row" }, badge(socialEnabled ? tr("已开启") : tr("仅个人 1v1"), socialEnabled ? "warn" : "ok"), toggle),
    ),
  );

  if (!socialEnabled) {
    card.appendChild(emptyState(tr("当前处于纯个人 1v1 模式：不接收也不回复任何 QQ 群消息和陌生人私聊")));
    return card;
  }

  const convs = (social && social.conversations) || [];
  const list = el("div", { className: "v-list" });
  if (convs.length) {
    for (const c of convs) {
      const modeSel = el(
        "select",
        {
          className: "v-select v-select-sm",
          style: { width: "140px" },
          onChange: async () => {
            try {
              await post(`/api/control/social/conversation/${c.id}`, { mode: modeSel.value });
              toast(tr("已更新群聊模式"), "ok");
            } catch (err) {
              toast(err.message, "err");
            }
          },
        },
        el("option", { value: "off", selected: c.mode === "off" }, tr("关闭")),
        el("option", { value: "mention", selected: c.mode === "mention" }, tr("仅被 @ 回复")),
        el("option", { value: "auto", selected: c.mode === "auto" }, tr("自主决定")),
      );
      list.appendChild(
        el(
          "div",
          { className: "v-item" },
          el(
            "div",
            { className: "v-item-main" },
            el("div", { className: "v-item-title" }, c.title || c.peer_id),
            el("div", { className: "v-item-meta" }, `${c.kind} · ${c.peer_id}`),
          ),
          modeSel,
        ),
      );
    }
  } else {
    list.appendChild(emptyState(tr("暂无 QQ 群或陌生人会话记录")));
  }

  const qzonePosts = (qzone && qzone.posts) || [];
  const qzoneBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: async () => {
        try {
          const d = await post("/api/control/qzone/draft", {});
          toast(tr("已生成说说草稿：{0}", (d.text || "").slice(0, 32)), "ok");
          reload();
        } catch (err) {
          toast(err.message, "err");
        }
      },
    },
    tr("生成一条说说草稿"),
  );

  card.appendChild(
    el(
      "div",
      { className: "v-col" },
      list,
      el("div", { className: "v-row-between", style: { marginTop: "8px" } }, el("span", { className: "v-label" }, tr("QQ 空间动态（已发 {0} 条）", qzonePosts.length)), qzoneBtn),
    ),
  );
  return card;
}
