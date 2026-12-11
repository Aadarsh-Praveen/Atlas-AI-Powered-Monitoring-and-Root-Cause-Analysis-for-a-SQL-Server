// lib/timeline.js: the incident page's timeline and tabs. The timeline is built ONLY from times
// the store recorded (the window, the alert, the incident, each investigation, each decision, the
// alert's resolution), never from what a diagnosis says happened: those claims are in the
// diagnosis and its evidence, with their citations.

import { decisionLabel } from "./format";

export const TABS = [
  { key: "diagnosis", label: "Diagnosis" },
  { key: "evidence", label: "Evidence" },
  { key: "steps", label: "Agent steps" },
  { key: "decisions", label: "Decisions" },
  { key: "ask", label: "Ask Atlas" },
];

export function tabOf(value) {
  return TABS.some((t) => t.key === value) ? value : "diagnosis";
}

const firedAt = (incident) => incident.alert_payload?.data?.essentials?.firedDateTime || null;

export function buildTimeline(incident) {
  const events = [];
  const add = (time, title, detail) => {
    if (time && !Number.isNaN(Date.parse(time))) events.push({ time, title, detail });
  };
  add(incident.window_start, "Window starts", "The period Atlas examined begins.");
  if (incident.source === "alert") {
    add(firedAt(incident), "Alert fired", incident.alert_rule || "Azure Monitor alert");
    add(incident.created_at, "Alert received", `Queued for Atlas${incident.alert_count > 1 ? ` · ${incident.alert_count} firings` : ""}`);
  } else if (incident.source === "manual") {
    add(incident.created_at, "Investigation requested", incident.requested_by ? `By ${incident.requested_by}` : "From the dashboard");
  } else {
    add(incident.created_at, "Incident opened", "From a reported symptom");
  }
  for (const inv of [...(incident.investigations || [])].reverse()) {
    add(inv.started_at, `Investigation ${inv.investigation_id} started`, inv.mode === "team" ? "The team" : "Single investigator");
    add(inv.finished_at, `Investigation ${inv.investigation_id} ${inv.status}`, inv.root_cause || inv.stop_reason || "");
  }
  for (const d of incident.decisions || []) {
    add(d.decided_at, decisionLabel(d.decision), `By ${d.decided_by}`);
  }
  add(incident.resolved_at, "Alert resolved", "Azure Monitor reported the condition cleared.");
  add(incident.window_end, "Window ends", "The period Atlas examined ends.");
  return events.sort((a, b) => Date.parse(a.time) - Date.parse(b.time));
}
