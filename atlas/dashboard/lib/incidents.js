// lib/incidents.js: the incidents page's arithmetic, as pure functions (easy to test): the summary
// strip, search and the status filter over the loaded rows, and how a row reads.

// The summary strip: over every incident of the chosen period (not narrowed by search or status,
// so the numbers don't jump while you type).
export function summarize(incidents) {
  const rows = incidents || [];
  return {
    total: rows.length,
    completed: rows.filter((r) => r.status === "completed").length,
    incomplete: rows.filter((r) => r.status === "incomplete").length,
    cost: rows.reduce((sum, r) => sum + (Number(r.cost_usd) || 0), 0),
  };
}

// Search (symptom, alert rule, root cause, "#id") and the status filter, without case.
export function filterIncidents(incidents, { q = "", status = "" } = {}) {
  const words = q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return (incidents || []).filter((r) => {
    if (status && r.status !== status) return false;
    if (!words.length) return true;
    const text = [r.symptom, r.alert_rule, r.root_cause, `#${r.incident_id}`].filter(Boolean).join(" ").toLowerCase();
    return words.every((word) => text.includes(word));
  });
}

// The row's title: the alert rule for an alert, else the symptom with a capital first letter.
export function titleOf(incident) {
  const text = (incident.alert_rule || incident.symptom || "").trim();
  return text ? text[0].toUpperCase() + text.slice(1) : `Incident ${incident.incident_id}`;
}

export const SOURCES = { symptom: "Symptom", alert: "Alert", manual: "Investigate now" };

// Confidence as signal bars (3, 2, 1) and a tone; none when there's no diagnosis.
export function confidenceLevel(confidence) {
  return (
    { high: { bars: 3, tone: "ok" }, medium: { bars: 2, tone: "warn" }, low: { bars: 1, tone: "bad" } }[confidence] || {
      bars: 0,
      tone: "neutral",
    }
  );
}

// The period choices (?age=), shared by the server page and the filters bar; "all": no lower bound.
export const AGES = { 1: "Last 24 hours", 7: "Last 7 days", 30: "Last 30 days", all: "All time" };

export function sinceFor(age, now = Date.now()) {
  return age === "all" ? undefined : new Date(now - Number(age) * 86_400_000).toISOString();
}
