// lib/diagnosis.js: reading a stored investigation the way atlas/agents/report.py does, for
// the incident page: each evidence finding next to the step it cites, the steps grouped by
// agent, and where a chat citation points. Pure functions over atlas-api's JSON.

// Finishing and delegating are steps too, but not data tool calls (as the store counts them).
const SUBMIT_TOOLS = new Set(["submit_diagnosis", "submit_findings", "submit_review", "submit_report_prose", "submit_answer"]);
export function isDataCall(step) {
  return step.kind === "tool_call" && !SUBMIT_TOOLS.has(step.tool_name) && !(step.tool_name || "").startsWith("ask_");
}
export const EXCERPT_CHARS = 1500;

// Evidence items with the step that showed each one (or null when the cited call isn't found).
export function evidenceWithSteps(diagnosis, steps) {
  const calls = new Map();
  for (const step of steps || []) {
    if (step.tool_use_id && isDataCall(step)) {
      calls.set(step.tool_use_id, step);
    }
  }
  return (diagnosis?.evidence || []).map((item, index) => {
    const step = calls.get(item.tool_use_id) || null;
    const output = step?.output_text || "";
    return {
      n: index + 1,
      finding: item.finding,
      supports: item.supports ? item.supports.replaceAll("_", " ") : null,
      citedAs: item.cited_as || null,
      step: step && {
        seq: step.seq,
        agent: step.agent,
        tool: step.tool_name,
        input: step.input || {},
        startedAt: step.started_at,
        excerpt: output.slice(0, EXCERPT_CHARS),
        cut: output.length > EXCERPT_CHARS,
      },
    };
  });
}

// Steps grouped by agent, in the order each agent first acted, with its tokens and cost.
export function stepsByAgent(steps) {
  const groups = new Map();
  for (const step of steps || []) {
    const agent = step.agent || "investigator";
    if (!groups.has(agent)) groups.set(agent, { agent, steps: [], tokens: 0, cost: 0, toolCalls: 0 });
    const group = groups.get(agent);
    group.steps.push(step);
    group.tokens += (step.input_tokens || 0) + (step.output_tokens || 0);
    group.cost += Number(step.cost_usd || 0);
    if (isDataCall(step)) group.toolCalls += 1;
  }
  return [...groups.values()];
}

// Where an Assistant citation points: a step of the investigation on this page becomes a link to
// its row on the Agent steps tab (?tab=steps#step-N); anything else is described in words (never a
// link to an outside page).
export function citationTarget(citation, pageInvestigationId) {
  if (citation.kind === "step") {
    const match = /^\s*(\d+)\s*\/\s*(\d+)\s*$/.exec(citation.ref || "");
    if (!match) return { text: `step ${citation.ref}` };
    const [, investigation, seq] = match;
    if (pageInvestigationId && Number(investigation) === Number(pageInvestigationId)) {
      return { text: `step ${seq}`, href: `?tab=steps#step-${seq}` };
    }
    return { text: `investigation ${investigation}, step ${seq}` };
  }
  if (citation.kind === "knowledge") return { text: `knowledge: ${citation.ref}` };
  if (citation.kind === "memory") return { text: `past investigation ${citation.ref}` };
  return { text: String(citation.ref || "") };
}
