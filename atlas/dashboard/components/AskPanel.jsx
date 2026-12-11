"use client";
// components/AskPanel.jsx: the incident page's Ask Atlas tab, in the owner's answer design
// (2026-12-10): each question as a heading, the answer's first paragraph highlighted and the rest
// below, the diagnosis's recommended fix as the next step, what the record can't tell, and what the
// answer cost; beside it, the evidence the latest answer cites and a reminder that this is a stored
// snapshot, not the live system.
//
// Everything shown is the Assistant's real answer (useAssistantChat.js) or the stored diagnosis, as
// TEXT. Nothing is typed in: the design's hand-made parts (the session -> wait -> request chips, the
// SQL details) have no stored source and aren't shown.

import Link from "next/link";
import { useState } from "react";
import { formatUsd, formatUtc } from "../lib/format";
import ChatInput from "./ChatInput";
import {
  ArrowRightIcon,
  ChevronDownIcon,
  ClockIcon,
  FileSearchIcon,
  InfoIcon,
  SearchIcon,
  ShieldIcon,
  SparkleIcon,
  WorkflowIcon,
} from "./Icons";
import useAssistantChat from "./useAssistantChat";

// An answer's paragraphs (blank-line separated), trimmed, empty ones dropped.
export function paragraphs(text) {
  return (text || "")
    .split(/\n\s*\n/)
    .map((p) => p.trim())
    .filter(Boolean);
}

const STEP_REF = /^\s*(\d+)\s*\/\s*(\d+)\s*$/;

// One cited source, as the sidebar lists it.
export function sourceOf(citation, investigationId, stepsIndex = {}) {
  if (citation.kind === "step") {
    const match = STEP_REF.exec(citation.ref || "");
    if (!match) return { icon: "step", title: `Step ${citation.ref}`, detail: citation.note || "" };
    const [, investigation, seq] = match;
    const here = investigationId && Number(investigation) === Number(investigationId);
    const step = here ? stepsIndex[seq] : null;
    return {
      icon: "step",
      title: step ? (step.kind === "model_turn" ? "Model turn" : step.tool || "Tool call") : `Investigation ${investigation}`,
      detail: [step?.agent?.replaceAll("_", " "), citation.note].filter(Boolean).join(" · "),
      href: here ? `?tab=steps#step-${seq}` : null,
      label: here ? `Step ${seq}` : `Step ${seq} of investigation ${investigation}`,
    };
  }
  if (citation.kind === "knowledge") return { icon: "knowledge", title: citation.ref, detail: citation.note || "Runbook or document" };
  if (citation.kind === "memory") return { icon: "memory", title: `Past investigation ${citation.ref}`, detail: citation.note || "Atlas's approved diagnosis" };
  return { icon: "step", title: String(citation.ref || ""), detail: citation.note || "" };
}

const SOURCE_ICONS = { step: WorkflowIcon, knowledge: FileSearchIcon, memory: ClockIcon };

function AnswerCard({ turn, fix, showFix }) {
  const parts = paragraphs(turn.answer?.answer);
  const usage = `Answer cost ${formatUsd(turn.cost_usd, 3)} · ${Math.round((turn.duration_ms || 0) / 1000)} seconds · ${turn.tool_calls} lookup${turn.tool_calls === 1 ? "" : "s"}`;
  return (
    <section className="box answers" aria-label={`Question: ${turn.question}`}>
      <div className="askname">
        <SparkleIcon size={20} />
        Ask Atlas
        <span>{turn.answer ? "From stored work" : "No answer"}</span>
      </div>
      <h2 className="asked">{turn.question}</h2>
      {turn.answer ? (
        <>
          {parts.length > 0 && (
            <div className="lead">
              <p>{parts[0]}</p>
            </div>
          )}
          {parts.slice(1).map((p, i) => (
            <p key={i} className="prose">
              {p}
            </p>
          ))}
          {showFix && fix?.action && (
            <div className="review">
              <ShieldIcon size={22} />
              <div>
                <b>Recommended fix (from the diagnosis)</b>
                <p className="prose">{fix.action}</p>
                <Link className="link" href="?tab=diagnosis" scroll={false}>
                  Review risks and verification steps →
                </Link>
              </div>
            </div>
          )}
          {turn.answer.unknowns?.length > 0 && (
            <details>
              <summary>
                <InfoIcon size={20} />
                What remains unknown
                <ChevronDownIcon size={18} />
              </summary>
              <ul>
                {turn.answer.unknowns.map((u, i) => (
                  <li key={i}>{u}</li>
                ))}
              </ul>
            </details>
          )}
        </>
      ) : (
        <p className="notice notice-warn">{turn.message}</p>
      )}
      <div className="usage">{usage}</div>
    </section>
  );
}

