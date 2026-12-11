"use client";
// components/useAssistantChat.js: one conversation with the Assistant (Phase 8, A4), shared by
// every chat on the dashboard (the floating panel, /chat, the incident's Ask Atlas tab). One
// request per question: it posts to /api/chat (the dashboard's own server, which holds the tokens)
// and waits at most 110 s. Failures become a sentence in `error`; an answer the Assistant couldn't
// give comes back as a turn with its own message.

import { useCallback, useState } from "react";

export const WAIT_MS = 110_000;

export default function useAssistantChat({ incidentId = null, endpoint = "/api/chat", fetchImpl } = {}) {
  const [conversationId, setConversationId] = useState(null);
  const [turns, setTurns] = useState([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(null);
  const [spent, setSpent] = useState(null);

  // Returns true when the question got a turn (answered or not), false on a failure.
  const ask = useCallback(
    async (question) => {
      const message = (question || "").trim();
      if (!message || pending) return false;
      setPending(true);
      setError(null);
      try {
        const response = await (fetchImpl || fetch)(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message, conversationId, incidentId }),
          signal: AbortSignal.timeout(WAIT_MS),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          setError(data.error || `The dashboard answered ${response.status}.`);
          return false;
        }
        setConversationId(data.conversation_id);
        setTurns((previous) => [...previous, data.turn]);
        setSpent({ spent: data.spent_usd, max: data.max_cost_usd });
        return true;
      } catch (failure) {
        setError(
          failure?.name === "TimeoutError"
            ? "No answer within 110 s. Ask a narrower question, or try again."
            : "The dashboard couldn't be reached. Try again.",
        );
        return false;
      } finally {
        setPending(false);
      }
    },
    [conversationId, endpoint, fetchImpl, incidentId, pending],
  );

  const startOver = useCallback(() => {
    setConversationId(null);
    setTurns([]);
    setSpent(null);
    setError(null);
  }, []);

  return { conversationId, turns, pending, error, spent, ask, startOver };
}
