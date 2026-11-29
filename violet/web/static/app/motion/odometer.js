/**
 * Interaction #4a: Odometer / Rolling Digit-Drum Ticker Counter.
 * Renders real sliding 0-9 vertical reels per digit slot so scrubbing a chart
 * smoothly rolls every digit in real time.
 */

import { clear, el } from "../core/dom.js";

function formatNumber(n, suffix = "") {
  const num = Number.isFinite(Number(n)) ? Math.round(Number(n)) : 0;
  return num.toLocaleString("en-US") + suffix;
}

export function createOdometer(initialValue = 0, { suffix = "" } = {}) {
  const root = el("div", { className: "v-odometer", "aria-live": "polite" });
  let slots = [];

  const buildReel = (digitChar) => {
    const reel = el("div", { className: "v-odo-reel" });
    for (let d = 0; d <= 9; d++) {
      reel.appendChild(el("div", { className: "v-odo-digit" }, String(d)));
    }
    const idx = Number(digitChar) || 0;
    reel.style.transform = `translate3d(0, -${idx * 10}%, 0)`;
    const slot = el("span", { className: "v-odo-slot" }, reel);
    return { kind: "digit", slot, reel, digit: idx };
  };

  const setValue = (val, nextSuffix = suffix) => {
    suffix = nextSuffix;
    const formatted = formatNumber(val, suffix);
    const chars = Array.from(formatted);
    root.dataset.value = String(Math.round(Number(val) || 0));

    // Reuse reels when shape matches for smooth rolling transitions
    const sameShape =
      slots.length === chars.length &&
      slots.every((s, i) => (s.kind === "digit") === /\d/.test(chars[i]) && (s.kind === "digit" || s.char === chars[i]));

    if (sameShape) {
      chars.forEach((ch, i) => {
        if (slots[i].kind === "digit") {
          const idx = Number(ch) || 0;
          slots[i].digit = idx;
          slots[i].reel.style.transform = `translate3d(0, -${idx * 10}%, 0)`;
        }
      });
      return;
    }

    clear(root);
    slots = chars.map((ch) => {
      if (/\d/.test(ch)) {
        const item = buildReel(ch);
        root.appendChild(item.slot);
        return item;
      }
      const sep = el("span", { className: "v-odo-sep" }, ch);
      root.appendChild(sep);
      return { kind: "sep", char: ch, slot: sep };
    });
  };

  setValue(initialValue, suffix);
  return { el: root, setValue };
}
