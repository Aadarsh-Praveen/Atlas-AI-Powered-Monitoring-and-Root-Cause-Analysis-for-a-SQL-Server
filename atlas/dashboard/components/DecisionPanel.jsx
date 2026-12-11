"use client";
// components/DecisionPanel.jsx: record what a PERSON decided about the recommended fix
// (Phase 8, A3). A record, not an action: "Mark as applied" means you applied it yourself;
// nothing here touches SQL Server or Azure. A rejection needs a reason, "applied" a note.
//
// `action` is the server action (app/actions.js recordDecision), passed in by the page, so the
// panel can be tested with a stand-in.

import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";
import { DECISIONS } from "../lib/format";

export default function DecisionPanel({ incidentId, investigationId, action }) {
  const router = useRouter();
  const [decision, setDecision] = useState("");
  const [note, setNote] = useState("");
  const [result, setResult] = useState(null);
  const [pending, startTransition] = useTransition();

  const chosen = DECISIONS[decision];
  const noteMissing = Boolean(chosen?.needsNote) && note.trim() === "";
  const canSubmit = Boolean(chosen) && !noteMissing && !pending;

  function submit(event) {
    event.preventDefault();
    if (!canSubmit) return;
    startTransition(async () => {
      const outcome = await action({ incidentId, investigationId, decision, note });
      setResult(outcome);
      if (outcome.ok) {
        setDecision("");
        setNote("");
        router.refresh(); // the decisions list above re-reads atlas-api
      }
    });
  }

  return (
    <form className="card decision-panel" onSubmit={submit} aria-labelledby="decision-heading">
      <h2 id="decision-heading">Your decision</h2>
      <p className="muted small">
        Recorded with your name and the time. Atlas never applies a fix; "Mark as applied" records that you did.
      </p>
      <fieldset className="choices">
        <legend className="sr-only">Decision</legend>
        {Object.entries(DECISIONS).map(([value, { label }]) => (
          <label key={value} className="choice">
            <input
              type="radio"
              name="decision"
              value={value}
              checked={decision === value}
              onChange={() => setDecision(value)}
            />
            {label}
          </label>
        ))}
      </fieldset>
      <label className="field">
        <span>{chosen ? chosen.notePrompt : "Note"}</span>
        <textarea
          value={note}
          onChange={(event) => setNote(event.target.value)}
          rows={3}
          maxLength={2000}
          required={Boolean(chosen?.needsNote)}
        />
      </label>
      {noteMissing && <p className="hint">{chosen.label} needs a note.</p>}
      <button className="btn btn-primary" type="submit" disabled={!canSubmit}>
        {pending ? "Recording…" : "Record decision"}
      </button>
      {result && (
        <p className={result.ok ? "notice notice-ok" : "notice notice-error"} role="status">
          {result.ok ? "Recorded." : result.error}
        </p>
      )}
    </form>
  );
}
