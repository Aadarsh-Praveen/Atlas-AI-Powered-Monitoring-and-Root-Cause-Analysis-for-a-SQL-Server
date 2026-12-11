// auth.js: sign-in with Microsoft Entra ID (Auth.js, next-auth 5.0.0-beta.32, pinned: Phase 8
// decision 6).
//
//   - The provider reads AUTH_MICROSOFT_ENTRA_ID_ID, _SECRET and _ISSUER (single tenant:
//     https://login.microsoftonline.com/<tenant-id>/v2.0). AUTH_SECRET encrypts the cookie.
//   - Sessions are an encrypted cookie (JWT), no database: only atlas-api touches the store.
//   - The allow-list (Entra object IDs, in your tenant: lib/config.js says why not emails) is
//     checked here, at sign-in (returning false stops the sign-in and sends the person to the
//     error page, our /signin), and again on every request (lib/session.js), so removing
//     someone takes effect at once, not when their cookie expires.

import NextAuth from "next-auth";
import MicrosoftEntraID from "next-auth/providers/microsoft-entra-id";
import { allowedObjectIds, identityOf, isAllowed, tenantOf } from "./lib/config";

export const { handlers, auth, signIn, signOut } = NextAuth({
  providers: [
    MicrosoftEntraID({
      clientId: process.env.AUTH_MICROSOFT_ENTRA_ID_ID,
      clientSecret: process.env.AUTH_MICROSOFT_ENTRA_ID_SECRET,
      issuer: process.env.AUTH_MICROSOFT_ENTRA_ID_ISSUER,
    }),
  ],
  session: { strategy: "jwt", maxAge: 8 * 60 * 60 }, // a working day; sign in again after
  pages: { signIn: "/signin", error: "/signin" },
  callbacks: {
    signIn({ profile }) {
      return isAllowed(identityOf(profile), allowedObjectIds(), tenantOf());
    },
    // Keep who (oid, tid) and the readable label in the encrypted cookie.
    jwt({ token, profile }) {
      if (profile) Object.assign(token, identityOf(profile));
      return token;
    },
    session({ session, token }) {
      session.user = { ...session.user, oid: token.oid, tid: token.tid, label: token.label };
      return session;
    },
  },
});
