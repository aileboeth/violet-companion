/**
 * Interaction #2: Pill Button -> Modal Panel Fluid Morph.
 * Seamlessly morphs position, width, height, and border-radius from the trigger pill
 * into the modal container along a high-damping fluid spring curve, and reverses on close.
 */

import { clear, el } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { animateSpringGroup } from "./spring.js";

let activeCleanup = null;

export function openFluidMorphModal({ triggerEl, title, width = 560, height = 460, renderBody }) {
  if (activeCleanup) activeCleanup();

  const root = document.getElementById("v-morph-root");
  if (!root) return { close: () => {} };
  clear(root);
  root.hidden = false;

  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const targetW = Math.min(width, vw - 28);
  const targetH = Math.min(height, vh - 40);
  const targetX = Math.round((vw - targetW) / 2);
  const targetY = Math.round((vh - targetH) / 2);

  const srcRect = triggerEl
    ? triggerEl.getBoundingClientRect()
    : { left: vw / 2 - 64, top: vh / 2 - 20, width: 128, height: 40 };

  const backdrop = el("div", { className: "v-backdrop" });
  const bodyEl = el("div", { className: "v-panel-body is-morphing" });
  const closeBtn = el("button", { type: "button", className: "v-btn v-btn-ghost v-btn-sm", "aria-label": tr("关闭") }, "✕");
  const headEl = el(
    "div",
    { className: "v-panel-head" },
    el("h2", { className: "v-panel-title" }, tr(title)),
    closeBtn,
  );
  const panel = el("div", { className: "v-morph-panel", role: "dialog", "aria-modal": "true" }, headEl, bodyEl);
  root.append(backdrop, panel);

  const applyBox = (b) => {
    panel.style.left = `${b.x.toFixed(1)}px`;
    panel.style.top = `${b.y.toFixed(1)}px`;
    panel.style.width = `${Math.max(40, b.w).toFixed(1)}px`;
    panel.style.height = `${Math.max(32, b.h).toFixed(1)}px`;
    panel.style.borderRadius = `${Math.max(12, b.r).toFixed(1)}px`;
  };

  const fromBox = {
    x: srcRect.left,
    y: srcRect.top,
    w: srcRect.width,
    h: srcRect.height,
    r: Math.min(srcRect.height / 2, 999),
  };
  const toBox = { x: targetX, y: targetY, w: targetW, h: targetH, r: 22 };
  applyBox(fromBox);

  let stopAnim = null;
  let closing = false;
  let currentBox = { ...fromBox };

  if (triggerEl) triggerEl.style.opacity = "0";
  requestAnimationFrame(() => backdrop.classList.add("is-open"));

  // High-damping fluid curve (fluid morph without harsh bounce)
  stopAnim = animateSpringGroup({
    from: fromBox,
    to: toBox,
    stiffness: 270,
    damping: 30,
    precision: 0.4,
    onUpdate: (b) => {
      currentBox = { ...b };
      applyBox(b);
      if (b.w > targetW * 0.72) {
        bodyEl.classList.remove("is-morphing");
      }
    },
    onComplete: () => {
      bodyEl.classList.remove("is-morphing");
    },
  });

  const close = () => {
    if (closing) return;
    closing = true;
    if (stopAnim) stopAnim();
    window.removeEventListener("keydown", onKey);
    backdrop.classList.remove("is-open");
    bodyEl.classList.add("is-morphing");

    const backRect = triggerEl && document.body.contains(triggerEl)
      ? triggerEl.getBoundingClientRect()
      : srcRect;
    const backBox = {
      x: backRect.left,
      y: backRect.top,
      w: backRect.width,
      h: backRect.height,
      r: Math.min(backRect.height / 2, 999),
    };

    stopAnim = animateSpringGroup({
      from: currentBox,
      to: backBox,
      stiffness: 320,
      damping: 32,
      precision: 0.6,
      onUpdate: applyBox,
      onComplete: () => {
        if (triggerEl) triggerEl.style.opacity = "";
        clear(root);
        root.hidden = true;
        activeCleanup = null;
      },
    });
  };

  const onKey = (ev) => {
    if (ev.key === "Escape") close();
  };
  window.addEventListener("keydown", onKey);
  backdrop.addEventListener("click", close);
  closeBtn.addEventListener("click", close);

  if (typeof renderBody === "function") {
    renderBody(bodyEl, { close });
  }

  activeCleanup = () => {
    if (stopAnim) stopAnim();
    window.removeEventListener("keydown", onKey);
    if (triggerEl) triggerEl.style.opacity = "";
    clear(root);
    root.hidden = true;
    activeCleanup = null;
  };

  return { close, panel, bodyEl };
}
