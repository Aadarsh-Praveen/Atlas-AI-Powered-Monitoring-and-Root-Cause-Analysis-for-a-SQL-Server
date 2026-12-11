// proxy.js (Next.js 16's name for middleware): send anyone who isn't signed in to /signin
// before a page renders. A first gate only: every page, server action and route checks the
// session again (lib/session.js), including the allow-list.
//
// Not matched: Auth.js's own routes and our API routes (they answer 401 themselves rather than
// redirect a fetch), the sign-in page, and static files.

import { auth } from "./auth";
import { devBypassOn } from "./lib/config";

const withSignIn = auth((request) => {
  if (!request.auth) {
    return Response.redirect(new URL("/signin", request.nextUrl));
  }
});

export function proxy(request, event) {
  if (devBypassOn()) return; // npm run dev with the bypass: let it through
  return withSignIn(request, event);
}

export const config = {
  matcher: ["/((?!api/|_next/static|_next/image|favicon.ico|icon.svg|signin).*)"],
};
