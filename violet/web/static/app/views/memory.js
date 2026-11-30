/**
 * View 4: Memory & Records — 4-Layer Memory Explorer (Profile Facts, Situations,
 * Preferences, Event & Core Memories), Read-Only Chat History + Generic Standard-Format
 * Chat Import (violet-chat-export v1), Reminders, and University Class Schedule.
 */

import { api, del, downloadFile, get, post, put } from "../core/api.js";
import { badge, clear, el, emptyState } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { setViewHeader, toast } from "../core/store.js";
import { applyCascade } from "../motion/cascade.js";
import { openFluidMorphModal } from "../motion/morph.js";
import { openBottomSheet } from "../motion/sheet.js";

let activeSubtab = "memories";

export async function renderMemory(root) {
  setViewHeader("记忆与记录");
  clear(root);

  let renderSeq = 0;
  const tabDefs = [
    ["memories", "记忆与档案"],
    ["history", "聊天记录与导入"],
    ["schedule", "提醒与课表"],
  ];

  const body = el("div", { className: "v-col" });
  const tabButtons = {};

  const loadSubtab = async () => {
    const seq = ++renderSeq;
    for (const [k, btn] of Object.entries(tabButtons)) {
      btn.classList.toggle("is-active", k === activeSubtab);
    }
    const staging = el("div", { className: "v-col" });
    if (activeSubtab === "memories") {
      await renderMemoryLayers(staging, loadSubtab);
    } else if (activeSubtab === "history") {
      await renderHistoryAndImport(staging, loadSubtab);
    } else {
      await renderRemindersAndSchedule(staging, loadSubtab);
    }
    if (seq !== renderSeq || !root.isConnected) return;
    clear(body);
    while (staging.firstChild) {
      body.appendChild(staging.firstChild);
    }
    applyCascade(body, { selector: ".v-card, .v-item", stepMs: 28 });
  };

  const subNav = el(
    "div",
    { className: "v-tabs" },
    ...tabDefs.map(([key, label]) => {
      const btn = el(
        "button",
        {
          type: "button",
          className: `v-tab ${activeSubtab === key ? "is-active" : ""}`,
          onClick: () => {
            if (activeSubtab === key) return;
            activeSubtab = key;
            loadSubtab();
          },
        },
        tr(label),
      );
      tabButtons[key] = btn;
      return btn;
    }),
  );

  root.append(subNav, body);
  await loadSubtab();
}

