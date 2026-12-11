// @vitest-environment node
// The incidents page's arithmetic: the summary strip, search and status, titles, confidence bars, periods.

import { describe, expect, it } from "vitest";
import { confidenceLevel, filterIncidents, sinceFor, summarize, titleOf } from "../lib/incidents";

const ROWS = [
  { incident_id: 3, symptom: "checkout is slow", status: "completed", cost_usd: 0.19,
    root_cause: "SSMS session 67 ran UPDATE dbo.inventory" },
  { incident_id: 2, symptom: "checkout is slow", status: "incomplete", cost_usd: "0.20", root_cause: null },
  { incident_id: 7, symptom: "x", alert_rule: "shoplite-sql-blocking", status: "queued", cost_usd: null },
];

describe("the incidents page", () => {
  it("summarizes the period: total, completed, incomplete, cost", () => {
    const s = summarize(ROWS);
    expect([s.total, s.completed, s.incomplete]).toEqual([3, 1, 1]);
    expect(s.cost).toBeCloseTo(0.39);
    expect(summarize(undefined)).toEqual({ total: 0, completed: 0, incomplete: 0, cost: 0 });
  });

  it("searches symptom, alert rule, root cause and #id, every word, without case", () => {
    expect(filterIncidents(ROWS, { q: "INVENTORY" }).map((r) => r.incident_id)).toEqual([3]);
    expect(filterIncidents(ROWS, { q: "checkout slow" }).map((r) => r.incident_id)).toEqual([3, 2]);
    expect(filterIncidents(ROWS, { q: "#7" }).map((r) => r.incident_id)).toEqual([7]);
    expect(filterIncidents(ROWS, { q: "blocking" }).map((r) => r.incident_id)).toEqual([7]);
    expect(filterIncidents(ROWS, { q: "checkout", status: "incomplete" }).map((r) => r.incident_id)).toEqual([2]);
    expect(filterIncidents(ROWS, {})).toHaveLength(3);
  });

  it("titles an alert by its rule, anything else by its symptom", () => {
    expect(titleOf(ROWS[0])).toBe("Checkout is slow");
    expect(titleOf(ROWS[2])).toBe("Shoplite-sql-blocking");
    expect(titleOf({ incident_id: 9, symptom: "" })).toBe("Incident 9");
  });

  it("shows confidence as bars", () => {
    expect(confidenceLevel("high")).toEqual({ bars: 3, tone: "ok" });
    expect(confidenceLevel("low")).toEqual({ bars: 1, tone: "bad" });
    expect(confidenceLevel(null).bars).toBe(0);
  });

  it("turns a period into a lower bound", () => {
    const now = Date.UTC(2026, 11, 10, 12);
    expect(sinceFor("7", now)).toBe("2026-12-03T12:00:00.000Z");
    expect(sinceFor("all", now)).toBeUndefined();
  });
});
