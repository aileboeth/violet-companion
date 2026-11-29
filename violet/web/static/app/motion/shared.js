/**
 * Interaction #3: Shared Element Transition (Card -> Detail View).
 * Continuously scales and recedes the background stage while smoothly expanding
 * the originating card container into a full detail surface, and reverses back on close.
 */

import { clear, el } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { animateSpringGroup } from "./spring.js";

let activeTeardown = null;

export function openSharedDetail({ sourceCard, title, subtitle = "", maxWidth = 780, renderDetail }) {
  if (activeTeardown) activeTeardown();

  const root = document.getElementById("v-shared-root");
  const stage = document.getElementById("v-stage");
  if (!root) return { close: () => {} };
  clear(root);
  root.hidden = false;

  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const targetW = Math.min(maxWidth, vw - 28);
  const targetH = Math.min(vh - 48, 760);
  const targetX = Math.round((vw - targetW) / 2);
  const targetY = Math.round((vh - targetH) / 2);

  const srcRect = sourceCard
    ? sourceCard.getBoundingClientRect()
    : { left: vw / 2 - 140, top: vh / 2 - 90, width: 280, height: 180 };

  const backdrop = el("div", { className: "v-backdrop" });
  const bodyEl = el("div", { className: "v-panel-body is-morphing" });
  const closeBtn = el("button", { type: "button", className: "v-btn v-btn-soft v-btn-sm" }, tr("返回"));
  const headEl = el(
    "div",
    { className: "v-panel-head" },
    el(
      "div",
      null,
      el("h2", { className: "v-panel-title" }, tr(title)),
      subtitle ? el("div", { className: "v-card-sub" }, tr(subtitle)) : null,
    ),
    closeBtn,
  );
  const panel = el("div", { className: "v-shared-panel", role: "dialog", "aria-modal": "true" }, headEl, bodyEl);
  root.append(backdrop, panel);

  const applyBox = (b) => {
    panel.style.left = `${b.x.toFixed(1)}px`;
    panel.style.top = `${b.y.toFixed(1)}px`;
    panel.style.width = `${Math.max(80, b.w).toFixed(1)}px`;
    panel.style.height = `${Math.max(60, b.h).toFixed(1)}px`;
    panel.style.borderRadius = `${Math.max(14, b.r).toFixed(1)}px`;
  };

  const fromBox = { x: srcRect.left, y: srcRect.top, w: srcRect.width, h: srcRect.height, r: 18 };
  const toBox = { x: targetX, y: targetY, w: targetW, h: targetH, r: 24 };
  applyBox(fromBox);

  let stopAnim = null;
  let closing = false;
  let curBox = { ...fromBox };

  if (sourceCard) sourceCard.style.visibility = "hidden";
  if (stage) stage.classList.add("is-receded");
  requestAnimationFrame(() => backdrop.classList.add("is-open"));

  stopAnim = animateSpringGroup({
    from: fromBox,
    to: toBox,
    stiffness: 240,
    damping: 26,
    precision: 0.4,
    onUpdate: (b) => {
      curBox = { ...b };
      applyBox(b);
      if (b.w > targetW * 0.74) bodyEl.classList.remove("is-morphing");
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
    if (stage) stage.classList.remove("is-receded");
    bodyEl.classList.add("is-morphing");

    const backRect = sourceCard && document.body.contains(sourceCard)
      ? sourceCard.getBoundingClientRect()
      : srcRect;
    stopAnim = animateSpringGroup({
      from: curBox,
      to: { x: backRect.left, y: backRect.top, w: backRect.width, h: backRect.height, r: 18 },
      stiffness: 290,
      damping: 30,
      precision: 0.6,
      onUpdate: applyBox,
      onComplete: () => {
        if (sourceCard) sourceCard.style.visibility = "";
        clear(root);
        root.hidden = true;
        activeTeardown = null;
      },
    });
  };

  const onKey = (ev) => {
    if (ev.key === "Escape") close();
  };
  window.addEventListener("keydown", onKey);
  backdrop.addEventListener("click", close);
  closeBtn.addEventListener("click", close);

  if (typeof renderDetail === "function") {
    renderDetail(bodyEl, { close });
  }

  activeTeardown = () => {
    if (stopAnim) stopAnim();
    window.removeEventListener("keydown", onKey);
    if (stage) stage.classList.remove("is-receded");
    if (sourceCard) sourceCard.style.visibility = "";
    clear(root);
    root.hidden = true;
    activeTeardown = null;
  };

  return { close, panel, bodyEl };
}
