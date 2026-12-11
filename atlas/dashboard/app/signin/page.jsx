// app/signin/page.jsx: the sign-in page, and Auth.js's error page (auth.js sends both here).
// An account that isn't on the allow-list comes back with ?error=AccessDenied.

import { redirect } from "next/navigation";
import { currentUser } from "../../lib/session";
import { signInWithEntra } from "../actions";

export const metadata = { title: "Sign in" };

const ERRORS = {
  AccessDenied: "This account isn't allowed to use the Atlas dashboard.",
  Configuration: "Sign-in isn't configured correctly (the dashboard's AUTH_ settings).",
};

export default async function SignInPage({ searchParams }) {
  if (await currentUser()) redirect("/");
  const params = await searchParams;
  const error = params?.error ? ERRORS[params.error] || "Sign-in didn't complete. Try again." : null;
  return (
    <section className="card narrow">
      <h1>Atlas</h1>
      <p>Sign in with your Microsoft work account. Only listed accounts may use the dashboard.</p>
      {error && (
        <p className="notice notice-error" role="alert">
          {error}
        </p>
      )}
      <form action={signInWithEntra}>
        <button className="btn btn-primary" type="submit">
          Sign in with Microsoft
        </button>
      </form>
    </section>
  );
}
