"use client";
// components/ChatBox.jsx: the compact chat (the floating panel and /chat). Answers are shown as
// TEXT, with their citations; a step of the investigation on this page links to its row. When
// there's no answer (out of time, budget, citations that didn't check out), the Assistant's own
// sentence is shown instead. The incident page's Ask Atlas tab uses AskPanel.jsx: the same
// conversation (useAssistantChat.js) in the report layout.
//
// `endpoint` and `fetchImpl` can be swapped in tests.

import { useState } from "react";
import { citationTarget } from "../lib/diagnosis";
import { formatUsd } from "../lib/format";
import ChatInput from "./ChatInput";
import useAssistantChat from "./useAssistantChat";

// `suggestions`: example questions shown before the first one; clicking fills the box (never sends).
export default function ChatBox({
  incidentId = null,
  investigationId = null,
  suggestions = [],
  endpoint = "/api/chat",
  fetchImpl,
}) {
  const chat = useAssistantChat({ incidentId, endpoint, fetchImpl });
  const [question, setQuestion] = useState("");

  async function ask() {
    if (await chat.ask(question)) setQuestion("");
  }

  return (
    <section className="card chat" aria-labelledby="chat-heading">
      <h2 id="chat-heading">Ask Atlas</h2>
      <p className="muted small">
        Answers come from the stored investigation and ShopLite's runbooks, with citations; not from the live
        system. For current data, use "Investigate now".
      </p>

      {suggestions.length > 0 && chat.turns.length === 0 && (
        <div className="suggestions" aria-label="Example questions">
          {suggestions.map((text) => (
            <button key={text} type="button" className="chip" onClick={() => setQuestion(text)} disabled={chat.pending}>
              {text}
            </button>
          ))}
        </div>
      )}

      <ol className="turns">
        {chat.turns.map((turn) => (
          <li key={turn.seq} className="turn">
            <p className="question">{turn.question}</p>
            {turn.answer ? (
              <div className="answer">
                <p className="answer-text">{turn.answer.answer}</p>
                {turn.answer.citations?.length > 0 && (
                  <ul className="citations" aria-label="Citations">
                    {turn.answer.citations.map((citation, i) => {
                      const target = citationTarget(citation, investigationId);
                      return (
                        <li key={i}>
                          {target.href ? <a href={target.href}>{target.text}</a> : target.text}
                          {citation.note ? `: ${citation.note}` : ""}
                        </li>
                      );
                    })}
                  </ul>
                )}
                {turn.answer.unknowns?.length > 0 && (
                  <p className="muted small">Not in the record: {turn.answer.unknowns.join("; ")}</p>
                )}
              </div>
            ) : (
              <p className="notice notice-warn">{turn.message}</p>
            )}
            <p className="muted tiny">
              {formatUsd(turn.cost_usd, 3)} · {Math.round((turn.duration_ms || 0) / 1000)} s · {turn.tool_calls} lookups
            </p>
          </li>
        ))}
      </ol>

      <ChatInput
        question={question}
        setQuestion={setQuestion}
        onAsk={ask}
        pending={chat.pending}
        canStartOver={Boolean(chat.conversationId)}
        onStartOver={chat.startOver}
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
  );
}
