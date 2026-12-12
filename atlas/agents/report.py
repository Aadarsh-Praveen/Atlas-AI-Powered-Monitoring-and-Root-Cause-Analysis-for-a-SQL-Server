"""A readable Markdown report of one investigation: the diagnosis first, then the evidence
trail (each finding next to the tool call that showed it), then every step.

Built from plain dicts, so the same code renders a fresh investigation (the
loop's result) and a stored one (atlas show, from the Atlas store).
"""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime
from decimal import Decimal

EXCERPT_CHARS = 800
SUBMIT = "submit_diagnosis"


def _plain_steps(steps) -> list[dict]:
    """Dicts with a seq: stored steps have one; a fresh run's are numbered in order."""
    out = [asdict(s) if is_dataclass(s) else dict(s) for s in steps]
    for n, s in enumerate(out, start=1):
        s.setdefault("seq", n)
    return out


def _when(value) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S UTC")
    return str(value) if value is not None else "-"


def _money(value) -> str:
    return f"${Decimal(value or 0):.4f}"


def _list(items) -> str:
    return "\n".join(f"- {i}" for i in items) if items else "- (none)"


def render(meta: dict, diagnosis: dict | None, steps) -> str:
    """meta: symptom, environment, window_start, window_end, status, stop_reason, model_deployment,
    model_id, prompt_version, tool_calls, input/output tokens or tokens, cost_usd, max_* budgets,
    investigation_id (optional)."""
    steps = _plain_steps(steps)
    calls = {s["tool_use_id"]: s for s in steps
             if s.get("kind") == "tool_call" and s.get("tool_use_id") and s.get("tool_name") != SUBMIT}
    rejected = [s for s in steps if s.get("tool_name") == SUBMIT and s.get("error")]
    title = f"Investigation {meta.get('investigation_id') or '(not stored)'}"
    lines = [f"# {title}", ""]
    status = meta.get("status")
    if status == "unreviewed":
        lines += ["> **Unreviewed**: the auditor did not approve this diagnosis (see **Review** below). Treat it as "
                  "a proposal, not a finding.", ""]
    elif status != "completed":
        lines += [f"> **Incomplete** ({meta.get('stop_reason')}): this diagnosis is what was found before the "
                  f"investigation stopped. Treat its conclusions with the confidence it states.", ""]
    lines += [
        f"**Symptom:** {meta.get('symptom')}",
        f"**Window:** {_when(meta.get('window_start'))} to {_when(meta.get('window_end'))} "
        f"({'production' if meta.get('environment') == 'prod' else 'local'})",
        "",
    ]

    d = diagnosis or {}
    prose = d.get("prose") or {}
    if prose.get("narrative"):
        lines += ["## Summary", "", prose["narrative"], "",
                  f"**Dashboard summary:** {prose.get('dashboard_summary', '-')}", "",
                  "_Written by Atlas's scribe from the diagnosis and the review; the evidence below is rendered "
                  "from the record._", ""]
    fix = d.get("recommended_fix") or {}
    lines += ["## Diagnosis", "",
              f"**Confidence:** {d.get('confidence', '-')}", "",
              d.get("summary", "(no diagnosis)"), "",
              f"**Root cause:** {d.get('root_cause') or 'not determined'}", ""]
    affected = d.get("affected") or {}
    if affected:
        parts = [f"{k.replace('_', ' ')}: {', '.join(v) if isinstance(v, list) else v}"
                 for k, v in affected.items() if v]
        lines += [f"**Affected:** {'; '.join(parts)}", ""]
    lines += ["### Recommended fix (for a person to review and apply; Atlas never applies it)", "",
              fix.get("action", "-"), ""]
    if fix.get("commands"):
        lines += ["```", fix["commands"], "```", ""]
    lines += [f"**Risk:** {fix.get('risk', '-')}", f"**Urgency:** {fix.get('urgency', '-')}", "",
              "### How to verify the fix", "", _list(d.get("verify_fix")), "",
              "### Open questions", "", _list(d.get("open_questions")), ""]
    if d.get("hypotheses_ruled_out"):
        lines += ["### Ruled out", ""] + [f"- **{h.get('hypothesis')}**: {h.get('why')}"
                                          for h in d["hypotheses_ruled_out"]] + [""]

    review = d.get("review")
    if review:
        verdict = "approved" if review.get("approved") else "NOT approved"
        lines += ["## Review", "", f"**The auditor:** {verdict}, after {review.get('rounds', 0)} review(s)."
                  + (f" ({review['note']})" if review.get("note") else ""), ""]
        for n, r in enumerate(review.get("reviews") or [], start=1):
            lines.append(f"{n}. **{r.get('verdict', '?').replace('_', ' ')}**: {r.get('summary', '')}")
            lines += [f"   - *{o.get('about', '').replace('_', ' ')}*: {o.get('issue')} **To fix:** {o.get('to_fix')}"
                      for o in r.get("objections") or []]
            lines.append("")

    lines += ["## Evidence", ""]
    for n, item in enumerate(d.get("evidence") or [], start=1):
        call = calls.get(item.get("tool_use_id"))
        supports = f" ({item['supports'].replace('_', ' ')})" if item.get("supports") else ""
        cited = f" [cited as {item['cited_as']}]" if item.get("cited_as") else ""
        lines.append(f"{n}. {item.get('finding')}{supports}{cited}")
        if call:
            args = json.dumps(call.get("input") or {}, ensure_ascii=False)
            excerpt = (call.get("output_text") or "")[:EXCERPT_CHARS]
            lines += [f"   - from step {call.get('seq', '?')}: `{call.get('tool_name')}` {args} at {_when(call.get('started_at'))}",
                      "", "   ```", "   " + excerpt.replace("\n", "\n   "), "   ```", ""]
        else:
            lines += [f"   - tool call `{item.get('tool_use_id')}` (not found in the steps)", ""]

    if rejected:
        lines += ["## Rejected submissions", "",
                  f"The model submitted a diagnosis that Atlas rejected {len(rejected)} time(s); each was sent back "
                  "with these problems:", ""]
        for n, s in enumerate(rejected, start=1):
            problems = [p.strip() for p in (s.get("output_text") or s["error"]).replace("REJECTED:", "").split("\n- ")
                        if p.strip()]
            lines.append(f"{n}. Step {s.get('seq', '?')}:")
            lines += [f"   - {p}" for p in problems] + [""]

    tokens = meta.get("tokens") or ((meta.get("input_tokens") or 0) + (meta.get("output_tokens") or 0))
    lines += ["## The run", "",
              "| | |", "|---|---|",
              f"| Status | {meta.get('status')} ({meta.get('stop_reason')}) |",
              f"| Model | {meta.get('model_deployment')} ({meta.get('model_id')}), prompt {meta.get('prompt_version')} |",
              f"| Budget profile | {meta.get('budget_profile') or 'full'} |",
              f"| Tool calls | {meta.get('tool_calls')} of {meta.get('max_tool_calls')} |",
              f"| Tokens | {tokens} of {meta.get('max_tokens')} |",
              f"| Cost | {_money(meta.get('cost_usd'))} of {_money(meta.get('max_cost_usd'))} |"]
    if meta.get("cache_read_tokens") or meta.get("cache_creation_tokens"):
        lines.append(f"| Prompt cache | {meta.get('cache_read_tokens') or 0} tokens read, "
                     f"{meta.get('cache_creation_tokens') or 0} written |")
    lines.append("")

    lines += ["## Steps", "", "| # | Agent | Step | Tool | ms | Tokens | Cost | Note |", "|---|---|---|---|---|---|---|---|"]
    for n, s in enumerate(steps, start=1):
        tokens = (s.get("input_tokens") or 0) + (s.get("output_tokens") or 0)
        note = (s.get("error") or "")[:80].replace("|", "/").replace("\n", " ")
        lines.append(f"| {s.get('seq', n)} | {s.get('agent') or 'investigator'} | {s.get('kind')} | {s.get('tool_name') or ''} | {s.get('duration_ms')} | "
                     f"{tokens or ''} | {_money(s['cost_usd']) if s.get('cost_usd') else ''} | {note} |")
    lines += ["", "_Atlas is read-only: it gathered evidence and recommends; a person decides and applies._", ""]
    return "\n".join(lines)
