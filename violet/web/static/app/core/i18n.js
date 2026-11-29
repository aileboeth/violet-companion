/**
 * Bilingual i18n runtime (zh-CN source + en dictionary from /control/i18n.js).
 * Preserves cookie `violet_lang` and exposes `window.violetI18nMisses()` for automated QA.
 */

const HAN_RE = /[\u3400-\u9fff]/;
const misses = new Set();

function dict() {
  return (window.VIOLET_I18N && window.VIOLET_I18N.dict) || {};
}

export function currentLang() {
  const raw = (window.VIOLET_I18N && window.VIOLET_I18N.lang) || document.body.dataset.lang || "zh-CN";
  return raw.toLowerCase().startsWith("en") ? "en" : "zh-CN";
}

function compilePatterns() {
  const d = dict();
  const list = [];
  for (const [k, v] of Object.entries(d)) {
    if (!k.includes("{")) continue;
    const parts = k.split(/(\{\d+\})/);
    let rx = "^";
    const order = [];
    for (let i = 0; i < parts.length; i++) {
      if (i % 2 === 1) {
        order.push(Number(parts[i].slice(1, -1)));
        rx += "(.*?)";
      } else {
        rx += parts[i].replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      }
    }
    rx += "$";
    try {
      list.push({ re: new RegExp(rx), order, tpl: v });
    } catch {
      // ignore invalid pattern
    }
  }
  return list;
}

let cachedDictRef = null;
let cachedPatterns = [];

function patterns() {
  const d = dict();
  if (d !== cachedDictRef) {
    cachedDictRef = d;
    cachedPatterns = compilePatterns();
  }
  return cachedPatterns;
}

export function tr(text, ...args) {
  if (text == null) return "";
  let raw = String(text);
  if (args.length > 0) {
    raw = raw.replace(/\{(\d+)\}/g, (_, idx) => (args[Number(idx)] ?? ""));
  }
  if (currentLang() === "zh-CN") return raw;

  const d = dict();
  if (args.length > 0 && d[text]) {
    return d[text].replace(/\{(\d+)\}/g, (_, idx) => (args[Number(idx)] ?? ""));
  }
  const trimmed = raw.trim();
  if (d[trimmed]) {
    return raw.replace(trimmed, d[trimmed]);
  }
  for (const p of patterns()) {
    const m = trimmed.match(p.re);
    if (m) {
      const vals = {};
      p.order.forEach((slot, i) => {
        vals[slot] = m[i + 1];
      });
      const out = p.tpl.replace(/\{(\d+)\}/g, (_, idx) => vals[Number(idx)] ?? "");
      return raw.replace(trimmed, out);
    }
  }
  if (HAN_RE.test(trimmed)) {
    misses.add(trimmed);
  }
  return raw;
}

export function translateTree(root = document.body) {
  if (currentLang() === "zh-CN" || !root) return;
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let node = walk.nextNode();
  while (node) {
    const parent = node.parentElement;
    if (parent && parent.tagName !== "SCRIPT" && parent.tagName !== "STYLE" && !parent.closest("[data-no-i18n]")) {
      const val = node.nodeValue;
      if (val && HAN_RE.test(val)) {
        const next = tr(val);
        if (next !== val) node.nodeValue = next;
      }
    }
    node = walk.nextNode();
  }
  if (root.querySelectorAll) {
    for (const el of root.querySelectorAll("[placeholder],[title],[aria-label]")) {
      if (el.closest("[data-no-i18n]")) continue;
      for (const attr of ["placeholder", "title", "aria-label"]) {
        const v = el.getAttribute(attr);
        if (v && HAN_RE.test(v)) {
          const next = tr(v);
          if (next !== v) el.setAttribute(attr, next);
        }
      }
    }
  }
}

export function installObserver() {
  window.violetI18nMisses = () => Array.from(misses);
  if (currentLang() === "zh-CN") return;
  translateTree(document.body);
  const obs = new MutationObserver((records) => {
    for (const rec of records) {
      for (const node of rec.addedNodes) {
        if (node.nodeType === Node.ELEMENT_NODE) {
          translateTree(node);
        } else if (node.nodeType === Node.TEXT_NODE && node.nodeValue && HAN_RE.test(node.nodeValue)) {
          const p = node.parentElement;
          if (p && !p.closest("[data-no-i18n]")) {
            const next = tr(node.nodeValue);
            if (next !== node.nodeValue) node.nodeValue = next;
          }
        }
      }
    }
  });
  obs.observe(document.body, { childList: true, subtree: true });
}

export function setLanguage(lang) {
  const next = lang === "en" ? "en" : "zh-CN";
  document.cookie = `violet_lang=${next}; Path=/; Max-Age=31536000; SameSite=Lax`;
  window.location.reload();
}
