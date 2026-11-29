/**
 * Violet Control Center 2.0 — Login page physics & UX enhancer.
 * Zero forbidden DOM/storage sinks; synced with Control Center's violet_theme cookie.
 */

import { attachTiltCard } from "./motion/tilt.js";
import { installPressPhysics } from "./motion/press.js";

function readTheme() {
  const m = document.cookie.match(/(?:^|;\s*)violet_theme=(dark|light)/);
  if (m) return m[1];
  return window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches
    ? "light"
    : "dark";
}

function applyTheme(theme) {
  const next = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  document.cookie = `violet_theme=${next}; Path=/; Max-Age=31536000; SameSite=Lax`;
  const btn = document.getElementById("v-login-theme");
  if (btn) {
    const darkLabel = btn.dataset.labelDark || "深色";
    const lightLabel = btn.dataset.labelLight || "浅色";
    btn.textContent = next === "dark" ? lightLabel : darkLabel;
    btn.setAttribute("aria-pressed", next === "light" ? "true" : "false");
  }
}

function bootLogin() {
  applyTheme(readTheme());
  installPressPhysics();

  const card = document.getElementById("v-login-card");
  if (card) {
    attachTiltCard(card, { maxTilt: 4.5, perspective: 1100 });
  }

  const themeBtn = document.getElementById("v-login-theme");
  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
      applyTheme(cur === "dark" ? "light" : "dark");
    });
  }

  const pw = document.getElementById("v-login-password");
  const eye = document.getElementById("v-login-eye");
  if (pw && eye) {
    const showTxt = eye.dataset.show || "显示";
    const hideTxt = eye.dataset.hide || "隐藏";
    eye.addEventListener("click", () => {
      const showing = pw.type === "text";
      pw.type = showing ? "password" : "text";
      eye.textContent = showing ? showTxt : hideTxt;
      eye.setAttribute("aria-pressed", showing ? "false" : "true");
      pw.focus();
    });
  }

  const form = document.getElementById("v-login-form");
  const submit = document.getElementById("v-login-submit");
  if (form && submit) {
    form.addEventListener("submit", () => {
      submit.classList.add("is-submitting");
    });
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", bootLogin, { once: true });
} else {
  bootLogin();
}