async function renderMemoryLayers(host, reload) {
  let profile = null;
  let mems = null;
  try {
    [profile, mems] = await Promise.all([
      get("/api/profile").catch(() => null),
      get("/api/control/memories?limit=60").catch(() => null),
    ]);
  } catch (err) {
    host.appendChild(emptyState(err.message));
    return;
  }

  // Profile Facts + Live Situations + Preferences
  const facts = (profile && Array.isArray(profile.facts) ? profile.facts : []);
  const situations = profile && profile.situations
    ? (Array.isArray(profile.situations) ? profile.situations : (profile.situations.current || []))
    : [];
  const prefs = profile && profile.preferences
    ? (Array.isArray(profile.preferences) ? profile.preferences : (profile.preferences.all || []))
    : [];

  const factList = el("div", { className: "v-list" });
  if (facts.length) {
    for (const f of facts.slice(0, 20)) {
      const fKey = f.fact_key || f.key || "fact";
      factList.appendChild(
        el(
          "div",
          { className: "v-item" },
          el(
            "div",
            { className: "v-item-main" },
            el("div", { className: "v-item-title" }, `${fKey}：${f.value || ""}`),
            el("div", { className: "v-item-meta" }, f.evidence || f.source || ""),
          ),
          el(
            "button",
            {
              type: "button",
              className: "v-btn v-btn-danger v-btn-sm",
              onClick: async () => {
                await del(`/api/profile/facts/${f.id}`);
                toast(tr("已删除档案事实"), "ok");
                reload();
              },
            },
            tr("删除"),
          ),
        ),
      );
    }
  } else {
    factList.appendChild(emptyState(tr("暂无用户档案事实")));
  }

  const prefList = el("div", { className: "v-list" });
  if (prefs.length) {
    for (const p of prefs) {
      const pKey = p.pref_key || p.key || "pref";
      prefList.appendChild(
        el(
          "div",
          { className: "v-item" },
          el(
            "div",
            { className: "v-item-main" },
            el("div", { className: "v-item-title" }, `${pKey} = ${p.value || ""}`),
            el("div", { className: "v-item-meta" }, p.origin || "explicit"),
          ),
          el(
            "button",
            {
              type: "button",
              className: "v-btn v-btn-ghost v-btn-sm",
              onClick: async () => {
                await del(`/api/profile/preferences/${encodeURIComponent(pKey)}`);
                toast(tr("已清除偏好"), "ok");
                reload();
              },
            },
            tr("移除"),
          ),
        ),
      );
    }
  } else {
    prefList.appendChild(emptyState(tr("暂无显式交流偏好")));
  }

  const addFactPill = el(
    "button",
    {
      type: "button",
      className: "v-pill v-pill-primary",
      onClick: (ev) =>
        openFluidMorphModal({
          triggerEl: ev.currentTarget,
          title: tr("添加用户档案事实"),
          width: 480,
          height: 320,
          renderBody: (b, { close }) => {
            const keyIn = el("input", { className: "v-input", placeholder: tr("例如：interest / residence.usual / other") });
            const valIn = el("input", { className: "v-input", placeholder: tr("例如：喜欢摄影和轻音乐") });
            const save = el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-primary",
                onClick: async () => {
                  await post("/api/profile/facts", { key: keyIn.value.trim() || "other", value: valIn.value.trim() });
                  toast(tr("已添加档案事实"), "ok");
                  close();
                  reload();
                },
              },
              tr("保存"),
            );
            b.append(
              el(
                "div",
                { className: "v-col" },
                el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("键名")), keyIn),
                el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("内容")), valIn),
                el("div", { className: "v-row" }, save),
              ),
            );
          },
        }),
    },
    tr("新增事实"),
  );

  host.appendChild(
    el(
      "div",
      { className: "v-grid v-grid-2" },
      el(
        "div",
        { className: "v-card" },
        el("div", { className: "v-card-head" }, el("div", null, el("h3", { className: "v-card-title" }, tr("用户档案事实")), el("p", { className: "v-card-sub" }, tr("稳定特征与当前状态（{0} 条）", facts.length + situations.length))), addFactPill),
        factList,
      ),
      el(
        "div",
        { className: "v-card" },
        el("div", { className: "v-card-head" }, el("div", null, el("h3", { className: "v-card-title" }, tr("显式交流偏好")), el("p", { className: "v-card-sub" }, tr("仅保存你明确提出的沟通要求")))),
        prefList,
      ),
    ),
  );

  // Event & Core Memories with Search
  const searchIn = el("input", { className: "v-input", style: { maxWidth: "280px" }, placeholder: tr("搜索事件或核心记忆…") });
  const memList = el("div", { className: "v-list" });

  const renderMemItems = (data) => {
    clear(memList);
    const events = (data && data.events) || [];
    const core = (data && data.core) || [];
    const combined = [
      ...events.map((e) => ({ kind: "event", id: e.id, text: e.content, meta: `${e.progress || "unknown"} · ${(e.created_at || "").slice(0, 10)}`, raw: e })),
      ...core.map((c) => ({ kind: "core", id: c.id, text: c.content, meta: `${c.category || "core"} · ${c.memory_key || ""}`, raw: c })),
    ];
    if (!combined.length) {
      memList.appendChild(emptyState(tr("暂无匹配的记忆记录")));
      return;
    }
    for (const item of combined.slice(0, 40)) {
      memList.appendChild(
        el(
          "div",
          { className: "v-item" },
          el(
            "div",
            { className: "v-item-main" },
            el("div", { className: "v-item-title" }, item.text),
            el("div", { className: "v-item-meta" }, item.meta),
          ),
          el(
            "div",
            { className: "v-row" },
            badge(item.kind === "core" ? tr("核心") : tr("事件"), item.kind === "core" ? "accent" : ""),
            el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-soft v-btn-sm",
                onClick: () => openMemorySheet(item, () => loadMems(searchIn.value.trim())),
              },
              tr("管理"),
            ),
          ),
        ),
      );
    }
  };

  const loadMems = async (q = "") => {
    const res = await get(`/api/control/memories?limit=60&q=${encodeURIComponent(q)}`);
    renderMemItems(res);
  };

  const searchBtn = el("button", { type: "button", className: "v-btn v-btn-soft v-btn-sm", onClick: () => loadMems(searchIn.value.trim()) }, tr("搜索"));
  renderMemItems(mems);

  host.appendChild(
    el(
      "div",
      { className: "v-card" },
      el("div", { className: "v-card-head" }, el("div", null, el("h3", { className: "v-card-title" }, tr("事件记忆与核心记忆")), el("p", { className: "v-card-sub" }, tr("支持查看修订历史、直接纠正或彻底遗忘"))), el("div", { className: "v-row" }, searchIn, searchBtn)),
      memList,
    ),
  );
}

