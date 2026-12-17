// HTTP and WebSocket helpers. All backend paths are relative to API_BASE (empty = same origin).

const BASE = ((window.APP_CONFIG && window.APP_CONFIG.API_BASE) || "").replace(/\/$/, "");

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

function describeDetail(body, fallback) {
  const detail = body && body.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((d) => (d && d.msg ? String(d.msg).replace(/^Value error, /, "") : JSON.stringify(d))).join("; ");
  }
  return fallback;
}

export async function api(path, opts = {}) {
  let res;
  try {
    res = await fetch(BASE + path, opts);
  } catch (_) {
    throw new ApiError("Cannot reach the server. Check that the backend is running.", 0);
  }
  if (!res.ok) {
    let body = null;
    try {
      body = await res.json();
    } catch (_) {
      /* the response has no JSON body */
    }
    throw new ApiError(describeDetail(body, res.statusText || `Request failed (${res.status})`), res.status);
  }
  return res.status === 204 ? null : res.json();
}

export const sendJson = (path, body, method = "POST") =>
  api(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export function wsUrl(path) {
  if (BASE) {
    const u = new URL(BASE, location.href);
    return `${u.protocol === "https:" ? "wss" : "ws"}://${u.host}${path}`;
  }
  return `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${path}`;
}