export default function AskPanel({
  incidentId,
  investigationId = null,
  stepsIndex = {},
  fix = null,
  snapshotTime = null,
  suggestions = [],
  endpoint = "/api/chat",
  fetchImpl,
}) {
  const chat = useAssistantChat({ incidentId, endpoint, fetchImpl });
  const [question, setQuestion] = useState("");
  const answered = [...chat.turns].reverse().find((t) => t.answer);
  const sources = (answered?.answer?.citations || []).map((c) => sourceOf(c, investigationId, stepsIndex));

  async function ask() {
    if (await chat.ask(question)) setQuestion("");
  }

  return (
    <div className="columns">
      <div className="stack">
        {chat.turns.map((turn) => (
          <AnswerCard key={turn.seq} turn={turn} fix={fix} showFix={turn === answered} />
        ))}

        <section className="box answers ask-box" aria-label="Ask a question">
          <div className="askname">
            <SparkleIcon size={20} />
            {chat.turns.length ? "Ask a follow-up" : "Ask Atlas about this incident"}
          </div>
          {chat.turns.length === 0 && (
            <p>
              Answers come from this incident's stored investigation and ShopLite's runbooks, with their sources. Atlas
              can't see the live system here.
            </p>
          )}
          {suggestions.length > 0 && chat.turns.length === 0 && (
            <div className="suggestions" aria-label="Example questions">
              {suggestions.map((text) => (
                <button key={text} type="button" className="chip" onClick={() => setQuestion(text)} disabled={chat.pending}>
                  {text}
                </button>
              ))}
            </div>
          )}
          <ChatInput
            question={question}
            setQuestion={setQuestion}
            onAsk={ask}
            pending={chat.pending}
            canStartOver={Boolean(chat.conversationId)}
            onStartOver={chat.startOver}
            placeholder="e.g. What evidence supports the root cause?"
          />
          {chat.error && (
            <p className="notice notice-error" role="alert">
              {chat.error}
            </p>
          )}
          {chat.spent && (
            <p className="muted tiny">
              This conversation: {formatUsd(chat.spent.spent, 3)} of {formatUsd(chat.spent.max)}
            </p>
          )}
        </section>
      </div>

      <aside className="stack">
        <section className="box">
          <div className="boxtitle">
            <FileSearchIcon size={22} />
            <h2>Supporting evidence</h2>
            {sources.length > 0 && <small>{sources.length}</small>}
          </div>
          {sources.length === 0 && <p className="muted">The sources of the latest answer appear here.</p>}
          {sources.map((s, i) => {
            const Icon = SOURCE_ICONS[s.icon];
            return (
              <div className="source" key={i}>
                <Icon size={20} />
                <div>
                  <b>{s.title}</b>
                  {s.detail && <small>{s.detail}</small>}
                </div>
                {s.href ? (
                  <Link href={s.href} scroll={false}>
                    {s.label}
                    <ArrowRightIcon size={15} />
                  </Link>
                ) : s.label ? (
                  <span className="muted tiny">{s.label}</span>
                ) : null}
              </div>
            );
          })}
        </section>

        <section className="box">
          <div className="boxtitle">
            <ClockIcon size={22} />
            <h2>Stored snapshot</h2>
          </div>
          <p>{snapshotTime ? `As of ${formatUtc(snapshotTime)}` : "No investigation stored yet."}</p>
          <p>Answers describe this stored record. The live system may have changed since: check it before acting.</p>
          <Link className="more" href="/investigate">
            <SearchIcon size={18} />
            Investigate now
          </Link>
        </section>
      </aside>
    </div>
  );
}
