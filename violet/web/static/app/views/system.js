/**
 * View 7: Settings & System — Slimmed 6-Group Settings Editor with Dirty Floating Savebar,
 * History/Rollback Bottom Sheet, Legacy DB Cleanup Card, Diagnostics, Pipeline Flow,
 * Run Logs (#log-trace), Version Updates, and Reset / Restart controls.
 */

import { downloadFile, get, post, put } from "../core/api.js";
import { badge, clear, el, emptyState } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { setPendingSettings, setViewHeader, toast } from "../core/store.js";
import { applyCascade } from "../motion/cascade.js";
import { openBottomSheet } from "../motion/sheet.js";
import { attachTiltCards } from "../motion/tilt.js";

let activeSub = "settings";
let activeGroup = "models";
let commonOnly = true;

export async function renderSystem(root) {
  setViewHeader("设置与系统");
  clear(root);

  let renderSeq = 0;
  const body = el("div", { className: "v-col" });
  const tabBtns = {};

  const loadSub = async () => {
    const seq = ++renderSeq;
    for (const [k, b] of Object.entries(tabBtns)) {
      b.classList.toggle("is-active", k === activeSub);
    }
    const staging = el("div", { className: "v-col" });
    if (activeSub === "settings") {
      await renderSettingsEditor(staging, loadSub);
    } else if (activeSub === "maintenance") {
      await renderMaintenance(staging, loadSub);
    } else {
      await renderLogsAndDiag(staging);
    }
    if (seq !== renderSeq || !root.isConnected) return;
    clear(body);
    while (staging.firstChild) {
      body.appendChild(staging.firstChild);
    }
    attachTiltCards(body);
    applyCascade(body, { selector: ".v-card, .v-item", stepMs: 28 });
  };

  const subNav = el(
    "div",
    { className: "v-tabs" },
    ...[
      ["settings", "核心设置"],
      ["maintenance", "数据库与维护"],
      ["logs", "日志与诊断"],
    ].map(([k, label]) => {
      const btn = el(
        "button",
        {
          type: "button",
          className: `v-tab ${activeSub === k ? "is-active" : ""}`,
          onClick: () => {
            if (activeSub === k) return;
            activeSub = k;
            setPendingSettings({});
            loadSub();
          },
        },
        tr(label),
      );
      tabBtns[k] = btn;
      return btn;
    }),
  );

  root.append(subNav, body);
  await loadSub();
}

