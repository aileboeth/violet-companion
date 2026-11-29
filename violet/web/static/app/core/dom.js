/**
 * Strictly safe DOM builder (createElement and textContent only).
 */

const SAFE_URL_RE = /^(?:https?:\/\/|\/(?!\/)|#|data:image\/[a-z0-9.+-]+;base64,|blob:)/i;

export function el(tag, attrs = null, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [key, val] of Object.entries(attrs)) {
      if (val == null || val === false) continue;
      if ((key === "href" || key === "src") && !SAFE_URL_RE.test(String(val).trim())) {
        continue;
      }
      if (key === "className" || key === "class") {
        node.className = String(val);
      } else if (key === "style" && typeof val === "object") {
        Object.assign(node.style, val);
      } else if (key === "dataset" && typeof val === "object") {
        for (const [dk, dv] of Object.entries(val)) {
          if (dv != null) node.dataset[dk] = String(dv);
        }
      } else if (key.startsWith("on") && typeof val === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), val);
      } else if (key === "checked" || key === "disabled" || key === "selected" || key === "value" || key === "multiple") {
        node[key] = val;
      } else if (val === true) {
        node.setAttribute(key, "");
      } else {
        node.setAttribute(key, String(val));
      }
    }
  }
  appendChildren(node, children);
  return node;
}

export function appendChildren(parent, children) {
  for (const child of children) {
    if (child == null || child === false || child === true) continue;
    if (Array.isArray(child)) {
      appendChildren(parent, child);
    } else if (child instanceof Node) {
      parent.appendChild(child);
    } else {
      parent.appendChild(document.createTextNode(String(child)));
    }
  }
  return parent;
}

export function clear(node) {
  while (node && node.firstChild) {
    node.removeChild(node.firstChild);
  }
  return node;
}

export function badge(text, tone = "") {
  const cls = tone ? `v-badge v-badge-${tone}` : "v-badge";
  return el("span", { className: cls }, el("span", { className: "v-dot" }), text);
}

export function emptyState(text) {
  return el("div", { className: "v-empty" }, text);
}
