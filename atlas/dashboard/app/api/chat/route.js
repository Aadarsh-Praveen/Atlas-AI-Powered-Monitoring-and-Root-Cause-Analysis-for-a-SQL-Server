// app/api/chat/route.js: the chat box's one endpoint (POST). A route handler, not a server
// action, because Vercel documents `maxDuration` for routes: an answer can take up to atlas-api's
// 90 s (ATLAS_CHAT_TIMEOUT_SECONDS), the client waits 110 s, and this function may run 120 s,
// all under the plan's limit (Hobby: 300 s; Phase 8 decision 1).
//
// It checks the session itself (proxy.js doesn't cover /api), then passes the question, the
// conversation and the signed-in person to atlas-api, which runs the Assistant and records the turn.

import { atlas, messageOf } from "../../../lib/atlas";
import { currentUser } from "../../../lib/session";

export const maxDuration = 120;

const MAX_MESSAGE = 2000;

export async function POST(request) {
  const user = await currentUser();
  if (!user) return Response.json({ error: "Your session ended. Sign in again." }, { status: 401 });

  let body;
  try {
    body = await request.json();
  } catch {
    return Response.json({ error: "The request wasn't JSON." }, { status: 400 });
  }
  const message = typeof body?.message === "string" ? body.message.trim() : "";
  if (!message || message.length > MAX_MESSAGE) {
    return Response.json({ error: `Ask a question (at most ${MAX_MESSAGE} characters).` }, { status: 400 });
  }
  const id = (value) => (Number.isInteger(value) && value > 0 ? value : null);

  try {
    const result = await atlas.chat(
      { message, conversationId: id(body.conversationId), incidentId: id(body.incidentId) },
      user.email,
    );
    return Response.json(result);
  } catch (error) {
    const status = Number.isInteger(error?.status) ? error.status : 500;
    return Response.json({ error: messageOf(error) }, { status });
  }
}
