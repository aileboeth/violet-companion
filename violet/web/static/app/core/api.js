/**
 * Unified HTTP client for Violet Control Center APIs.
 * Automatically injects X-Violet-Persona scope header, handles 401 redirect,
 * and surfaces clean localized error messages.
 */

import { tr } from "./i18n.js";

let activeScope = "";

export function setApiScope(scope) {
  activeScope = scope || "";
}

export function getApiScope() {
  return activeScope;
}

export async function api(path, options = {}) {
  const { method = "GET", json = undefined, body = undefined, headers = {} } = options;
  const reqHeaders = { ...headers };
  if (activeScope) {
    reqHeaders["X-Violet-Persona"] = activeScope;
  }
  let payload = body;
  if (json !== undefined) {
    reqHeaders["Content-Type"] = "application/json";
    payload = JSON.stringify(json);
  }
  const resp = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: reqHeaders,
    body: payload,
  });
  if (resp.status === 401) {
    window.location.href = "/auth/login";
    throw new Error(tr("登录已失效，请重新登录"));
  }
  const ctype = resp.headers.get("content-type") || "";
  const parsed = ctype.includes("application/json") ? await resp.json() : await resp.text();
  if (!resp.ok) {
    const errText =
      (parsed && typeof parsed === "object" && (parsed.error || parsed.message)) ||
      (typeof parsed === "string" && parsed.slice(0, 160)) ||
      `HTTP ${resp.status}`;
    const err = new Error(errText);
    err.status = resp.status;
    err.payload = parsed;
    throw err;
  }
  if (parsed && typeof parsed === "object" && "ok" in parsed && "data" in parsed) {
    if (!parsed.ok) {
      const err = new Error(parsed.error || tr("操作失败"));
      err.payload = parsed;
      throw err;
    }
    return parsed.data;
  }
  return parsed;
}

export function get(path) {
  return api(path, { method: "GET" });
}

export function post(path, json = {}) {
  return api(path, { method: "POST", json });
}

export function put(path, json = {}) {
  return api(path, { method: "PUT", json });
}

export function del(path, json = undefined) {
  return api(path, { method: "DELETE", json });
}

/**
 * Reliable authenticated file download via fetch() + Blob URL.
 * Works cleanly across browsers even over self-signed HTTPS where direct <a download>
 * navigations are often blocked as insecure.
 */
export async function downloadFile(path, fallbackName = "download") {
  const reqHeaders = {};
  if (activeScope) {
    reqHeaders["X-Violet-Persona"] = activeScope;
  }
  const resp = await fetch(path, {
    method: "GET",
    credentials: "same-origin",
    headers: reqHeaders,
  });
  if (resp.status === 401) {
    window.location.href = "/auth/login";
    throw new Error(tr("登录已失效，请重新登录"));
  }
  if (!resp.ok) {
    const ctype = resp.headers.get("content-type") || "";
    let msg = `HTTP ${resp.status}`;
    try {
      if (ctype.includes("application/json")) {
        const j = await resp.json();
        msg = (j && (j.error || j.message)) || msg;
      } else {
        const txt = await resp.text();
        if (txt) msg = txt.slice(0, 160);
      }
    } catch {
      // keep status fallback
    }
    throw new Error(msg);
  }
  let filename = fallbackName;
  const cd = resp.headers.get("content-disposition") || "";
  const match = cd.match(/filename\*?=(?:UTF-8''|")?([^";\r\n]+)"?/i);
  if (match && match[1]) {
    try {
      filename = decodeURIComponent(match[1].trim().replace(/^["']|["']$/g, ""));
    } catch {
      filename = match[1].trim().replace(/^["']|["']$/g, "");
    }
  }
  const blob = await resp.blob();
  const blobUrl = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = blobUrl;
  link.download = filename;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  window.setTimeout(() => {
    link.remove();
    URL.revokeObjectURL(blobUrl);
  }, 1500);
}
