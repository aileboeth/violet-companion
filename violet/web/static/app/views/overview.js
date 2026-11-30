/**
 * View 1: Overview — Featured Conic-Border Companion Hero, 3D Tilt KPIs,
 * 14-Day Magnetic Scrub Chart + Odometer Rolling Counter, Fluid Morph Quick Actions,
 * and Staggered Proactive Timeline.
 */

import { get, post } from "../core/api.js";
import { badge, clear, el, emptyState } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { setViewHeader, toast } from "../core/store.js";
import { applyCascade } from "../motion/cascade.js";
import { createMagneticChart } from "../motion/chart.js";
import { openFluidMorphModal } from "../motion/morph.js";
import { openBottomSheet } from "../motion/sheet.js";
import { attachTiltCards } from "../motion/tilt.js";

function fmtNum(n) {
  const v = Number(n || 0);
  return Number.isFinite(v) ? v.toLocaleString("en-US") : "0";
}

function fmtPct(rate) {
  if (rate == null || !Number.isFinite(Number(rate))) return "—";
  return `${Math.round(Number(rate) * 100)}%`;
}

export async function renderOverview(root, { navigate }) {
  setViewHeader("总览");
  clear(root);

  let ov = null;
  let recent = null;
  let setup = null;
  let perms = null;

  try {
    [ov, recent, setup, perms] = await Promise.all([
      get("/api/control/overview"),
      get("/api/control/proactive/recent").catch(() => null),
      get("/api/control/setup").catch(() => null),
      get("/api/control/permissions").catch(() => null),
    ]);
  } catch (err) {
    root.appendChild(emptyState(tr("加载总览失败：{0}", err.message)));
    return;
  }

  if (ov && ov.mood) {
    setViewHeader("总览", ov.mood);
  }

  // 1. Featured Conic-Border Hero Card (Interaction #6 + #1)
  const persona = ov.persona || {};
  const mood = ov.mood || {};
  const channels = ov.channels || [];
  const onlineCh = channels.filter((c) => ["running", "connected", "logged_in", "online"].includes(String(c.state || "").toLowerCase()));
  const chatAgent = (ov.agents || []).find((a) => a.agent === "ChatAgent") || {};

  const setupPill = el(
    "button",
    {
      type: "button",
      className: "v-pill v-pill-primary",
      onClick: (ev) => openSetupMorph(ev.currentTarget, setup, navigate),
    },
    tr("配置检查清单"),
  );
  const proactivePill = el(
    "button",
    {
      type: "button",
      className: "v-pill",
      onClick: (ev) => openProactiveMorph(ev.currentTarget, recent),
    },
    tr("主动联系检查"),
  );
  const channelsBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: () => navigate("channels"),
    },
    tr("管理渠道"),
  );

  const hero = el(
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
          badge(tr("运行中"), "ok"),
          persona.relationship ? badge(tr(persona.relationship), "accent") : null,
          mood.enabled ? badge(tr("心情：{0}", tr(mood.label || "平静")), mood.state || "") : null,
        ),
        el("h2", { style: { margin: "4px 0 0", fontSize: "22px", letterSpacing: "-0.02em" } }, persona.persona || "Violet"),
        el(
          "div",
          { className: "v-card-sub" },
          tr("主模型：{0} · 在线渠道：{1}/{2}", chatAgent.model || tr("未设置"), onlineCh.length, channels.length),
        ),
      ),
      el("div", { className: "v-row" }, setupPill, proactivePill, channelsBtn),
    ),
  );
  root.appendChild(hero);

  // 2. 3D Tilt KPI Cards Row (Interaction #1)
  const usage = ov.usage || {};
  const msgTotals = ov.message_totals || {};
  const proactive = ov.proactive || {};
  const kpiGrid = el(
    "section",
    { className: "v-grid v-grid-4" },
    kpiCard(
      tr("今日 Token"),
      fmtNum(usage.total),
      tr("缓存命中 {0} · 调用 {1} 次", fmtPct(usage.cache_rate), fmtNum(usage.calls)),
    ),
    kpiCard(
      tr("累计对话"),
      fmtNum((msgTotals.received || 0) + (msgTotals.sent || 0)),
      tr("收到 {0} · 回复 {1}", fmtNum(msgTotals.received), fmtNum(msgTotals.sent)),
    ),
    kpiCard(
      tr("今日主动联系"),
      `${proactive.daily_sent_count ?? 0} / ${proactive.daily_message_limit ?? 3}`,
      proactive.enabled === false ? tr("已关闭") : tr("冷场计数 {0}", proactive.cold_streak ?? 0),
    ),
    kpiCard(
      tr("近期异常"),
      fmtNum((ov.errors || []).length),
      (ov.errors || []).length ? tr("点击查看日志排查") : tr("过去 24 小时运行平稳"),
      () => navigate("system"),
    ),
  );
  root.appendChild(kpiGrid);

  // 3. 14-Day Interactive Magnetic Scrub Line Chart + Odometer Counter (Interaction #4)
  const chartCard = el(
    "section",
    { className: "v-card" },
    el(
      "div",
      { className: "v-card-head" },
      el(
        "div",
        null,
        el("h3", { className: "v-card-title" }, tr("14 天活跃与 Token 趋势")),
        el("p", { className: "v-card-sub" }, tr("左右滑动折线图自动磁吸各日数据点，上方计数器实时滚动联动")),
      ),
    ),
    createMagneticChart(ov.series_14d || []),
  );
  root.appendChild(chartCard);

  // 4. Lower 2-Column Section: Proactive Recent Decisions & Pending Approvals / Errors
  const pendingApprovals = (perms && perms.pending) || [];
  const events = (recent && recent.events) || [];

  const STATUS_LABELS = {
    sent: "已发送",
    skipped: "已跳过",
    failed: "失败",
    pending: "等待中",
  };
  const recentList = el("div", { className: "v-list" });
  if (events.length) {
    for (const evt of events.slice(0, 6)) {
      const tone = evt.status === "sent" ? "ok" : evt.status === "failed" ? "danger" : "";
      const statusText = evt.status ? tr(STATUS_LABELS[evt.status] || evt.status) : "—";
      const row = el(
        "div",
        {
          className: "v-item v-card-interactive",
          onClick: () => openEventSheet(evt),
        },
        el(
          "div",
          { className: "v-item-main" },
          el("div", { className: "v-item-title" }, evt.sent_preview || evt.topic || evt.decision_reason || evt.event_type || "proactive"),
          el("div", { className: "v-item-meta" }, `${(evt.created_at || "").slice(0, 16).replace("T", " ")} · ${evt.reason || statusText}`),
        ),
        badge(statusText, tone),
      );
      recentList.appendChild(row);
    }
  } else {
    recentList.appendChild(emptyState(tr("近期暂无主动联系记录")));
  }

  const rightList = el("div", { className: "v-list" });
  if (pendingApprovals.length) {
    for (const ap of pendingApprovals) {
      rightList.appendChild(
        el(
          "div",
          { className: "v-item" },
          el(
            "div",
            { className: "v-item-main" },
            el("div", { className: "v-item-title" }, ap.summary || ap.tool || tr("待批准操作")),
            el("div", { className: "v-item-meta" }, `#${ap.number} · ${ap.created_at || ""}`),
          ),
          el(
            "div",
            { className: "v-row" },
            el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-primary v-btn-sm",
                onClick: async () => {
                  await post(`/api/control/approvals/${ap.number}`, { decision: "approve" });
                  toast(tr("已批准"), "ok");
                  renderOverview(root, { navigate });
                },
              },
              tr("批准"),
            ),
            el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-danger v-btn-sm",
                onClick: async () => {
                  await post(`/api/control/approvals/${ap.number}`, { decision: "deny" });
                  toast(tr("已拒绝"));
                  renderOverview(root, { navigate });
                },
              },
              tr("拒绝"),
            ),
          ),
        ),
      );
    }
  } else if ((ov.errors || []).length) {
    for (const e of ov.errors.slice(0, 6)) {
      rightList.appendChild(
        el(
          "div",
          { className: "v-item" },
          el(
            "div",
            { className: "v-item-main" },
            el("div", { className: "v-item-title" }, `${e.where} · ${e.type || "error"}`),
            el("div", { className: "v-item-meta" }, (e.at || "").slice(0, 19).replace("T", " ")),
          ),
          badge(tr("异常"), "danger"),
        ),
      );
    }
  } else {
    const CH_TYPES = {
      napcat: tr("QQ（SnowLuma）"),
      wechat_ilink: tr("微信（iLink）"),
      qqbot: tr("QQ 官方机器人"),
      telegram: tr("Telegram 机器人"),
    };
    const chState = (raw) => {
      const s = String(raw || "idle").toLowerCase();
      if (["running", "connected", "online", "logged_in"].includes(s)) return [tr("已连接"), "ok"];
      if (s === "needs_login") return [tr("待登录"), "warn"];
      if (["starting", "connecting"].includes(s)) return [tr("连接中"), "warn"];
      if (s === "error") return [tr("连接异常"), "danger"];
      return [tr("未运行"), ""];
    };
    const chList = channels.length
      ? channels.map((c) => {
          const [stText, stTone] = chState(c.state);
          return el(
            "div",
            { className: "v-item" },
            el(
              "div",
              { className: "v-item-main" },
              el("div", { className: "v-item-title" }, c.label || CH_TYPES[c.type] || c.type),
              el("div", { className: "v-item-meta" }, CH_TYPES[c.type] || c.type || ""),
            ),
            badge(stText, stTone),
          );
        })
      : [emptyState(tr("暂无待处理审批，也没有近期错误"))];
    chList.forEach((n) => rightList.appendChild(n));
  }

  const lower = el(
    "section",
    { className: "v-grid v-grid-2" },
    el(
      "div",
      { className: "v-card" },
      el(
        "div",
        { className: "v-card-head" },
        el(
          "div",
          null,
          el("h3", { className: "v-card-title" }, tr("近期主动联系")),
          el("p", { className: "v-card-sub" }, tr("点击任意记录在底部抽屉中查看详情")),
        ),
      ),
      recentList,
    ),
    el(
      "div",
      { className: "v-card" },
      el(
        "div",
        { className: "v-card-head" },
        el(
          "div",
          null,
          el("h3", { className: "v-card-title" }, pendingApprovals.length ? tr("待你批准的工具操作") : tr("渠道与健康状态")),
          el("p", { className: "v-card-sub" }, tr("当前连接与后台队列实时概览")),
        ),
      ),
      rightList,
    ),
  );
  root.appendChild(lower);

  attachTiltCards(root);
  applyCascade(root, { selector: ".v-card, .v-item", stepMs: 32 });
}