function openMemorySheet(item, reload) {
  openBottomSheet({
    title: tr("管理记忆 #{0}", item.id),
    subtitle: item.meta,
    initialSnap: "expanded",
    renderBody: (body, { close }) => {
      const editIn = el("textarea", { className: "v-textarea", value: item.text });
      const saveBtn = el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-primary v-btn-sm",
          onClick: async () => {
            await post(`/api/control/memories/${item.kind}/${item.id}/correct`, { content: editIn.value.trim(), reason: "dashboard" });
            toast(tr("记忆已纠正"), "ok");
            close();
            reload();
          },
        },
        tr("保存纠正"),
      );
      const delBtn = el(
        "button",
        {
          type: "button",
          className: "v-btn v-btn-danger v-btn-sm",
          onClick: async () => {
            await post(`/api/control/memories/${item.kind}/${item.id}/delete`, { reason: "dashboard" });
            toast(tr("已删除该记忆"), "ok");
            close();
            reload();
          },
        },
        tr("删除"),
      );
      const forgetBtn =
        item.kind === "event"
          ? el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-danger v-btn-sm",
                onClick: async () => {
                  await post(`/api/control/memories/event/${item.id}/forget`, { confirm: true });
                  toast(tr("已彻底遗忘并脱敏"), "ok");
                  close();
                  reload();
                },
              },
              tr("彻底遗忘"),
            )
          : null;
      body.append(
        el(
          "div",
          { className: "v-col" },
          el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("记忆内容")), editIn),
          el("div", { className: "v-row" }, saveBtn, delBtn, forgetBtn),
        ),
      );
    },
  });
}

