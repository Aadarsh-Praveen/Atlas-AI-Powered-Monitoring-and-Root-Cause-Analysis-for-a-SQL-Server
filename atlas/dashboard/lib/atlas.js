// lib/atlas.js: the dashboard's ONLY way to atlas-api, and SERVER-SIDE ONLY (Phase 8, A1).
//
// It holds both tokens (ATLAS_READ_TOKEN, ATLAS_WRITE_TOKEN), so it must never be bundled for
// the browser: it refuses to load where `window` exists, and only server components, server
// actions (app/actions.js) and route handlers (app/api/chat) import it. Nothing here has the
// NEXT_PUBLIC_ prefix, so Next.js never copies these values into browser code either.
//
// Reads use the read token; decisions, "Investigate now" and chat use the write token plus
// X-Atlas-User, the signed-in person's account name, which atlas-api records as "who".
// Every failure becomes an AtlasError with a status and a sentence a person can act on.

if (typeof window !== "undefined") {
  throw new Error("lib/atlas.js is server-only: it holds atlas-api's tokens.");
}

export const TIMEOUT_MS = { read: 15_000, write: 15_000, chat: 110_000 }; // chat: atlas-api's 90 s + margin

export class AtlasError extends Error {
  constructor(status, detail) {
    super(detail);
    this.name = "AtlasError";
    this.status = status;
  }
}

function detailOf(body, status) {
  if (body && typeof body.detail === "string") return body.detail;
  if (body && Array.isArray(body.detail)) {
    // FastAPI's 422: [{loc, msg}, ...]
    return body.detail.map((d) => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`).join("; ");
  }
  return `atlas-api answered ${status}`;
}

export function createClient({ fetchImpl = globalThis.fetch, env = process.env } = {}) {
  async function call(method, path, { query, body, user, kind = "read" } = {}) {
    const base = (env.ATLAS_API_URL || "").replace(/\/+$/, "");
    if (!base) throw new AtlasError(500, "ATLAS_API_URL is not set (the dashboard's settings).");
    const token = kind === "read" ? env.ATLAS_READ_TOKEN : env.ATLAS_WRITE_TOKEN;
    if (!token) {
      throw new AtlasError(500, `${kind === "read" ? "ATLAS_READ_TOKEN" : "ATLAS_WRITE_TOKEN"} is not set (the dashboard's settings).`);
    }
    const url = new URL(base + path);
    for (const [key, value] of Object.entries(query || {})) {
      if (value !== undefined && value !== null && value !== "") url.searchParams.set(key, String(value));
    }
    const headers = { Authorization: `Bearer ${token}`, Accept: "application/json" };
    if (kind !== "read") {
      if (!user) throw new AtlasError(401, "Sign in again: no signed-in person to record.");
      headers["X-Atlas-User"] = user;
    }
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const timeoutMs = TIMEOUT_MS[kind];

    let response;
    try {
      response = await fetchImpl(url, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        cache: "no-store", // always the store's current state
        signal: AbortSignal.timeout(timeoutMs),
      });
    } catch (error) {
      if (error?.name === "TimeoutError" || error?.name === "AbortError") {
        throw new AtlasError(504, `atlas-api didn't answer within ${timeoutMs / 1000} s.`);
      }
      throw new AtlasError(502, "atlas-api is unreachable. Is it running (locally: port 8001)?");
    }
    let payload = null;
    const text = await response.text();
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch {
        payload = text;
      }
    }
    if (!response.ok) throw new AtlasError(response.status, detailOf(payload, response.status));
    return payload;
  }

  return {
    listIncidents: ({ status, since, limit = 50 } = {}) => call("GET", "/incidents", { query: { status, since, limit } }),
    incident: (id) => call("GET", `/incidents/${encodeURIComponent(id)}`),
    overview: (days = 30) => call("GET", "/overview", { query: { days } }),
    investigation: (id) => call("GET", `/investigations/${encodeURIComponent(id)}`),
    conversation: (id) => call("GET", `/chat/${encodeURIComponent(id)}`),
    decide: (incidentId, { decision, note, investigationId }, user) =>
      call("POST", `/incidents/${encodeURIComponent(incidentId)}/decisions`, {
        kind: "write",
        user,
        body: { decision, note: note || null, investigation_id: investigationId ?? null },
      }),
    investigateNow: ({ symptom, minutes }, user) =>
      call("POST", "/investigate", { kind: "write", user, body: { symptom, minutes } }),
    chat: ({ message, conversationId, incidentId }, user) =>
      call("POST", "/chat", {
        kind: "chat",
        user,
        body: { message, conversation_id: conversationId ?? null, incident_id: incidentId ?? null },
      }),
  };
}

export const atlas = createClient();

// A message for the person, from any error (never a stack trace).
export function messageOf(error) {
  return error instanceof AtlasError ? error.message : "Something went wrong in the dashboard. Try again.";
}
