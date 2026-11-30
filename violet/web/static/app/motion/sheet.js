/**
 * Interaction #5: Elastic Rubber-Band Velocity-Aware Bottom Sheet.
 * Supports non-linear rubber-band overscroll past top/bottom bounds and calculates
 * automatic snap anchors (expanded / half / dismissed) from gesture release velocity.
 */

import { clear, el } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { animateSpring } from "./spring.js";

let activeSheetCleanup = null;

function rubberBand(overshoot, dimension = 180) {
  return (overshoot * dimension) / (dimension + Math.abs(overshoot));
}

export function openBottomSheet({ title, subtitle = "", initialSnap = "expanded", renderBody }) {
  if (activeSheetCleanup) activeSheetCleanup();

  const root = document.getElementById("v-sheet-root");
  if (!root) return { close: () => {} };
  clear(root);
  root.hidden = false;

  const backdrop = el("div", { className: "v-backdrop" });
  const handleBar = el(
    "div",
    { className: "v-sheet-handle-bar", title: tr("上下拖动调整高度或关闭") },
    el("div", { className: "v-sheet-handle" }),
  );
  const closeBtn = el("button", { type: "button", className: "v-btn v-btn-ghost v-btn-sm", "aria-label": tr("关闭") }, "✕");
  const head = el(
    "div",
    { className: "v-sheet-head" },
    el(
      "div",
      null,
      el("h2", { className: "v-panel-title" }, tr(title)),
      subtitle ? el("div", { className: "v-card-sub" }, tr(subtitle)) : null,
    ),
    closeBtn,
  );
  const bodyEl = el("div", { className: "v-sheet-body" });
  const sheet = el("div", { className: "v-sheet", role: "dialog", "aria-modal": "true" }, handleBar, head, bodyEl);
  root.append(backdrop, sheet);

  if (typeof renderBody === "function") {
    renderBody(bodyEl, { close: () => close() });
  }

  const measureHeight = () => {
    const prevH = sheet.style.height;
    sheet.style.height = "auto";
    const natural = sheet.scrollHeight || 480;
    const h = Math.min(window.innerHeight * 0.88, Math.max(320, natural + 6));
    sheet.style.height = prevH;
    return Math.round(h);
  };

  let sheetHeight = measureHeight();
  sheet.style.height = `${sheetHeight}px`;

  // Anchor offsets (translateY from fully expanded 0px)
  const anchors = {
    expanded: 0,
    half: Math.round(sheetHeight * 0.34),
    dismissed: Math.round(sheetHeight + 48),
  };

  let curY = anchors.dismissed;
  let stopAnim = null;
  let closing = false;

  const setY = (y) => {
    curY = y;
    sheet.style.transform = `translate3d(0, ${y.toFixed(1)}px, 0)`;
    // Keep the bottom of scrollable body reachable even when resting at half snap
    bodyEl.style.paddingBottom = `${28 + Math.max(0, Math.round(y))}px`;
  };

  const snapTo = (anchorName, velocityPxPerSec = 0) => {
    const targetY = anchors[anchorName] ?? anchors.expanded;
    sheet.dataset.snap = anchorName;
    if (stopAnim) stopAnim();
    stopAnim = animateSpring({
      from: curY,
      to: targetY,
      velocity: velocityPxPerSec,
      stiffness: 290,
      damping: 27,
      precision: 0.5,
      onUpdate: setY,
      onComplete: () => {
        if (anchorName === "dismissed") {
          cleanup();
        }
      },
    });
  };

  const cleanup = () => {
    if (stopAnim) stopAnim();
    window.removeEventListener("keydown", onKey);
    clear(root);
    root.hidden = true;
    activeSheetCleanup = null;
  };

  const close = () => {
    if (closing) return;
    closing = true;
    backdrop.classList.remove("is-open");
    snapTo("dismissed", 400);
  };

  // Drag physics with rubber-band resistance and exponential velocity estimation
  let dragging = false;
  let startPointerY = 0;
  let startSheetY = 0;
  let lastPointerY = 0;
  let lastTs = 0;
  let velocity = 0; // px / ms

  const onDragStart = (ev) => {
    if (ev.target.closest("button,input,select,textarea,a")) return;
    dragging = true;
    if (stopAnim) stopAnim();
    startPointerY = ev.clientY;
    lastPointerY = ev.clientY;
    startSheetY = curY;
    lastTs = performance.now();
    velocity = 0;
    if (handleBar.setPointerCapture) {
      try {
        handleBar.setPointerCapture(ev.pointerId);
      } catch {
        // ignore synthetic events
      }
    }
  };

  const onDragMove = (ev) => {
    if (!dragging) return;
    const now = performance.now();
    const dt = Math.max(4, now - lastTs);
    const dyInst = ev.clientY - lastPointerY;
    velocity = velocity * 0.65 + (dyInst / dt) * 0.35;
    lastPointerY = ev.clientY;
    lastTs = now;

    const rawY = startSheetY + (ev.clientY - startPointerY);
    let nextY = rawY;
    if (rawY < 0) {
      // Elastic rubber-band resistance past top ceiling
      nextY = rubberBand(rawY, 120);
    } else if (rawY > anchors.dismissed) {
      nextY = anchors.dismissed + rubberBand(rawY - anchors.dismissed, 120);
    }
    setY(nextY);
  };

  const onDragEnd = () => {
    if (!dragging) return;
    dragging = false;
    // Project inertial landing point from release velocity
    const projectedY = curY + velocity * 190;
    const velPxSec = velocity * 1000;

    if (velocity > 0.72 || projectedY > anchors.half + (anchors.dismissed - anchors.half) * 0.45) {
      close();
    } else if (velocity < -0.55 || projectedY < anchors.half * 0.52) {
      snapTo("expanded", velPxSec);
    } else {
      snapTo("half", velPxSec);
    }
  };

  for (const grip of [handleBar, head]) {
    grip.addEventListener("pointerdown", onDragStart);
    grip.addEventListener("pointermove", onDragMove);
    grip.addEventListener("pointerup", onDragEnd);
    grip.addEventListener("pointercancel", onDragEnd);
  }

  const onKey = (ev) => {
    if (ev.key === "Escape") close();
  };
  window.addEventListener("keydown", onKey);
  backdrop.addEventListener("click", close);
  closeBtn.addEventListener("click", close);

  setY(anchors.dismissed);
  requestAnimationFrame(() => {
    backdrop.classList.add("is-open");
    snapTo(initialSnap === "half" ? "half" : "expanded", -220);
  });

  activeSheetCleanup = cleanup;
  return { close, snapTo, bodyEl, sheet };
}