async function renderHistoryAndImport(host, reload) {
  // 1. Generic Standard Chat Import Card (violet-chat-export v1)
  const fileIn = el("input", { type: "file", accept: ".json,.jsonl,application/json,text/plain", className: "v-input" });
  const previewBox = el("div", { className: "v-col", hidden: true });
  const uploadBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: async () => {
        if (!fileIn.files || !fileIn.files[0]) {
          toast(tr("请先选择聊天记录文件（JSON / JSONL）"), "err");
          return;
        }
        uploadBtn.disabled = true;
        try {
          const file = fileIn.files[0];
          const res = await api("/api/control/chat-import/upload", {
            method: "POST",
            body: file,
            headers: {
              "X-Filename": encodeURIComponent(file.name || "chat.json"),
              "Content-Type": file.type || "application/octet-stream",
            },
          });
          clear(previewBox);
          previewBox.hidden = false;
          const summary = res.summary || {};
          const commitBtn = el(
            "button",
            {
              type: "button",
              className: "v-btn v-btn-primary v-btn-sm",
              onClick: async () => {
                commitBtn.disabled = true;
                try {
                  const out = await post(`/api/control/chat-import/${res.token}/commit`, { confirm: true, include_memories: true });
                  toast(tr("导入完成：消息 {0} 条，记忆 {1} 条", out.imported_messages || 0, out.imported_memories || 0), "ok");
                  previewBox.hidden = true;
                  reload();
                } catch (err) {
                  toast(err.message, "err");
                } finally {
                  commitBtn.disabled = false;
                }
              },
            },
            tr("确认导入"),
          );
          previewBox.append(
            el(
              "div",
              { className: "v-item" },
              el(
                "div",
                { className: "v-item-main" },
                el("div", { className: "v-item-title" }, tr("解析成功：共 {0} 条消息，{1} 条记忆", summary.messages || 0, summary.memories || 0)),
                el("div", { className: "v-item-meta" }, tr("格式：{0} · 去重跳过 {1} 条", summary.format || "violet-chat-export", summary.duplicates || 0)),
              ),
              commitBtn,
            ),
          );
        } catch (err) {
          toast(err.message, "err");
        } finally {
          uploadBtn.disabled = false;
        }
      },
    },
    tr("上传并预览"),
  );

  const runDl = async (btn, url, fallback) => {
    btn.disabled = true;
    try {
      await downloadFile(url, fallback);
    } catch (err) {
      toast(tr("下载失败：{0}", err.message), "err");
    } finally {
      btn.disabled = false;
    }
  };

  const tplBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: (ev) => runDl(ev.currentTarget, "/api/control/chat-import/template?download=1", "violet-chat-import-template.json"),
    },
    tr("下载标准格式模板"),
  );
  const exportBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-ghost v-btn-sm",
      onClick: (ev) => {
        const now = new Date();
        const toDay = now.toISOString().slice(0, 10);
        const fromDate = new Date(now.getTime() - 365 * 86400000);
        const fromDay = fromDate.toISOString().slice(0, 10);
        runDl(ev.currentTarget, `/api/control/messages/export?from=${fromDay}&to=${toDay}`, `violet-chat-${fromDay}-${toDay}.json`);
      },
    },
    tr("导出当前记录"),
  );

  const importCard = el(
    "div",
    { className: "v-card" },
    el(
      "div",
      { className: "v-card-head" },
      el("div", null, el("h3", { className: "v-card-title" }, tr("通用标准聊天记录导入")), el("p", { className: "v-card-sub" }, tr("支持 violet-chat-export v1 JSON、Violet 导出 JSON 与 JSONL，导入前可预览校验"))),
      el("div", { className: "v-row" }, tplBtn, exportBtn),
    ),
    el("div", { className: "v-col" }, el("div", { className: "v-row" }, el("div", { style: { flex: "1", minWidth: "220px" } }, fileIn), uploadBtn), previewBox),
  );

  // 2. Read-Only Chat History Browser (fetch BEFORE appending so both cards enter in one frame)
  const qIn = el("input", { className: "v-input", style: { maxWidth: "260px" }, placeholder: tr("按关键词搜索聊天记录…") });
  const feed = el("div", { className: "v-chat-feed" });

  const loadMsgs = async (q = "") => {
    clear(feed);
    try {
      const data = await get(`/api/control/messages?limit=60&q=${encodeURIComponent(q)}`);
      const rows = (data && data.messages) || [];
      if (!rows.length) {
        feed.appendChild(emptyState(tr("暂无聊天记录")));
        return;
      }
      for (const m of rows) {
        const isUser = m.role === "user";
        feed.appendChild(
          el(
            "div",
            { className: `v-bubble ${isUser ? "v-bubble-user" : "v-bubble-ai"}` },
            m.content || "",
            el("div", { className: "v-bubble-time" }, (m.created_at || "").slice(0, 19).replace("T", " ")),
          ),
        );
      }
    } catch (err) {
      feed.appendChild(emptyState(err.message));
    }
  };
  await loadMsgs();

  const clearHistBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-danger v-btn-sm",
      onClick: async () => {
        if (!window.confirm(tr("确定清空当前人设的全部聊天记录吗？系统会先自动归档备份，不影响渠道与登录态。"))) return;
        clearHistBtn.disabled = true;
        try {
          await post("/api/control/reset", { history: true, confirm: true });
          toast(tr("已清空聊天记录（已自动归档备份）"), "ok");
          reload();
        } catch (err) {
          toast(err.message, "err");
        } finally {
          clearHistBtn.disabled = false;
        }
      },
    },
    tr("清空聊天记录"),
  );

  const historyCard = el(
    "div",
    { className: "v-card" },
    el(
      "div",
      { className: "v-card-head" },
      el("div", null, el("h3", { className: "v-card-title" }, tr("聊天记录")), el("p", { className: "v-card-sub" }, tr("完整留存对话上下文，支持按词检索或归档后清空"))),
      el("div", { className: "v-row" }, qIn, el("button", { type: "button", className: "v-btn v-btn-soft v-btn-sm", onClick: () => loadMsgs(qIn.value.trim()) }, tr("检索")), clearHistBtn),
    ),
    feed,
  );

  host.append(importCard, historyCard);
}