function kpiCard(label, value, foot, onClick = null) {
  return el(
    "div",
    {
      className: `v-card ${onClick ? "v-card-interactive" : ""}`,
      dataset: { tilt: "1" },
      onClick: onClick || undefined,
    },
    el("div", { className: "v-kpi-label" }, label),
    el("div", { className: "v-kpi-val" }, value),
    el("div", { className: "v-kpi-foot" }, foot),
  );
}

function openEventSheet(evt) {
  openBottomSheet({
    title: tr("主动联系详情"),
    subtitle: (evt.created_at || "").slice(0, 19).replace("T", " "),
    initialSnap: "expanded",
    renderBody: (body) => {
      body.append(
        el(
          "div",
          { className: "v-col" },
          el("div", { className: "v-row" }, badge(evt.status || "—", evt.status === "sent" ? "ok" : ""), badge(evt.event_type || "proactive")),
          evt.topic ? el("div", { className: "v-item" }, el("div", { className: "v-item-main" }, el("div", { className: "v-label" }, tr("话题")), el("div", null, evt.topic))) : null,
          evt.decision_reason ? el("div", { className: "v-item" }, el("div", { className: "v-item-main" }, el("div", { className: "v-label" }, tr("决策理由")), el("div", null, evt.decision_reason))) : null,
          evt.sent_preview ? el("div", { className: "v-item" }, el("div", { className: "v-item-main" }, el("div", { className: "v-label" }, tr("发送预览")), el("div", null, evt.sent_preview))) : null,
        ),
      );
    },
  });
}

