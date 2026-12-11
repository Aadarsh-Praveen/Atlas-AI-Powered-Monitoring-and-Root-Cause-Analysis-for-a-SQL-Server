"use client";
// components/ChatInput.jsx: the question box every chat shares: the text, the mic (dictation with
// the browser's Web Speech API, decision 9: useDictation.js; hidden where the browser has none), Ask,
// and "New conversation". Nothing is sent until Ask; a dictated question can be read and edited first.

import { useCallback, useRef } from "react";
import { MicIcon, StopIcon } from "./Icons";
import useDictation from "./useDictation";

export default function ChatInput({
  question,
  setQuestion,
  onAsk,
  pending,
  canStartOver = false,
  onStartOver,
  placeholder = "e.g. What did the auditor object to?",
  askLabel = "Ask",
}) {
  // Dictation adds to what's already typed: remember the text when the mic was switched on.
  const typedBefore = useRef("");
  const onDictated = useCallback(
    (text) => setQuestion(typedBefore.current ? `${typedBefore.current} ${text}` : text),
    [setQuestion],
  );
  const dictation = useDictation(onDictated);
  const listening = dictation.state === "listening";
  const micAvailable = dictation.state !== "unsupported";

  function toggleMic() {
    if (listening) return dictation.stop();
    typedBefore.current = question.trim();
    dictation.start();
  }

  function submit(event) {
    event.preventDefault();
    if (!question.trim() || pending) return;
    if (listening) dictation.stop();
    onAsk();
  }

  return (
    <>
      <form onSubmit={submit} className="chat-form">
        <label className="field">
          <span className="sr-only">Your question</span>
          <textarea
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            rows={2}
            maxLength={2000}
            placeholder={placeholder}
            disabled={pending}
          />
        </label>
        <div className="row">
          {micAvailable && (
            <button
              className={listening ? "btn mic listening" : "btn mic"}
              type="button"
              onClick={toggleMic}
              disabled={pending}
              aria-pressed={listening}
              aria-label={listening ? "Stop dictation" : "Dictate your question"}
              title="Dictate: your speech becomes text in the box; nothing is sent until you press Ask."
            >
              {listening ? <StopIcon size={20} /> : <MicIcon size={20} />}
            </button>
          )}
          <button className="btn btn-primary" type="submit" disabled={pending || !question.trim()}>
            {pending ? "Thinking… (up to 90 s)" : askLabel}
          </button>
          {canStartOver && (
            <button className="btn" type="button" onClick={onStartOver} disabled={pending}>
              New conversation
            </button>
          )}
        </div>
      </form>
      {dictation.state === "listening" && (
        <p className="muted tiny" role="status">
          Listening… Press ■ when done, then read the text and press Ask.
        </p>
      )}
      {dictation.message && <p className="hint">{dictation.message}</p>}
    </>
  );
}
