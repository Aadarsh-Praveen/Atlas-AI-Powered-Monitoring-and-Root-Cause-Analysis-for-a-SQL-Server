// @vitest-environment node
// The server-side API client: which token goes where, the signed-in person, query strings,
// errors and timeouts as sentences. A stand-in fetch; no atlas-api.

import { describe, expect, it, vi } from "vitest";
import { AtlasError, createClient, messageOf, TIMEOUT_MS } from "../lib/atlas";

const ENV = { ATLAS_API_URL: "http://localhost:8001/", ATLAS_READ_TOKEN: "read-t", ATLAS_WRITE_TOKEN: "write-t" };

function respond(status, body) {
  return vi.fn(async () => new Response(body === undefined ? "" : JSON.stringify(body), { status }));
}

describe("reads", () => {
  it("use the read token, never a user header, and drop empty filters", async () => {
    const fetchImpl = respond(200, []);
    await createClient({ fetchImpl, env: ENV }).listIncidents({ status: "unreviewed", since: "" });
    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe("http://localhost:8001/incidents?status=unreviewed&limit=50");
    expect(init.headers.Authorization).toBe("Bearer read-t");
    expect(init.headers["X-Atlas-User"]).toBeUndefined();
    expect(init.cache).toBe("no-store");
  });

  it("encode path parts", async () => {
    const fetchImpl = respond(200, {});
    await createClient({ fetchImpl, env: ENV }).incident("3/../x");
    expect(String(fetchImpl.mock.calls[0][0])).toBe("http://localhost:8001/incidents/3%2F..%2Fx");
  });
});

describe("writes", () => {
  it("use the write token and send who decided", async () => {
    const fetchImpl = respond(201, { decision_id: 1 });
    await createClient({ fetchImpl, env: ENV }).decide(4, { decision: "reject_fix", note: "wrong", investigationId: 3 }, "me@x");
    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe("http://localhost:8001/incidents/4/decisions");
    expect(init.method).toBe("POST");
    expect(init.headers.Authorization).toBe("Bearer write-t");
    expect(init.headers["X-Atlas-User"]).toBe("me@x");
    expect(JSON.parse(init.body)).toEqual({ decision: "reject_fix", note: "wrong", investigation_id: 3 });
  });

  it("refuse to write without a signed-in person", async () => {
    const fetchImpl = respond(201, {});
    await expect(createClient({ fetchImpl, env: ENV }).investigateNow({ symptom: "slow", minutes: 60 }, "")).rejects.toThrow(
      /Sign in again/,
    );
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("send a chat with the write token and the chat's long wait", async () => {
    const fetchImpl = respond(200, { conversation_id: 5 });
    await createClient({ fetchImpl, env: ENV }).chat({ message: "why?", incidentId: 1 }, "me@x");
    const [, init] = fetchImpl.mock.calls[0];
    expect(init.headers.Authorization).toBe("Bearer write-t");
    expect(JSON.parse(init.body)).toEqual({ message: "why?", conversation_id: null, incident_id: 1 });
    expect(TIMEOUT_MS.chat).toBe(110_000);
  });
});

describe("failures become sentences", () => {
  it("atlas-api's detail", async () => {
    const client = createClient({ fetchImpl: respond(429, { detail: "5 manual investigations already today" }), env: ENV });
    const error = await client.investigateNow({ symptom: "slow" }, "me").catch((e) => e);
    expect(error).toBeInstanceOf(AtlasError);
    expect([error.status, error.message]).toEqual([429, "5 manual investigations already today"]);
  });

  it("FastAPI's validation list", async () => {
    const body = { detail: [{ loc: ["body", "symptom"], msg: "String should have at least 3 characters" }] };
    const error = await createClient({ fetchImpl: respond(422, body), env: ENV })
      .investigateNow({ symptom: "x" }, "me")
      .catch((e) => e);
    expect(error.message).toBe("symptom: String should have at least 3 characters");
  });

  it("a timeout and an unreachable API", async () => {
    const timeout = vi.fn(async () => {
      throw Object.assign(new Error("t"), { name: "TimeoutError" });
    });
    const down = vi.fn(async () => {
      throw new TypeError("fetch failed");
    });
    const a = await createClient({ fetchImpl: timeout, env: ENV }).overview().catch((e) => e);
    const b = await createClient({ fetchImpl: down, env: ENV }).overview().catch((e) => e);
    expect([a.status, a.message]).toEqual([504, "atlas-api didn't answer within 15 s."]);
    expect(b.status).toBe(502);
    expect(b.message).toMatch(/unreachable/);
  });

  it("missing settings, named", async () => {
    const error = await createClient({ fetchImpl: respond(200, {}), env: { ATLAS_API_URL: "http://x" } })
      .overview()
      .catch((e) => e);
    expect(error.message).toMatch(/ATLAS_READ_TOKEN is not set/);
  });

  it("never shows a stack trace or a token", () => {
    expect(messageOf(new Error("Bearer write-t at line 4"))).toBe("Something went wrong in the dashboard. Try again.");
  });
});
