// app/layout.jsx: the frame around every page: the header (mark, navigation, who's signed in,
// sign-out), the main area, the footer, and the chat button at the bottom right. A server
// component: it reads the session on the server.

import Link from "next/link";
import ChatLauncher from "../components/ChatLauncher";
import { AtlasMark, ClockIcon, ShieldIcon, SignOutIcon } from "../components/Icons";
import NavLinks from "../components/NavLinks";
import { currentUser } from "../lib/session";
import { signOutNow } from "./actions";
import "./globals.css";

export const metadata = {
  title: { default: "Atlas", template: "%s · Atlas" },
  description: "Atlas: incidents, diagnoses and decisions for ShopLite's SQL Server.",
  robots: { index: false, follow: false }, // a private tool: keep it out of search engines
};

export const viewport = { width: "device-width", initialScale: 1 };

function firstName(name) {
  return (name || "").split(/[\s(@]/)[0] || name;
}

export default async function RootLayout({ children }) {
  const user = await currentUser();
  return (
    <html lang="en">
      <body>
        <a className="skip-link" href="#main">
          Skip to content
        </a>
        <header className="site-header">
          <div className="container header-row">
            <Link href="/" className="brand" aria-label="Atlas: incidents">
              <AtlasMark />
              <span className="wordmark">ATLAS</span>
            </Link>
            {user && <NavLinks />}
            {user && (
              <div className="who">
                <details className="user-menu">
                  <summary>
                    <span className="avatar" aria-hidden="true">
                      {(user.name || "?")[0].toUpperCase()}
                    </span>
                    <span className="user-name">{firstName(user.name)}</span>
                  </summary>
                  <p className="user-detail">
                    Signed in as <strong>{user.email}</strong>
                  </p>
                </details>
                <form action={signOutNow}>
                  <button className="signout" type="submit">
                    <SignOutIcon size={20} />
                    <span>Sign out</span>
                  </button>
                </form>
              </div>
            )}
          </div>
        </header>
        <main id="main" className="container" tabIndex={-1}>
          {children}
        </main>
        <footer className="site-footer">
          <div className="container footer-row">
            <span>
              <ShieldIcon size={22} /> Atlas is read-only. People decide and apply every fix.
            </span>
            <span>
              <ClockIcon size={20} /> All times in UTC.
            </span>
          </div>
        </footer>
        {user && <ChatLauncher />}
      </body>
    </html>
  );
}
