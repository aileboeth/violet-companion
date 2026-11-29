/**
 * Interaction #8: Physical Button Press scale(0.96) + Deep Inner Shadow,
 * releasing with real Spring Overshoot Rebound (0.96 -> ~1.032 -> 1.0).
 */

import { animateSpring, prefersReducedMotion } from "./spring.js";

const BTN_SELECTOR = ".v-btn, .v-pill, .v-nav-item, .v-tab";
const activeSprings = new WeakMap();

export function installPressPhysics() {
  let pressed = null;

  const stopPrev = (btn) => {
    const cancel = activeSprings.get(btn);
    if (cancel) {
      cancel();
      activeSprings.delete(btn);
    }
  };

  document.addEventListener("pointerdown", (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest(BTN_SELECTOR) : null;
    if (!btn || btn.disabled) return;
    pressed = btn;
    stopPrev(btn);
    btn.classList.add("is-pressing");
    if (prefersReducedMotion()) return;
    btn.style.transform = "scale(0.96)";
  });

  const release = () => {
    if (!pressed) return;
    const btn = pressed;
    pressed = null;
    btn.classList.remove("is-pressing");
    if (prefersReducedMotion()) {
      btn.style.transform = "";
      return;
    }
    stopPrev(btn);
    // Low damping -> crisp tactile spring overshoot past 1.0 (~1.032) before settling cleanly at 1.0
    const cancel = animateSpring({
      from: 0.96,
      to: 1.0,
      velocity: 0.42,
      stiffness: 420,
      damping: 16,
      precision: 0.001,
      onUpdate: (s) => {
        btn.style.transform = `scale(${s.toFixed(4)})`;
      },
      onComplete: () => {
        btn.style.transform = "";
        activeSprings.delete(btn);
      },
    });
    activeSprings.set(btn, cancel);
  };

  window.addEventListener("pointerup", release);
  window.addEventListener("pointercancel", release);
}
