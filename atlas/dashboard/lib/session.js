// lib/session.js: who is signed in, checked on the server for every page, server action and
// route (Next's advice: never rely on proxy.js alone).

import { redirect } from "next/navigation";
import { auth } from "../auth";
import { allowedObjectIds, DEV_USER, devBypassOn, isAllowed, tenantOf } from "./config";

// { name, email } of the signed-in, allowed person, or null. `email` is the readable label
// (email or sign-in name) recorded as "who"; the check itself is on the object ID and tenant.
export async function currentUser() {
  if (devBypassOn()) return DEV_USER;
  const session = await auth();
  const user = session?.user;
  if (!user || !isAllowed(user, allowedObjectIds(), tenantOf())) return null; // removed from the list: out now
  const label = user.label || user.oid;
  return { name: user.name || label, email: label };
}

// For pages: the person, or off to the sign-in page.
export async function requireUser() {
  const user = await currentUser();
  if (!user) redirect("/signin");
  return user;
}
