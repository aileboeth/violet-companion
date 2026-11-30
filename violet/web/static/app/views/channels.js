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

  const TYPE_LABELS = {
    napcat: tr("QQ（SnowLuma，兼容标识 napcat）"),
    wechat_ilink: tr("微信（iLink 可选渠道）"),
    qqbot: tr("QQ 官方机器人"),
    telegram: tr("Telegram 机器人"),
  };
  const formatState = (raw) => {
    const s = String(raw || "idle").toLowerCase();
    if (["running", "connected", "online", "logged_in"].includes(s)) return [tr("已连接"), "ok"];
    if (s === "needs_login") return [tr("待登录"), "warn"];
    if (["starting", "connecting"].includes(s)) return [tr("连接中"), "warn"];
    if (s === "error") return [tr("连接异常"), "danger"];
    return [tr("未运行"), ""];
  };

  const channels = (chData && chData.channels) || [];
  const chGrid = el("div", { className: "v-grid v-grid-2" });
  let wechatMerged = false;

  if (channels.length) {
    for (const ch of channels) {
      const state = (ch.status && ch.status.state) || "idle";
      const [stateLabel, stateTone] = formatState(state);
      const isWechat = ch.type === "wechat_ilink" || ch.id === "wechat";
      const lastErr = (ch.status && (ch.status.last_error || ch.status.error)) || "";

      const extraBody = [];
      const extraActions = [];
      if (isWechat && wx) {
        wechatMerged = true;
        if (wx.qr && wx.qr.image) {
          extraBody.push(el("img", { className: "v-qr-img", src: wx.qr.image, alt: tr("微信登录二维码") }));
        } else if (wx.enabled === false) {
          extraBody.push(el("div", { className: "v-help" }, tr("未启用微信客户端（已解耦）")));
        } else if (wx.account) {
          extraBody.push(el("div", { className: "v-help" }, tr("已登录账号：{0}", wx.account)));
        }
        extraActions.push(
          el(
            "button",
            {
              type: "button",
              className: "v-btn v-btn-soft v-btn-sm",
              disabled: wx.enabled === false,
              onClick: async () => {
                try {
                  await post("/api/control/wechat/login", {});
                  toast(tr("已发起扫码登录"), "ok");
                  renderChannels(root);
                } catch (err) {
                  toast(err.message, "err");
                }
              },
            },
            tr("扫码登录"),
          ),
        );
        if (wx.logged_in) {
          extraActions.push(
            el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-danger v-btn-sm",
                onClick: async () => {
                  try {
                    await post("/api/control/wechat/logout", { confirm: true });
                    toast(tr("已退出微信登录"), "ok");
                    renderChannels(root);
                  } catch (err) {
                    toast(err.message, "err");
                  }
                },
              },
              tr("退出微信"),
            ),
          );
        }
      }
      if (lastErr) {
        extraBody.push(el("div", { className: "v-help" }, String(lastErr).slice(0, 120)));
      }

      chGrid.appendChild(
        el(
          "div",
          { className: "v-card", dataset: { tilt: "1" } },
          el(
            "div",
            { className: "v-card-head" },
            el(
              "div",
              null,
              el("h3", { className: "v-card-title" }, ch.label || ch.id),
              el("p", { className: "v-card-sub" }, TYPE_LABELS[ch.type] || ch.type || ""),
            ),
            badge(stateLabel, stateTone),
          ),
          el(
            "div",
            { className: "v-card-body" },
            ...extraBody,
            el(
              "div",
              { className: "v-card-foot" },
              el(
                "button",
                {
                  type: "button",
                  className: "v-btn v-btn-soft v-btn-sm",
                  onClick: () => openPeersSheet(ch),
                },
                tr("主人绑定与配对"),
              ),
              ...extraActions,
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
        ),
      );
    }
  } else {
    chGrid.appendChild(el("div", { className: "v-card" }, emptyState(tr("尚未配置额外渠道"))));
  }

  // Only show standalone optional WeChat card when not already merged above
  if (wx && !wechatMerged) {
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
  const login = status.login || {};
  const loggedIn = Boolean(login.logged_in || status.logged_in || (status.napcat && status.napcat.logged_in));
  const installed = status.installed !== false;
  const accountText = login.nick
    ? `${login.nick}${login.uin ? ` (${login.uin})` : ""}`
    : (login.uin || "");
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

  const statusBadge = badge(loggedIn ? tr("QQ 已在线") : installed ? tr("等待登录") : tr("未安装"), loggedIn ? "ok" : "warn");
  const subEl = el(
    "p",
    { className: "v-card-sub" },
    loggedIn && accountText
      ? tr("已登录账号：{0} · 底层复用 OneBot 协议（napcat 标识）", accountText)
      : tr("个人 1v1 陪伴主渠道，支持文字、图片、语音转写与表情包收发"),
  );

  let stopScreen = null;
  const screenBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: () => {
        screenWrap.hidden = !screenWrap.hidden;
        if (!screenWrap.hidden) {
          if (stopScreen) stopScreen();
          stopScreen = renderQQScreen(screenWrap, {
            initialLoggedIn: loggedIn,
            onLoggedIn: (loginInfo) => {
              statusBadge.className = "v-badge v-badge-ok";
              clear(statusBadge);
              statusBadge.append(el("span", { className: "v-dot" }), tr("QQ 已在线"));
              const acct = loginInfo && loginInfo.nick
                ? `${loginInfo.nick}${loginInfo.uin ? ` (${loginInfo.uin})` : ""}`
                : ((loginInfo && loginInfo.uin) || "");
              if (acct) {
                subEl.textContent = tr("已登录账号：{0} · 底层复用 OneBot 协议（napcat 标识）", acct);
              }
            },
          });
        } else if (stopScreen) {
          stopScreen();
          stopScreen = null;
        }
      },
    },
    tr("登录画面"),
  );

  return el(
    "section",
    { className: "v-card v-card-featured" },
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
          statusBadge,
        ),
        el("h2", { style: { margin: "4px 0 0", fontSize: "20px" } }, "QQ (SnowLuma)"),
        subEl,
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

