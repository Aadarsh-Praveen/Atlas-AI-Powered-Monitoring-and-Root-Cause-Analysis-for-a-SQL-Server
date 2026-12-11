// lib/format.js: how values read. Times are shown in UTC on purpose: alerts, the job's
// schedule, the runbook and every Atlas report use UTC, so nothing needs converting in your head.

export function formatUtc(value) {
  if (!value) return "–";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "–";
  return `${date.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

export function formatUsd(value, digits = 2) {
  if (value === null || value === undefined || value === "") return "–";
  const number = Number(value);
  return Number.isFinite(number) ? `$${number.toFixed(digits)}` : "–";
}

export function formatDuration(seconds) {
  if (seconds === null || seconds === undefined) return "–";
  const s = Math.round(Number(seconds));
  if (!Number.isFinite(s)) return "–";
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
}

export function formatPercent(fraction) {
  return fraction === null || fraction === undefined ? "–" : `${Math.round(Number(fraction) * 100)}%`;
}

// Statuses as shown (the store's names, read aloud), with the badge colour they get.
export const STATUSES = {
  queued: { label: "Queued", tone: "info" },
  investigating: { label: "Investigating", tone: "info" },
  completed: { label: "Completed", tone: "ok" },
  unreviewed: { label: "Unreviewed", tone: "warn" },
  incomplete: { label: "Incomplete", tone: "warn" },
  failed: { label: "Failed", tone: "bad" },
};

export function statusOf(status) {
  return STATUSES[status] || { label: status || "–", tone: "neutral" };
}

// A person's decisions, as the decision panel offers them.
export const DECISIONS = {
  approve_fix: { label: "Approve fix", needsNote: false, notePrompt: "Optional note" },
  reject_fix: { label: "Reject fix", needsNote: true, notePrompt: "Why is the fix rejected? (required)" },
  applied: { label: "Mark as applied", needsNote: true, notePrompt: "What was done, when? (required)" },
  resolved_without_action: { label: "Resolved without action", needsNote: false, notePrompt: "Optional note" },
};

export function decisionLabel(decision) {
  return DECISIONS[decision]?.label || "–";
}

export function shorten(text, max = 120) {
  if (!text) return "";
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}
