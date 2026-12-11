// lib/config.js: who may sign in, and the development bypass. Pure functions of the
// environment, so they're easy to test.
//
// WHO is decided by the account's Entra OBJECT ID (`oid`), in YOUR tenant (`tid`), never by its
// email or sign-in name: Microsoft's ID-token reference says `preferred_username` "can't be used
// to make authorization decisions" and `email` must "never" be used for authorization (both can
// change); it identifies a user by `oid`, with `tid`. The email (or sign-in name) is only the
// readable label shown on the page and recorded as "who" with each decision.

const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

// ATLAS_ALLOWED_OBJECT_IDS: comma-separated object IDs (Entra -> Users -> you -> Object ID).
// Empty means NOBODY: forgetting the setting must lock the door, not open it. Anything that
// isn't a GUID is ignored (so an email pasted by mistake lets nobody in).
export function allowedObjectIds(env = process.env) {
  return (env.ATLAS_ALLOWED_OBJECT_IDS || "")
    .split(",")
    .map((id) => id.trim().toLowerCase())
    .filter((id) => GUID.test(id));
}

// The tenant, from the issuer the sign-in uses: https://login.microsoftonline.com/<tenant-id>/v2.0
export function tenantOf(env = process.env) {
  const match = /login\.microsoftonline\.com\/([0-9a-f-]{36})\/v2\.0\/?$/i.exec(env.AUTH_MICROSOFT_ENTRA_ID_ISSUER || "");
  return match ? match[1].toLowerCase() : null;
}

// What we keep from an Entra profile (the ID token's claims): who, from where, and a label.
export function identityOf(profile) {
  const text = (value) => (typeof value === "string" ? value.trim() : "");
  return {
    oid: text(profile?.oid).toLowerCase(),
    tid: text(profile?.tid).toLowerCase(),
    label: text(profile?.email) || text(profile?.preferred_username) || text(profile?.name),
  };
}

export function isAllowed(identity, allowed, tenant) {
  return Boolean(
    tenant && identity?.tid === tenant && identity?.oid && GUID.test(identity.oid) && allowed.includes(identity.oid),
  );
}

// The development bypass: only under `npm run dev`. Anywhere else, the setting being on is an
// error, not a quiet "no": someone meant to use it, and it must not silently do nothing either.
export function devBypassOn(env = process.env) {
  if (env.ATLAS_DEV_AUTH_BYPASS !== "true") return false;
  if (env.NODE_ENV !== "development") {
    throw new Error("ATLAS_DEV_AUTH_BYPASS=true is for `npm run dev` only: refusing to run with it on.");
  }
  return true;
}

export const DEV_USER = { name: "Developer (sign-in bypassed)", email: "dev@localhost" };
