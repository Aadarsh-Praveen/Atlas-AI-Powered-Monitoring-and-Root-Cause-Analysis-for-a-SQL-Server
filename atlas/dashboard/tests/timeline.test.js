// @vitest-environment node
// The incident page's timeline (recorded times only, in order) and its tabs.

import { describe, expect, it } from "vitest";
import { buildTimeline, tabOf } from "../lib/timeline";

describe("the timeline", () => {
  it("lists only recorded events, oldest first", () => {
    const incident = {
      source: "alert", alert_rule: "shoplite-sql-blocking", alert_count: 2,
      alert_payload: { data: { essentials: { firedDateTime: "2026-12-10T00:55:00Z" } } },
      window_start: "2026-12-09T23:55:00Z", window_end: "2026-12-10T01:10:00Z",
      created_at: "2026-12-10T00:55:20Z", resolved_at: "2026-12-10T01:20:00Z",
      investigations: [{ investigation_id: 3, mode: "team", status: "completed", root_cause: "an open transaction",
                         started_at: "2026-12-10T01:00:00Z", finished_at: "2026-12-10T01:02:00Z" }],
      decisions: [{ decision: "approve_fix", decided_by: "me@x", decided_at: "2026-12-10T01:05:00Z" }],
    };
    const titles = buildTimeline(incident).map((e) => e.title);
    expect(titles).toEqual(["Window starts", "Alert fired", "Alert received", "Investigation 3 started",
      "Investigation 3 completed", "Approve fix", "Window ends", "Alert resolved"]);
    expect(buildTimeline(incident)[2].detail).toBe("Queued for Atlas · 2 firings");
  });

  it("names who asked for a manual investigation, and skips missing times", () => {
    const events = buildTimeline({ source: "manual", requested_by: "me@x", created_at: "2026-12-10T10:00:00Z",
                                   window_start: null, investigations: [{ investigation_id: 9, started_at: null }] });
    expect(events).toEqual([{ time: "2026-12-10T10:00:00Z", title: "Investigation requested", detail: "By me@x" }]);
  });
});

describe("the tabs", () => {
  it("accepts the five tabs, anything else is the diagnosis", () => {
    expect(["diagnosis", "evidence", "steps", "decisions", "ask"].map(tabOf)).toEqual(
      ["diagnosis", "evidence", "steps", "decisions", "ask"]);
    expect(tabOf("<script>")).toBe("diagnosis");
    expect(tabOf(undefined)).toBe("diagnosis");
  });
});
