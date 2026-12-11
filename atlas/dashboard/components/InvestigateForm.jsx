"use client";
// components/InvestigateForm.jsx: "Investigate now" (Phase 8, A4 and decision 2). Queues a manual
// incident for Atlas's next job run; it doesn't start anything immediately, and the form says so.
// At most ATLAS_MANUAL_PER_DAY per UTC day (atlas-api refuses beyond that, with the reason).

import Link from "next/link";
import { useState, useTransition } from "react";

const WINDOWS = [15, 30, 60, 120, 240];

export default function InvestigateForm({ action }) {
  const [symptom, setSymptom] = useState("");
  const [minutes, setMinutes] = useState(60);
  const [result, setResult] = useState(null);
  const [pending, startTransition] = useTransition();

  function submit(event) {
    event.preventDefault();
    if (pending || symptom.trim().length < 3) return;
    startTransition(async () => {
      const outcome = await action({ symptom, minutes });
      setResult(outcome);
      if (outcome.ok) setSymptom("");
    });
  }

  return (
    <form className="card" onSubmit={submit}>
      <p className="notice notice-info">
        This queues an investigation. It waits for the next weekday job run (every 15 minutes, 13:00–22:45 UTC);
        each one can spend up to a team budget, and there's a daily limit.
      </p>
      <label className="field">
        <span>What's wrong, in plain words</span>
        <textarea
          value={symptom}
          onChange={(event) => setSymptom(event.target.value)}
          rows={3}
          minLength={3}
          maxLength={500}
          placeholder="e.g. checkout is slow since 14:20"
          required
        />
      </label>
      <label className="field">
        <span>Look at the last</span>
        <select value={minutes} onChange={(event) => setMinutes(Number(event.target.value))}>
          {WINDOWS.map((m) => (
            <option key={m} value={m}>
              {m < 60 ? `${m} minutes` : `${m / 60} hour${m > 60 ? "s" : ""}`}
            </option>
          ))}
        </select>
      </label>
      <button className="btn btn-primary" type="submit" disabled={pending || symptom.trim().length < 3}>
        {pending ? "Queuing…" : "Queue investigation"}
      </button>
      {result && (
        <p className={result.ok ? "notice notice-ok" : "notice notice-error"} role="status">
          {result.ok ? (
            <>
              {result.message} <Link href={`/incidents/${result.incidentId}`}>Open incident {result.incidentId}</Link>
            </>
          ) : (
            result.error
          )}
        </p>
      )}
    </form>
  );
}