async function renderSettingsEditor(host, reload) {
  let data = null;
  try {
    data = await get("/api/control/settings");
  } catch (err) {
    host.appendChild(emptyState(err.message));
    return;
  }

  const groups = (data && data.groups) || {};
  const settings = (data && data.settings) || [];
  const groupKeys = Object.keys(groups);
  if (groupKeys.length && !groups[activeGroup]) activeGroup = groupKeys[0];

  const drafts = {};

  const syncDrafts = () => {
    setPendingSettings(drafts, {
      onSave: async () => {
        try {
          const res = await put("/api/control/settings", { changes: drafts, reason: "dashboard" });
          const restartCount = (res.needs_restart || []).length;
          toast(restartCount ? tr("已保存，其中 {0} 项需重启后生效", restartCount) : tr("设置已保存并立即生效"), "ok");
          setPendingSettings({});
          reload();
        } catch (err) {
          toast(err.message, "err");
        }
      },
      onDiscard: () => {
        setPendingSettings({});
        reload();
      },
    });
  };

  const groupTabs = el(
    "div",
    { className: "v-tabs" },
    ...groupKeys.map((gk) =>
      el(
        "button",
        {
          type: "button",
          className: `v-tab ${gk === activeGroup ? "is-active" : ""}`,
          onClick: () => {
            activeGroup = gk;
            renderGroupList();
            for (const b of groupTabs.children) {
              b.classList.toggle("is-active", b.dataset.group === activeGroup);
            }
          },
          dataset: { group: gk },
        },
        tr(groups[gk]),
      ),
    ),
  );

  const filterBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: () => {
        commonOnly = !commonOnly;
        filterBtn.textContent = commonOnly ? tr("显示全部项") : tr("仅看常用项");
        renderGroupList();
      },
    },
    commonOnly ? tr("显示全部项") : tr("仅看常用项"),
  );

  const historyBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-ghost v-btn-sm",
      onClick: () => openHistorySheet(reload),
    },
    tr("修改历史与回滚"),
  );

  const listCard = el("div", { className: "v-card" });

  const renderGroupList = () => {
    clear(listCard);
    const inGroup = settings.filter((s) => s.group === activeGroup);
    const shown = commonOnly ? inGroup.filter((s) => s.common) : inGroup;
    const finalItems = shown.length ? shown : inGroup;

    if (!finalItems.length) {
      listCard.appendChild(emptyState(tr("此分组暂无设置项")));
      return;
    }

    for (const s of finalItems) {
      const curVal = s.key in drafts ? drafts[s.key] : s.value;
      const onChange = (val) => {
        drafts[s.key] = val;
        syncDrafts();
      };
      let ctrl = null;
      if (s.kind === "bool") {
        const inp = el("input", { type: "checkbox", checked: Boolean(curVal), onChange: () => onChange(inp.checked) });
        ctrl = el("label", { className: "v-switch" }, inp, el("span", { className: "v-switch-track" }), el("span", { className: "v-switch-thumb" }));
      } else if (s.kind === "choice") {
        const sel = el(
          "select",
          { className: "v-select", onChange: () => onChange(sel.value) },
          ...(s.choices || []).map((c) => el("option", { value: c.value, selected: String(c.value) === String(curVal) }, c.label)),
        );
        ctrl = sel;
      } else if (s.kind === "prompt_version") {
        const sel = el(
          "select",
          { className: "v-select", onChange: () => onChange(sel.value || null) },
          el("option", { value: "" }, tr("默认提示词")),
          ...(s.choices || []).map((v) => el("option", { value: v, selected: String(v) === String(curVal) }, v)),
        );
        ctrl = sel;
      } else if (s.kind === "secret") {
        const inp = el("input", {
          type: "password",
          className: "v-input",
          placeholder: s.is_set ? tr("已设置（输入新值替换）") : tr("未设置"),
          onInput: () => onChange(inp.value.trim() || null),
        });
        ctrl = inp;
      } else if (s.kind === "int" || s.kind === "float") {
        const inp = el("input", {
          type: "number",
          className: "v-input",
          step: s.kind === "int" ? "1" : "any",
          min: s.min != null ? String(s.min) : undefined,
          max: s.max != null ? String(s.max) : undefined,
          value: curVal != null ? String(curVal) : "",
          onInput: () => onChange(inp.value === "" ? null : Number(inp.value)),
        });
        ctrl = inp;
      } else {
        const inp = el("input", {
          type: "text",
          className: "v-input",
          value: curVal != null ? String(curVal) : "",
          placeholder: s.optional ? tr("可选，留空按默认") : "",
          onInput: () => onChange(inp.value),
        });
        ctrl = inp;
      }

      listCard.appendChild(
        el(
          "div",
          { className: "v-set-row" },
          el(
            "div",
            { className: "v-set-info" },
            el("div", { className: "v-row" }, el("span", { className: "v-label" }, s.label || s.key), s.effect === "restart" ? badge(tr("需重启"), "warn") : null),
            s.help ? el("div", { className: "v-help" }, s.help) : null,
          ),
          el("div", { className: "v-set-ctrl" }, ctrl),
        ),
      );
    }
  };

  renderGroupList();
  host.append(
    el("div", { className: "v-row-between" }, groupTabs, el("div", { className: "v-row" }, filterBtn, historyBtn)),
    listCard,
  );
}