async function renderRemindersAndSchedule(host, reload) {
  const [remData, schedData] = await Promise.all([
    get("/api/control/reminders").catch(() => null),
    get("/api/control/schedule").catch(() => null),
  ]);

  const reminders = (remData && remData.reminders) || [];
  const remList = el("div", { className: "v-list" });
  if (reminders.length) {
    for (const r of reminders) {
      remList.appendChild(
        el(
          "div",
          { className: "v-item" },
          el(
            "div",
            { className: "v-item-main" },
            el("div", { className: "v-item-title" }, r.content || ""),
            el("div", { className: "v-item-meta" }, `${(r.due_at || "").slice(0, 16).replace("T", " ")} · ${r.status}`),
          ),
          r.status === "pending"
            ? el(
                "button",
                {
                  type: "button",
                  className: "v-btn v-btn-danger v-btn-sm",
                  onClick: async () => {
                    await post(`/api/control/reminders/${r.id}/cancel`, {});
                    toast(tr("已取消提醒"), "ok");
                    reload();
                  },
                },
                tr("取消"),
              )
            : badge(r.status || "done"),
        ),
      );
    }
  } else {
    remList.appendChild(emptyState(tr("暂无待触发的提醒或约定")));
  }

  const dlTemplate = async (btn, kind, fallbackName) => {
    btn.disabled = true;
    try {
      await downloadFile(`/api/control/schedule/template/${kind}`, fallbackName);
      toast(tr("课表模板已开始下载"), "ok");
    } catch (err) {
      toast(tr("下载课表模板失败：{0}", err.message), "err");
    } finally {
      btn.disabled = false;
    }
  };

  const termBadge = (t) => {
    const st = String(t.state || (t.active ? "active" : "archived")).toLowerCase();
    if (st === "active") return badge(tr("当前学期"), "ok");
    if (st === "upcoming") return badge(tr("即将开始"), "accent");
    if (st === "past") return badge(tr("已结束"));
    return badge(tr("已归档"));
  };

  const terms = (schedData && schedData.terms) || [];
  const termList = el("div", { className: "v-list" });
  if (terms.length) {
    for (const t of terms) {
      const courseMeta = t.courses != null ? ` · ${tr("{0} 门课", t.courses)}` : "";
      termList.appendChild(
        el(
          "div",
          { className: "v-item" },
          el(
            "div",
            { className: "v-item-main" },
            el("div", { className: "v-item-title" }, t.name || tr("学期 #{0}", t.id)),
            el("div", { className: "v-item-meta" }, `${t.start_date || ""} ~ ${t.end_date || ""}${courseMeta}`),
          ),
          el(
            "div",
            { className: "v-row" },
            termBadge(t),
            el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-ghost v-btn-sm",
                onClick: async (ev) => {
                  const btn = ev.currentTarget;
                  btn.disabled = true;
                  try {
                    await downloadFile(`/api/control/schedule/export?term_id=${t.id}&format=json`, `violet-schedule-term${t.id}.json`);
                  } catch (err) {
                    toast(tr("导出失败：{0}", err.message), "err");
                  } finally {
                    btn.disabled = false;
                  }
                },
              },
              tr("导出"),
            ),
          ),
        ),
      );
    }
  } else {
    termList.appendChild(emptyState(tr("尚未导入学期课表")));
  }

  host.appendChild(
    el(
      "div",
      { className: "v-grid v-grid-2" },
      el("div", { className: "v-card" }, el("div", { className: "v-card-head" }, el("h3", { className: "v-card-title" }, tr("约定与提醒"))), remList),
      el(
        "div",
        { className: "v-card" },
        el(
          "div",
          { className: "v-card-head" },
          el("h3", { className: "v-card-title" }, tr("高校课表")),
          el(
            "div",
            { className: "v-row" },
            el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-soft v-btn-sm",
                onClick: (ev) => dlTemplate(ev.currentTarget, "json", "schedule_template.json"),
              },
              tr("下载 JSON 模板"),
            ),
            el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-ghost v-btn-sm",
                onClick: (ev) => dlTemplate(ev.currentTarget, "csv", "schedule_template.csv"),
              },
              tr("CSV 模板"),
            ),
          ),
        ),
        termList,
      ),
    ),
  );
}