function renderQQScreen(host, { initialLoggedIn = false, onLoggedIn = null } = {}) {
  clear(host);
  let stopped = false;
  let isLoggedIn = Boolean(initialLoggedIn);
  // When already logged in, default to full desktop & manual refresh so clicking menus never shifts layout or jumps page
  let fullDesktop = isLoggedIn;
  let autoPoll = !isLoggedIn;
  let loading = false;
  let shotMeta = null;
  let pollTimer = null;
  let lockedMinH = 0;
  const pendingTimers = new Set();

  const schedule = (fn, ms) => {
    const id = window.setTimeout(() => {
      pendingTimers.delete(id);
      if (!stopped && host.isConnected && !host.hidden) fn();
    }, ms);
    pendingTimers.add(id);
  };

  const cleanup = () => {
    stopped = true;
    if (pollTimer) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
    for (const id of pendingTimers) window.clearTimeout(id);
    pendingTimers.clear();
  };

  const statusEl = el("span", { className: "v-help" }, tr("正在获取登录画面…"));
  const img = el("img", {
    className: "v-screen-img",
    alt: tr("QQ 登录画面"),
    hidden: true,
    draggable: false,
  });
  const stage = el("div", { className: "v-screen-stage" }, img);

  const loadShot = async (silent = false) => {
    if (stopped || !host.isConnected || host.hidden || loading) return;
    loading = true;
    if (!silent) statusEl.textContent = tr("正在刷新画面…");
    try {
      const q = fullDesktop ? `full=1&t=${Date.now()}` : `t=${Date.now()}`;
      const shot = await get(`/api/control/qq/screen?${q}`);
      if (stopped || !host.isConnected) return;
      if (shot && shot.image) {
        shotMeta = shot;
        img.src = shot.image;
        img.hidden = false;
        const estH = Math.min(Number(shot.height || 0), 640);
        if (estH > lockedMinH) {
          lockedMinH = estH;
          stage.style.minHeight = `${lockedMinH}px`;
        }
        statusEl.textContent = tr("支持左键点击与右键菜单，点击后自动同步一次画面");
      } else {
        statusEl.textContent = tr("暂时无法读取 QQ 画面");
      }
    } catch (err) {
      if (!stopped) statusEl.textContent = err.message;
    } finally {
      loading = false;
    }
  };

  const checkLoggedIn = async () => {
    if (stopped || isLoggedIn || !host.isConnected || host.hidden) return;
    try {
      const qqNow = await get("/api/control/qq").catch(() => null);
      if (qqNow && qqNow.login && qqNow.login.logged_in) {
        isLoggedIn = true;
        autoPoll = false;
        autoBtn.textContent = tr("自动刷新：关");
        toast(tr("QQ 已登录成功"), "ok");
        if (typeof onLoggedIn === "function") onLoggedIn(qqNow.login);
      }
    } catch {
      // ignore transient poll error
    }
  };

  const sendClick = async (ev, button = "left") => {
    if (!shotMeta) return;
    const r = img.getBoundingClientRect();
    const cw = img.clientWidth || r.width || 1;
    const ch = img.clientHeight || r.height || 1;
    const relX = Number.isFinite(ev.offsetX) ? ev.offsetX : (ev.clientX - r.left);
    const relY = Number.isFinite(ev.offsetY) ? ev.offsetY : (ev.clientY - r.top);
    const normX = Math.max(0, Math.min(1, relX / cw));
    const normY = Math.max(0, Math.min(1, relY / ch));

    const pulse = el("span", {
      className: "v-screen-pulse",
      style: { left: `${Math.round(normX * 1000) / 10}%`, top: `${Math.round(normY * 1000) / 10}%` },
    });
    stage.appendChild(pulse);
    schedule(() => pulse.remove(), 600);

    // vnc.screenshot() returns cropped box origin in `x` / `y` (not offset_x / offset_y)
    const ox = Number(shotMeta.x != null ? shotMeta.x : (shotMeta.offset_x || 0));
    const oy = Number(shotMeta.y != null ? shotMeta.y : (shotMeta.offset_y || 0));
    const w = Number(shotMeta.width || img.naturalWidth || cw);
    const h = Number(shotMeta.height || img.naturalHeight || ch);
    const x = Math.round(ox + normX * w);
    const y = Math.round(oy + normY * h);

    statusEl.textContent = tr("已点击 ({0}, {1})，正在同步画面…", x, y);
    try {
      await post("/api/control/qq/click", { x, y, button });
      schedule(() => loadShot(true), 600);
      if (!isLoggedIn) {
        schedule(() => loadShot(true), 1800);
      }
    } catch (err) {
      toast(err.message, "err");
      statusEl.textContent = err.message;
    }
  };

  img.addEventListener("click", (ev) => sendClick(ev, "left"));
  img.addEventListener("contextmenu", (ev) => {
    ev.preventDefault();
    sendClick(ev, "right");
  });

  const refreshBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: () => loadShot(false),
    },
    tr("刷新画面"),
  );
  const fullBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-ghost v-btn-sm",
      onClick: () => {
        fullDesktop = !fullDesktop;
        lockedMinH = 0;
        stage.style.minHeight = "";
        fullBtn.textContent = fullDesktop ? tr("仅看 QQ 窗口") : tr("显示完整桌面");
        loadShot(false);
      },
    },
    fullDesktop ? tr("仅看 QQ 窗口") : tr("显示完整桌面"),
  );
  const autoBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-ghost v-btn-sm",
      onClick: () => {
        autoPoll = !autoPoll;
        autoBtn.textContent = autoPoll ? tr("自动刷新：开") : tr("自动刷新：关");
      },
    },
    autoPoll ? tr("自动刷新：开") : tr("自动刷新：关"),
  );

  host.append(el("div", { className: "v-col" }, el("div", { className: "v-row" }, refreshBtn, fullBtn, autoBtn, statusEl), stage));
  loadShot(false);
  pollTimer = window.setInterval(() => {
    if (stopped || !host.isConnected || host.hidden) {
      cleanup();
      return;
    }
    if (autoPoll) {
      loadShot(true);
      checkLoggedIn();
    }
  }, 4000);
  return cleanup;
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
    el(
      "div",
      { className: "v-card-body" },
      wx.qr && wx.qr.image ? el("img", { className: "v-qr-img", src: wx.qr.image, alt: tr("微信登录二维码") }) : null,
      el("div", { className: "v-card-foot" }, loginBtn, logoutBtn),
    ),
  );
}

function openPeersSheet(channel) {
  openBottomSheet({
    title: tr("{0} · 主人绑定与配对", channel.label || channel.id),
    subtitle: tr("向下拖动关闭，向上拖动展开完整列表"),
    initialSnap: "expanded",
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