function openHistorySheet(reload) {
  openBottomSheet({
    title: tr("设置修改历史与一键回滚"),
    subtitle: tr("任意一次保存均可完整回滚（密钥除外）"),
    initialSnap: "expanded",
    renderBody: async (body, { close }) => {
      try {
        const rows = (await get("/api/control/settings/history?limit=25")) || [];
        if (!rows.length) {
          body.appendChild(emptyState(tr("暂无修改记录")));
          return;
        }
        const list = el("div", { className: "v-list" });
        for (const r of rows) {
          list.appendChild(
            el(
              "div",
              { className: "v-item" },
              el(
                "div",
                { className: "v-item-main" },
                el("div", { className: "v-item-title" }, `v${r.revision} · ${r.reason || tr("更新设置")}`),
                el("div", { className: "v-item-meta" }, tr("改动 {0} 项 · {1}", (r.changes || []).length, r.actor || "")),
              ),
              el(
                "button",
                {
                  type: "button",
                  className: "v-btn v-btn-soft v-btn-sm",
                  onClick: async () => {
                    await post("/api/control/settings/rollback", { revision: r.revision, confirm: true });
                    toast(tr("已回滚到版本 v{0}", r.revision), "ok");
                    close();
                    reload();
                  },
                },
                tr("回滚"),
              ),
            ),
          );
        }
        body.appendChild(list);
      } catch (err) {
        body.appendChild(emptyState(err.message));
      }
    },
  });
}

