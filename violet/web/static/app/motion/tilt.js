/**
 * Interaction #1: 3D Perspective Tilt + Pointer/Touch Radial Reflection Sheen + Spring Damping Recenter.
 */

import { animateSpringGroup, prefersReducedMotion } from "./spring.js";

export function attachTiltCard(card, { maxTilt = 7.5, perspective = 920 } = {}) {
  if (!card || card.dataset.tiltBound === "1") return card;
  card.dataset.tiltBound = "1";
  card.classList.add("v-card-tilt");

  let cur = { rx: 0, ry: 0, sheen: 0 };
  let cancelSpring = null;

  const applyTransform = (rx, ry, sheen) => {
    cur = { rx, ry, sheen };
    if (Math.abs(rx) < 0.02 && Math.abs(ry) < 0.02 && sheen < 0.01) {
      card.style.transform = "";
      card.style.setProperty("--sheen-opacity", "0");
      return;
    }
    card.style.transform = `perspective(${perspective}px) rotateX(${rx.toFixed(2)}deg) rotateY(${ry.toFixed(2)}deg) translateZ(0)`;
    card.style.setProperty("--sheen-opacity", sheen.toFixed(3));
  };

  const updateFromClient = (clientX, clientY) => {
    if (prefersReducedMotion()) return;
    if (cancelSpring) {
      cancelSpring();
      cancelSpring = null;
    }
    const rect = card.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const px = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    const py = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height));
    const ry = (px - 0.5) * 2 * maxTilt;
    const rx = (0.5 - py) * 2 * maxTilt;

    card.style.setProperty("--sheen-x", `${(px * 100).toFixed(1)}%`);
    card.style.setProperty("--sheen-y", `${(py * 100).toFixed(1)}%`);
    applyTransform(rx, ry, 1);
  };

  const recenter = () => {
    if (cancelSpring) cancelSpring();
    cancelSpring = animateSpringGroup({
      from: { ...cur },
      to: { rx: 0, ry: 0, sheen: 0 },
      stiffness: 230,
      damping: 17,
      precision: 0.02,
      onUpdate: (s) => applyTransform(s.rx, s.ry, s.sheen),
      onComplete: () => {
        cancelSpring = null;
        applyTransform(0, 0, 0);
      },
    });
  };

  card.addEventListener("pointermove", (ev) => {
    if (ev.pointerType === "mouse" || ev.buttons > 0) {
      updateFromClient(ev.clientX, ev.clientY);
    }
  });
  card.addEventListener("pointerdown", (ev) => updateFromClient(ev.clientX, ev.clientY));
  card.addEventListener("pointerleave", recenter);
  card.addEventListener("pointerup", recenter);
  card.addEventListener("pointercancel", recenter);

  return card;
}

export function attachTiltCards(container) {
  if (!container) return;
  for (const card of container.querySelectorAll("[data-tilt]")) {
    attachTiltCard(card);
  }
}
