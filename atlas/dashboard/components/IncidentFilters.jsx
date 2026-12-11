"use client";
// components/IncidentFilters.jsx: search, status and period for the incidents list. Changing one
// updates the URL (?q=&status=&age=), and the server page re-reads atlas-api: the URL is the state,
// so a filtered list can be bookmarked or shared. Typing waits 300 ms before searching. Refresh
// asks the server for the current state without changing the filters.

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, useTransition } from "react";
import { AGES } from "../lib/incidents";
import { STATUSES } from "../lib/format";
import { CalendarIcon, ChevronDownIcon, RefreshIcon, SearchIcon } from "./Icons";

export default function IncidentFilters({ q = "", status = "", age = "30", order = "" }) {
  const router = useRouter();
  const [text, setText] = useState(q);
  const [pending, startTransition] = useTransition();
  const current = useRef({ q, status, age, order });
  current.current = { q, status, age, order };

  function go(changes) {
    const next = { ...current.current, ...changes };
    const params = new URLSearchParams();
    if (next.q.trim()) params.set("q", next.q.trim());
    if (next.status) params.set("status", next.status);
    if (next.age !== "30") params.set("age", next.age);
    if (next.order) params.set("order", next.order); // the When column's direction is kept
    const query = params.toString();
    startTransition(() => router.replace(query ? `/?${query}` : "/", { scroll: false }));
  }

  useEffect(() => {
    if (text === q) return undefined;
    const timer = setTimeout(() => go({ q: text }), 300);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text]);

  return (
    <div className="toolbar" aria-busy={pending}>
      <label className="search">
        <SearchIcon size={20} />
        <span className="sr-only">Search incidents</span>
        <input type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Search incidents…" />
      </label>
      <label className="select">
        <span className="sr-only">Status</span>
        <select value={status} onChange={(e) => go({ status: e.target.value })}>
          <option value="">All statuses</option>
          {Object.entries(STATUSES).map(([value, { label }]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        <ChevronDownIcon size={18} />
      </label>
      <label className="select with-icon">
        <CalendarIcon size={18} />
        <span className="sr-only">Period</span>
        <select value={age} onChange={(e) => go({ age: e.target.value })}>
          {Object.entries(AGES).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        <ChevronDownIcon size={18} />
      </label>
      <button className="btn" type="button" onClick={() => startTransition(() => router.refresh())} disabled={pending}>
        <RefreshIcon size={18} className={pending ? "spin" : undefined} />
        Refresh
      </button>
    </div>
  );
}
