/**
 * Interaction #7: Staggered List Entrance with Elastic Upward Slide (Spring Cascade).
 */

export function applyCascade(container, { selector = ".v-item, .v-card, .v-media-card", stepMs = 36, maxDelayMs = 360 } = {}) {
  if (!container) return;
  const items = Array.from(container.querySelectorAll(selector));
  items.forEach((node, idx) => {
    node.classList.remove("v-cascade-item");
    node.style.setProperty("--v-stagger", `${Math.min(idx * stepMs, maxDelayMs)}ms`);
    node.classList.add("v-cascade-item");
  });
}
