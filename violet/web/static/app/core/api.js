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
