// @vitest-environment node
// The pure helpers: who may sign in, the development bypass, formatting, and reading a stored
// investigation (evidence next to its step, steps by agent, chat citation targets).

import { describe, expect, it } from "vitest";
import { allowedObjectIds, devBypassOn, identityOf, isAllowed, tenantOf } from "../lib/config";
import { citationTarget, evidenceWithSteps, isDataCall, stepsByAgent } from "../lib/diagnosis";
import { formatDuration, formatPercent, formatUsd, formatUtc, shorten, statusOf } from "../lib/format";

const ME = "11111111-2222-3333-4444-555555555555";
const TENANT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
const ENV = { ATLAS_ALLOWED_OBJECT_IDS: ` ${ME.toUpperCase()} , not-a-guid, me@example.com,`,
              AUTH_MICROSOFT_ENTRA_ID_ISSUER: `https://login.microsoftonline.com/${TENANT}/v2.0` };

describe("the allow-list (object IDs in our tenant, never emails)", () => {
  it("keeps only GUIDs, without case; empty or junk means nobody", () => {
    expect(allowedObjectIds(ENV)).toEqual([ME]);
    expect(allowedObjectIds({})).toEqual([]);
    expect(allowedObjectIds({ ATLAS_ALLOWED_OBJECT_IDS: "me@example.com" })).toEqual([]);
  });

  it("reads the tenant from the single-tenant issuer only", () => {
    expect(tenantOf(ENV)).toBe(TENANT);
    expect(tenantOf({ AUTH_MICROSOFT_ENTRA_ID_ISSUER: "https://login.microsoftonline.com/common/v2.0" })).toBeNull();
    expect(tenantOf({})).toBeNull();
  });

  it("allows the listed object ID from our tenant, and nothing else", () => {
    const allowed = allowedObjectIds(ENV);
    const tenant = tenantOf(ENV);
    const me = identityOf({ oid: ME, tid: TENANT, email: "me@example.com" });
    expect(me.label).toBe("me@example.com");
    expect(isAllowed(me, allowed, tenant)).toBe(true);
    expect(isAllowed({ ...me, tid: "ffffffff-bbbb-cccc-dddd-eeeeeeeeeeee" }, allowed, tenant)).toBe(false); // another tenant
    expect(isAllowed({ ...me, oid: "99999999-2222-3333-4444-555555555555" }, allowed, tenant)).toBe(false);
    expect(isAllowed(identityOf({ email: "me@example.com", tid: TENANT }), allowed, tenant)).toBe(false); // email alone
    expect(isAllowed(me, allowed, null)).toBe(false); // no single-tenant issuer configured
    expect(isAllowed(me, [], tenant)).toBe(false);
  });

  it("labels with email, else sign-in name, else name", () => {
    expect(identityOf({ preferred_username: "u@x.org" }).label).toBe("u@x.org");
    expect(identityOf({ name: "Me" }).label).toBe("Me");
    expect(identityOf(undefined)).toEqual({ oid: "", tid: "", label: "" });
  });
});

describe("the development bypass", () => {
  it("works only under npm run dev, and refuses to run anywhere else", () => {
    expect(devBypassOn({ ATLAS_DEV_AUTH_BYPASS: "true", NODE_ENV: "development" })).toBe(true);
    expect(devBypassOn({ ATLAS_DEV_AUTH_BYPASS: "false", NODE_ENV: "production" })).toBe(false);
    expect(devBypassOn({ NODE_ENV: "production" })).toBe(false);
    expect(() => devBypassOn({ ATLAS_DEV_AUTH_BYPASS: "true", NODE_ENV: "production" })).toThrow(/npm run dev/);
    expect(() => devBypassOn({ ATLAS_DEV_AUTH_BYPASS: "true", NODE_ENV: "test" })).toThrow();
  });
});

describe("formatting", () => {
  it("shows UTC, dollars, durations, percentages, statuses", () => {
    expect(formatUtc("2026-12-10T14:25:31+00:00")).toBe("2026-12-10 14:25 UTC");
    expect(formatUtc(null)).toBe("–");
    expect(formatUsd(0.19)).toBe("$0.19");
    expect(formatUsd("0.0123", 3)).toBe("$0.012");
    expect(formatUsd(null)).toBe("–");
    expect(formatDuration(42)).toBe("42 s");
    expect(formatDuration(125)).toBe("2 min 05 s");
    expect(formatPercent(0.666)).toBe("67%");
    expect(statusOf("unreviewed")).toEqual({ label: "Unreviewed", tone: "warn" });
    expect(statusOf("weird").tone).toBe("neutral");
    expect(shorten("abcdef", 4)).toBe("abc…");
  });
});

const STEPS = [
  { seq: 1, agent: "commander", kind: "model_turn", input_tokens: 1000, output_tokens: 100, cost_usd: "0.003" },
  { seq: 2, agent: "commander", kind: "tool_call", tool_name: "ask_database_specialist", tool_use_id: "a1" },
  { seq: 3, agent: "database_specialist", kind: "tool_call", tool_name: "blocking_chains", tool_use_id: "t1",
    input: { minutes: 30 }, output_text: "x".repeat(2000), started_at: "2026-12-10T14:00:00Z" },
  { seq: 4, agent: "database_specialist", kind: "tool_call", tool_name: "submit_findings", tool_use_id: "s1" },
  { seq: 5, agent: "auditor", kind: "tool_call", tool_name: "submit_review", tool_use_id: "r1" },
];

describe("reading a stored investigation", () => {
  it("puts each finding next to the step it cites", () => {
    const diagnosis = { evidence: [
      { finding: "Session 67 blocks 4", tool_use_id: "t1", supports: "root_cause", cited_as: "#1" },
      { finding: "cites nothing real", tool_use_id: "zz" },
    ] };
    const [first, second] = evidenceWithSteps(diagnosis, STEPS);
    expect(first.step).toMatchObject({ seq: 3, tool: "blocking_chains", agent: "database_specialist", cut: true });
    expect(first.step.excerpt).toHaveLength(1500);
    expect([first.supports, first.citedAs]).toEqual(["root cause", "#1"]);
    expect(second.step).toBeNull();
  });

  it("groups steps by agent, counting only data tool calls", () => {
    const groups = stepsByAgent(STEPS);
    expect(groups.map((g) => [g.agent, g.steps.length, g.toolCalls])).toEqual([
      ["commander", 2, 0],
      ["database_specialist", 2, 1],
      ["auditor", 1, 0],
    ]);
    expect(groups[0].tokens).toBe(1100);
    expect(isDataCall({ kind: "tool_call", tool_name: "submit_report_prose" })).toBe(false);
  });

  it("links a chat citation to a step on this page, and only describes everything else", () => {
    expect(citationTarget({ kind: "step", ref: "3/7" }, 3)).toEqual({ text: "step 7", href: "?tab=steps#step-7" });
    expect(citationTarget({ kind: "step", ref: "4/1" }, 3)).toEqual({ text: "investigation 4, step 1" });
    expect(citationTarget({ kind: "knowledge", ref: "runbooks/x.md" }, 3)).toEqual({ text: "knowledge: runbooks/x.md" });
    expect(citationTarget({ kind: "memory", ref: "2" }, 3)).toEqual({ text: "past investigation 2" });
    expect(citationTarget({ kind: "step", ref: "javascript:alert(1)" }, 3).href).toBeUndefined();
  });
});