function openSetupMorph(triggerEl, setupData, navigate) {
  openFluidMorphModal({
    triggerEl,
    title: tr("配置检查清单"),
    width: 580,
    height: 480,
    renderBody: (body, { close }) => {
      const items = (setupData && setupData.items) || [];
      if (!items.length) {
        body.appendChild(emptyState(tr("暂无配置检查项")));
        return;
      }
      const list = el("div", { className: "v-list" });
      const tabMap = { model: "models", channels: "channels", persona: "persona", tools: "models", images: "media" };
      for (const it of items) {
        const tone = it.state === "ok" ? "ok" : it.required ? "warn" : "";
        list.appendChild(
          el(
            "div",
            { className: "v-item" },
            el(
              "div",
              { className: "v-item-main" },
              el("div", { className: "v-item-title" }, it.title || it.id),
              el("div", { className: "v-item-meta" }, it.detail || ""),
            ),
            el(
              "div",
              { className: "v-row" },
              badge(it.state === "ok" ? tr("已就绪") : tr("待完善"), tone),
              it.tab
                ? el(
                    "button",
                    {
                      type: "button",
                      className: "v-btn v-btn-soft v-btn-sm",
                      onClick: () => {
                        close();
                        navigate(tabMap[it.tab] || "system");
                      },
                    },
                    tr("前往"),
                  )
                : null,
            ),
          ),
        );
      }
      body.appendChild(list);
    },
  });
}

function openProactiveMorph(triggerEl, recent) {
  openFluidMorphModal({
    triggerEl,
    title: tr("主动联系即时检查"),
    width: 520,
    height: 360,
    renderBody: (body) => {
      const status = (recent && recent.status) || {};
      const outBox = el("pre", { className: "v-pre", hidden: true });
      const runBtn = el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-primary",
          onClick: async () => {
            runBtn.disabled = true;
            try {
              const res = await post("/proactive/test", { send: false });
              outBox.hidden = false;
              outBox.textContent = JSON.stringify(res, null, 2);
              toast(tr("演练完成（未实际发送）"), "ok");
            } catch (err) {
              toast(err.message, "err");
            } finally {
              runBtn.disabled = false;
            }
          },
        },
        tr("演练一次主动判断"),
      );
      const schedBtn = el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-soft",
          onClick: async () => {
            try {
              await post("/proactive/schedule-now", {});
              toast(tr("已排入下一次调度检查"), "ok");
            } catch (err) {
              toast(err.message, "err");
            }
          },
        },
        tr("立刻安排下次检查"),
      );
      body.append(
        el(
          "div",
          { className: "v-col" },
          el("div", { className: "v-card-sub" }, tr("下次计划时间：{0}", status.next_proactive_at || tr("未排期"))),
          el("div", { className: "v-row" }, runBtn, schedBtn),
          outBox,
        ),
      );
    },
  });
}