async function renderMaintenance(host, reload) {
  const [legacy, upd] = await Promise.all([
    get("/api/control/maintenance/legacy-tables").catch(() => null),
    get("/api/control/update").catch(() => null),
  ]);

  // 1. Legacy DB Table Cleanup Card (Phase 4D)
  const hasLegacy = Boolean(legacy && legacy.has_legacy);
  const scopes = (legacy && legacy.scopes) || {};
  const legacyList = el("div", { className: "v-list" });
  if (hasLegacy) {
    for (const [scope, tables] of Object.entries(scopes)) {
      const desc = Object.entries(tables).map(([t, n]) => `${t} (${n})`).join(" · ");
      legacyList.appendChild(
        el(
          "div",
          { className: "v-item" },
          el("div", { className: "v-item-main" }, el("div", { className: "v-item-title" }, tr("数据库空间：{0}", scope)), el("div", { className: "v-item-meta v-mono" }, desc)),
          badge(tr("{0} 张旧表", Object.keys(tables).length), "warn"),
        ),
      );
    }
  } else {
    legacyList.appendChild(emptyState(tr("数据库很干净，没有检测到已下线功能的残留旧表")));
  }

  const cleanupBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-danger v-btn-sm",
      disabled: !hasLegacy,
      onClick: async () => {
        cleanupBtn.disabled = true;
        try {
          const res = await post("/api/control/maintenance/cleanup-legacy", { confirm: true });
          toast(tr("旧表清理完成并已备份至本地 backups 目录"), "ok");
          if (res.reclaimed_bytes) {
            toast(tr("回收磁盘空间 {0} KB", Math.round(res.reclaimed_bytes / 1024)), "ok");
          }
          reload();
        } catch (err) {
          toast(err.message, "err");
        } finally {
          cleanupBtn.disabled = false;
        }
      },
    },
    tr("备份并清理旧表（VACUUM）"),
  );

  host.appendChild(
    el(
      "div",
      { className: "v-card", dataset: { tilt: "1" } },
      el(
        "div",
        { className: "v-card-head" },
        el("div", null, el("h3", { className: "v-card-title" }, tr("旧版数据库表清理")), el("p", { className: "v-card-sub" }, tr("执行前会自动做 SQLite 在线备份并校验完整性，仅移除已下线功能的空壳/旧表，核心聊天与记忆完好无损"))),
        cleanupBtn,
      ),
      legacyList,
    ),
  );

  // 2. Updates + Service Restart + Reset Controls
  const restartBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: async () => {
        try {
          await post("/api/control/restart", { confirm: true });
          toast(tr("已发出重启指令"), "ok");
        } catch (err) {
          toast(err.message, "err");
        }
      },
    },
    tr("重启服务"),
  );

  const cutBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: async () => {
        await post("/api/control/reset", { cut: true, confirm: true });
        toast(tr("已翻篇：模型不再看到此前的上下文，历史记录仍保留"), "ok");
      },
    },
    tr("对话翻篇"),
  );

  const clearHistoryBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-danger v-btn-sm",
      onClick: async () => {
        if (!window.confirm(tr("确定清空当前人设的全部聊天记录吗？系统会先自动归档备份，不影响渠道与登录态。"))) return;
        clearHistoryBtn.disabled = true;
        try {
          await post("/api/control/reset", { history: true, confirm: true });
          toast(tr("已清空聊天记录（已自动归档备份）"), "ok");
        } catch (err) {
          toast(err.message, "err");
        } finally {
          clearHistoryBtn.disabled = false;
        }
      },
    },
    tr("清空聊天记录"),
  );

  const clearMemoryBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-danger v-btn-sm",
      onClick: async () => {
        if (!window.confirm(tr("确定清空当前人设的全部记忆吗？系统会先自动归档备份。"))) return;
        clearMemoryBtn.disabled = true;
        try {
          await post("/api/control/reset", { memory: true, confirm: true });
          toast(tr("已清空记忆（已自动归档备份）"), "ok");
        } catch (err) {
          toast(err.message, "err");
        } finally {
          clearMemoryBtn.disabled = false;
        }
      },
    },
    tr("清空记忆"),
  );

  const resetCfgBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-danger v-btn-sm",
      onClick: async () => {
        if (!window.confirm(tr("确定将后台配置重置为默认吗？（模型服务与密钥会保留）"))) return;
        await post("/api/control/reset", { config: true, confirm: true });
        toast(tr("已重置配置为默认（保留模型与密钥）"), "ok");
      },
    },
    tr("重置默认配置"),
  );

  host.appendChild(
    el(
      "div",
      { className: "v-grid v-grid-2" },
      el(
        "div",
        { className: "v-card", dataset: { tilt: "1" } },
        el("div", { className: "v-card-head" }, el("div", null, el("h3", { className: "v-card-title" }, tr("版本与服务")), el("p", { className: "v-card-sub" }, tr("当前版本：{0}", (upd && upd.current) || "Violet")))),
        el("div", { className: "v-card-foot" }, restartBtn),
      ),
      el(
        "div",
        { className: "v-card", dataset: { tilt: "1" } },
        el("div", { className: "v-card-head" }, el("div", null, el("h3", { className: "v-card-title" }, tr("翻篇与清空重置")), el("p", { className: "v-card-sub" }, tr("安全维护操作，清空聊天或记忆前均会自动归档备份")))),
        el("div", { className: "v-card-foot" }, cutBtn, clearHistoryBtn, clearMemoryBtn, resetCfgBtn),
      ),
    ),
  );
}

