/**
 * Violet Control Center 2.0 Entry Point
 * Wires navigation, persona scope selector, theme/language switchers,
 * Fluid Morph quick-test pill, global button press overshoot physics, and i18n observer.
 */

import { get, post, setApiScope } from "./core/api.js";
import { badge, clear, el } from "./core/dom.js";
import { currentLang, installObserver, setLanguage, tr } from "./core/i18n.js";
import { initSavebar, initTheme, setPendingSettings, state, toast } from "./core/store.js";
import { openFluidMorphModal } from "./motion/morph.js";
import { installPressPhysics } from "./motion/press.js";
import { renderChannels } from "./views/channels.js";
import { renderMedia } from "./views/media.js";
import { renderMemory } from "./views/memory.js";
import { renderModels } from "./views/models.js";
import { renderOverview } from "./views/overview.js";
import { renderPersona } from "./views/persona.js";
import { renderSystem } from "./views/system.js";

const VIEWS = {
  overview: renderOverview,
  persona: renderPersona,
  channels: renderChannels,
  memory: renderMemory,
  media: renderMedia,
  models: renderModels,
  system: renderSystem,
};

const HASH_ALIASES = {
  memories: "memory",
  history: "memory",
  schedule: "memory",
  stickers: "media",
  images: "media",
  model: "models",
  tools: "models",
  settings: "system",
  logs: "system",
};

function resolveView(raw) {
  const clean = String(raw || "").replace(/^#/, "").trim().toLowerCase();
  if (VIEWS[clean]) return clean;
  if (HASH_ALIASES[clean]) return HASH_ALIASES[clean];
  return "overview";
}

function updateActiveNav(view) {
  for (const btn of document.querySelectorAll("[data-view]")) {
    btn.classList.toggle("is-active", btn.dataset.view === view);
  }
}

async function navigate(view, { pushHash = true } = {}) {
  const target = resolveView(view);
  state.view = target;
  setPendingSettings({});
  updateActiveNav(target);
  if (pushHash && window.location.hash !== `#${target}`) {
    window.history.replaceState(null, "", `#${target}`);
  }
  const main = document.getElementById("v-main");
  if (!main) return;
  await VIEWS[target](main, { navigate });
}

async function loadPersonaScopes() {
  const wrap = document.getElementById("v-scope-wrap");
  const sel = document.getElementById("v-scope-select");
  if (!wrap || !sel) return;
  try {
    const res = await get("/api/control/personas");
    const list = (res && res.personas) || [];
    state.personas = list;
    if (list.length <= 1) {
      wrap.hidden = true;
      return;
    }
    clear(sel);
    for (const p of list) {
      sel.appendChild(el("option", { value: p.scope }, `${p.label || p.scope} (${p.messages || 0})`));
    }
    wrap.hidden = false;
    sel.addEventListener("change", () => {
      state.scope = sel.value;
      setApiScope(sel.value);
      navigate(state.view, { pushHash: false });
    });
  } catch {
    wrap.hidden = true;
  }
}

function bindTopbarActions() {
  const refreshBtn = document.getElementById("v-refresh-btn");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => navigate(state.view, { pushHash: false }));
  }

  // Fluid Morph Quick Self-Check Modal (Interaction #2 right from the global header pill!)
  const quickPill = document.getElementById("v-quick-test-pill");
  if (quickPill) {
    quickPill.addEventListener("click", () => {
      openFluidMorphModal({
        triggerEl: quickPill,
        title: tr("快速系统自检"),
        width: 540,
        height: 400,
        renderBody: async (body) => {
          body.appendChild(el("div", { className: "v-help" }, tr("正在检查模型、服务状态与数据库健康…")));
          try {
            const [diag, legacy] = await Promise.all([
              get("/api/control/diagnostics").catch(() => null),
              get("/api/control/maintenance/legacy-tables").catch(() => null),
            ]);
            clear(body);
            const list = el("div", { className: "v-list" });
            const items = (diag && diag.items) || [];
            for (const d of items.slice(0, 6)) {
              const tone = d.level === "ok" ? "ok" : d.level === "error" ? "danger" : "warn";
              list.appendChild(
                el(
                  "div",
                  { className: "v-item" },
                  el("div", { className: "v-item-main" }, el("div", { className: "v-item-title" }, d.title || d.id), el("div", { className: "v-item-meta" }, d.detail || "")),
                  badge(d.level || "info", tone),
                ),
              );
            }
            if (legacy) {
              list.appendChild(
                el(
                  "div",
                  { className: "v-item" },
                  el("div", { className: "v-item-main" }, el("div", { className: "v-item-title" }, tr("旧版数据库残留检查")), el("div", { className: "v-item-meta" }, legacy.has_legacy ? tr("发现 {0} 张旧表可安全清理", legacy.total_tables) : tr("数据库无残留旧表"))),
                  badge(legacy.has_legacy ? tr("可清理") : tr("洁净"), legacy.has_legacy ? "warn" : "ok"),
                ),
              );
            }
            const testBtn = el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-primary v-btn-sm",
                onClick: async () => {
                  testBtn.disabled = true;
                  try {
                    const r = await post("/api/control/setup/test-model", {});
                    toast(tr("主模型连通正常（{0} ms）", r.latency_ms || 0), "ok");
                  } catch (err) {
                    toast(err.message, "err");
                  } finally {
                    testBtn.disabled = false;
                  }
                },
              },
              tr("测试主模型连通"),
            );
            body.append(el("div", { className: "v-col" }, list, el("div", { className: "v-row" }, testBtn)));
          } catch (err) {
            clear(body);
            body.appendChild(el("div", { className: "v-empty" }, err.message));
          }
        },
      });
    });
  }

  const langBtn = document.getElementById("v-lang-btn");
  if (langBtn) {
    const lang = currentLang();
    langBtn.textContent = lang === "en" ? "中文" : "EN";
    langBtn.addEventListener("click", () => setLanguage(lang === "en" ? "zh-CN" : "en"));
  }

  const logoutBtn = document.getElementById("v-logout-btn");
  if (logoutBtn) {
    logoutBtn.addEventListener("click", async () => {
      try {
        await post("/auth/logout", {});
      } catch {
        // redirect either way
      }
      window.location.href = "/auth/login";
    });
  }
}

async function boot() {
  initTheme();
  initSavebar();
  installPressPhysics();
  installObserver();
  bindTopbarActions();

  for (const btn of document.querySelectorAll("[data-view]")) {
    btn.addEventListener("click", () => navigate(btn.dataset.view));
  }
  window.addEventListener("hashchange", () => navigate(window.location.hash, { pushHash: false }));

  await loadPersonaScopes();
  await navigate(window.location.hash || "overview", { pushHash: false });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}
