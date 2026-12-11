"use server";
// app/actions.js: the dashboard's server actions. They run on the server; the browser only
// calls them. Each checks who is signed in first (never trusting proxy.js alone), then asks
// atlas-api, which records the person as "who". They return { ok, ... } or { ok: false, error }
// with a sentence for the person: never an exception, never a token.
//
// None of them changes a system: a decision is a record; "Investigate now" queues work for
// Atlas, which is read-only.

import { revalidatePath } from "next/cache";
import { signIn, signOut } from "../auth";
import { atlas, messageOf } from "../lib/atlas";
import { DECISIONS } from "../lib/format";
import { currentUser } from "../lib/session";

const SIGN_IN_AGAIN = { ok: false, error: "Your session ended. Sign in again." };

export async function recordDecision({ incidentId, investigationId, decision, note }) {
  const user = await currentUser();
  if (!user) return SIGN_IN_AGAIN;
  if (!DECISIONS[decision]) return { ok: false, error: "Choose a decision." };
  if (DECISIONS[decision].needsNote && !(note || "").trim()) {
    return { ok: false, error: `${DECISIONS[decision].label} needs a note.` };
  }
  try {
    const row = await atlas.decide(incidentId, { decision, note: (note || "").trim(), investigationId }, user.email);
    revalidatePath(`/incidents/${incidentId}`);
    revalidatePath("/");
    return { ok: true, decision: row };
  } catch (error) {
    return { ok: false, error: messageOf(error) };
  }
}

export async function investigateNow({ symptom, minutes }) {
  const user = await currentUser();
  if (!user) return SIGN_IN_AGAIN;
  const text = (symptom || "").trim();
  if (text.length < 3) return { ok: false, error: "Describe the problem in a few words." };
  try {
    const result = await atlas.investigateNow({ symptom: text, minutes: Number(minutes) || 60 }, user.email);
    revalidatePath("/");
    return { ok: true, incidentId: result.incident_id, message: result.message };
  } catch (error) {
    return { ok: false, error: messageOf(error) };
  }
}

export async function signInWithEntra() {
  await signIn("microsoft-entra-id", { redirectTo: "/" });
}

export async function signOutNow() {
  await signOut({ redirectTo: "/signin" });
}
