"use client";
// components/AutoRefresh.jsx: polling, not streaming (Phase 8, A3). While an incident is queued
// or being investigated, its page asks the server for fresh data every few seconds. The server
// re-reads atlas-api; nothing is pushed. Stops when the page is closed or the status settles
// (the page simply stops rendering this component).

import { useRouter } from "next/navigation";
import { useEffect } from "react";

export default function AutoRefresh({ seconds = 5 }) {
  const router = useRouter();
  useEffect(() => {
    const timer = setInterval(() => router.refresh(), seconds * 1000);
    return () => clearInterval(timer);
  }, [router, seconds]);
  return (
    <p className="muted small" role="status">
      Atlas is working on this incident; the page refreshes every {seconds} s.
    </p>
  );
}
