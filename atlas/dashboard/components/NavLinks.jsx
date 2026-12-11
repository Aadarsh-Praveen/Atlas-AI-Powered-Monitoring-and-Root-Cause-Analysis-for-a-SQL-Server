"use client";
// components/NavLinks.jsx: the header's navigation, underlining the current section
// (aria-current tells screen readers which one it is).

import Link from "next/link";
import { usePathname } from "next/navigation";
import { SparkleIcon } from "./Icons";

const LINKS = [
  { href: "/", label: "Incidents", match: (p) => p === "/" || p.startsWith("/incidents") || p.startsWith("/investigate") },
  { href: "/overview", label: "Overview", match: (p) => p.startsWith("/overview") },
  { href: "/chat", label: "Ask Atlas", match: (p) => p.startsWith("/chat"), icon: SparkleIcon },
];

export default function NavLinks() {
  const pathname = usePathname() || "/";
  return (
    <nav className="main-nav" aria-label="Main">
      {LINKS.map(({ href, label, match, icon: Icon }) => {
        const current = match(pathname);
        return (
          <Link key={href} href={href} className={current ? "active" : undefined} aria-current={current ? "page" : undefined}>
            {Icon ? <Icon size={18} /> : null}
            {label}
          </Link>
        );
      })}
    </nav>
  );
}
