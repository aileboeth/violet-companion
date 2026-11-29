/**
 * Lightweight reactive UI state, toast notifications & floating savebar controller.
 */

import { clear, el } from "./dom.js";
import { tr } from "./i18n.js";

export const state = {
  view: "overview",
  scope: "main",
  personas: [],
  pendingChanges: {},
  onSavePending: null,
  onDiscardPending: null,
};

export function toast(message, tone = "") {
  const host = document.getElementById("v-toasts");
  if (!host) return;
  const cls = tone ? `v-toast is-${tone}` : "v-toast";
  const node = el("div", { className: cls }, tr(message));
  host.appendChild(node);
  window.setTimeout(() => {
    node.style.opacity = "0";
    node.style.transform = "translate3d(0, 10px, 0)";
    node.style.transition = "opacity 220ms ease, transform 220ms ease";
    window.setTimeout(() => node.remove(), 240);
  }, 3200);
}

export function setPendingSettings(changes, { onSave, onDiscard } = {}) {
  state.pendingChanges = { ...changes };
  if (onSave) state.onSavePending = onSave;
  if (onDiscard) state.onDiscardPending = onDiscard;
  const count = Object.keys(state.pendingChanges).length;
  const bar = document.getElementById("v-savebar");
  const txt = document.getElementById("v-savebar-text");
  if (!bar || !txt) return;
  if (count > 0) {
    txt.textContent = tr("有 {0} 项设置尚未保存", count);
    bar.hidden = false;
  } else {
    bar.hidden = true;
  }
}

export function initSavebar() {
  const saveBtn = document.getElementById("v-savebar-save");
  const discardBtn = document.getElementById("v-savebar-discard");
  if (saveBtn) {
    saveBtn.addEventListener("click", async () => {
      if (typeof state.onSavePending === "function") {
        saveBtn.disabled = true;
        try {
          await state.onSavePending();
        } finally {
          saveBtn.disabled = false;
        }
      }
    });
  }
  if (discardBtn) {
    discardBtn.addEventListener("click", () => {
      if (typeof state.onDiscardPending === "function") {
        state.onDiscardPending();
      } else {
        setPendingSettings({});
      }
    });
  }
}

export function initTheme() {
  const match = document.cookie.match(/(?:^|;\s*)violet_theme=(dark|light)/);
  const preferred = match
    ? match[1]
    : window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches
      ? "light"
      : "dark";
  applyTheme(preferred);
  const btn = document.getElementById("v-theme-btn");
  if (btn) {
    btn.addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
      applyTheme(cur === "dark" ? "light" : "dark");
    });
  }
}

export function applyTheme(theme) {
  const next = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  document.cookie = `violet_theme=${next}; Path=/; Max-Age=31536000; SameSite=Lax`;
  const btn = document.getElementById("v-theme-btn");
  if (btn) {
    btn.textContent = next === "dark" ? tr("浅色") : tr("深色");
  }
}

export function setViewHeader(title, moodInfo = null) {
  const titleEl = document.getElementById("v-page-title");
  if (titleEl) titleEl.textContent = tr(title);
  const chip = document.getElementById("v-mood-chip");
  if (chip && moodInfo) {
    clear(chip);
    if (moodInfo.enabled) {
      chip.hidden = false;
      chip.className = `v-status-chip ${moodInfo.state === "ok" ? "v-badge-ok" : moodInfo.state === "warn" ? "v-badge-warn" : ""}`;
      chip.appendChild(el("span", { className: "v-dot" }));
      chip.appendChild(document.createTextNode(tr("心情：{0}", tr(moodInfo.label || "平静"))));
    } else {
      chip.hidden = true;
    }
  }
}