async function renderLogsAndDiag(host) {
  const [diag, flow] = await Promise.all([
    get("/api/control/diagnostics").catch(() => null),
    get("/api/control/flow").catch(() => null),
  ]);

  // 1. Diagnostics
  const diagItems = (diag && diag.items) || [];
  const diagList = el("div", { className: "v-list" });
  if (diagItems.length) {
    for (const d of diagItems.slice(0, 10)) {
      const tone = d.level === "ok" ? "ok" : d.level === "error" ? "danger" : "warn";
      diagList.appendChild(
        el(
          "div",
          { className: "v-item" },
          el("div", { className: "v-item-main" }, el("div", { className: "v-item-title" }, d.title || d.id), el("div", { className: "v-item-meta" }, d.detail || "")),
          badge(d.level || "info", tone),
        ),
      );
    }
  } else {
    diagList.appendChild(emptyState(tr("诊断项全部正常")));
  }

  host.appendChild(
    el(
      "div",
      { className: "v-card" },
      el("div", { className: "v-card-head" }, el("h3", { className: "v-card-title" }, tr("系统自检与诊断"))),
      diagList,
    ),
  );

  // 2. Run Logs Viewer (preserves #log-trace troubleshooting filter)
  const traceCb = el("input", { type: "checkbox", id: "log-trace" });
  const levelSel = el(
    "select",
    { className: "v-select v-select-sm", style: { width: "120px" } },
    el("option", { value: "INFO" }, "INFO"),
    el("option", { value: "WARNING" }, "WARNING"),
    el("option", { value: "ERROR" }, "ERROR"),
    el("option", { value: "DEBUG" }, "DEBUG"),
  );
  const qIn = el("input", { className: "v-input", style: { maxWidth: "220px" }, placeholder: tr("过滤关键字…") });
  const logBox = el("pre", { className: "v-pre" }, tr("加载日志中…"));

  const loadLogs = async () => {
    try {
      const params = new URLSearchParams({
        level: levelSel.value,
        q: qIn.value.trim(),
        limit: "200",
      });
      if (traceCb.checked) params.set("logger", "violet.trace");
      const res = await get(`/api/control/logs?${params.toString()}`);
      const entries = (res && res.entries) || [];
      logBox.textContent = entries.length
        ? entries.map((e) => `${e.time || ""} [${e.level || "INFO"}] ${e.logger || ""} ${e.message || ""}`).join("\n")
        : tr("暂无符合条件的日志记录");
    } catch (err) {
      logBox.textContent = err.message;
    }
  };
  traceCb.addEventListener("change", loadLogs);
  levelSel.addEventListener("change", loadLogs);
  await loadLogs();

  const dlLink = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-ghost v-btn-sm",
      onClick: async (ev) => {
        const b = ev.currentTarget;
        b.disabled = true;
        try {
          await downloadFile("/api/control/logs/download", "violet-logs.txt");
        } catch (err) {
          toast(tr("下载日志失败：{0}", err.message), "err");
        } finally {
          b.disabled = false;
        }
      },
    },
    tr("下载日志"),
  );

  host.appendChild(
    el(
      "div",
      { className: "v-card" },
      el(
        "div",
        { className: "v-card-head" },
        el("div", null, el("h3", { className: "v-card-title" }, tr("运行与排查日志")), el("p", { className: "v-card-sub" }, tr("已自动脱敏 API Key 与令牌"))),
        el(
          "div",
          { className: "v-row" },
          el("label", { className: "v-row", style: { cursor: "pointer", fontSize: "12.5px" } }, traceCb, tr("只看排查日志")),
          levelSel,
          qIn,
          el("button", { type: "button", className: "v-btn v-btn-soft v-btn-sm", onClick: loadLogs }, tr("筛选")),
          dlLink,
        ),
      ),
      logBox,
    ),
  );

  // 3. Recent Pipeline Flow Runs
  const runs = (flow && flow.runs) || [];
  if (runs.length) {
    host.appendChild(
      el(
        "div",
        { className: "v-card" },
        el("div", { className: "v-card-head" }, el("h3", { className: "v-card-title" }, tr("最近对话流水线"))),
        el(
          "div",
          { className: "v-list" },
          ...runs.slice(0, 6).map((r) =>
            el(
              "div",
              { className: "v-item" },
              el("div", { className: "v-item-main" }, el("div", { className: "v-item-title" }, `#${r.id} · ${r.turn_id || ""}`), el("div", { className: "v-item-meta" }, `${r.status || ""} · ${r.total_ms || 0} ms`)),
              badge(r.status || "done", r.status === "ok" ? "ok" : ""),
            ),
          ),
        ),
      ),
    );
  }
}
