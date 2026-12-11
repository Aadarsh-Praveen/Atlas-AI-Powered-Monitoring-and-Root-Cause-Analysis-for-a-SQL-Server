// app/page.jsx: the incidents page, the dashboard's home (Phase 8, A3).
//
//   - the summary strip: total, completed, incomplete, total cost, for the chosen period;
//   - the table: incident, when (UTC, newest first), the shown status (the latest investigation's,
//     else the incident's), confidence, root cause, cost, and the latest human decision as its own
//     column ("Pending" until someone decides; decision 4);
//   - search, status and period in the URL (?q=&status=&age=). One request to atlas-api per view:
//     the latest 100 incidents of the period; search and status narrow those here, so the summary
//     doesn't jump while you type.

import Link from "next/link";
import Confidence from "../components/Confidence";
import {
  ArrowDownIcon,
  ArrowUpIcon,
  CheckCircleIcon,
  ChevronRightIcon,
  CoinsIcon,
  DashedCircleIcon,
  PulseIcon,
  SearchIcon,
} from "../components/Icons";
import IncidentFilters from "../components/IncidentFilters";
import StatusBadge from "../components/StatusBadge";
import { atlas, messageOf } from "../lib/atlas";
import { decisionLabel, formatUsd, shorten, STATUSES } from "../lib/format";
import { AGES, filterIncidents, sinceFor, SOURCES, summarize, titleOf } from "../lib/incidents";
import { requireUser } from "../lib/session";

export const metadata = { title: "Incidents" };
export const dynamic = "force-dynamic"; // always the store's current state

const LIMIT = 100;

function When({ value }) {
  if (!value) return <span className="muted">–</span>;
  const d = new Date(value);
  const day = d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
  const time = d.toISOString().slice(11, 16);
  return (
    <time dateTime={d.toISOString()} className="when">
      {day}
      <span className="muted">{time}</span>
    </time>
  );
}

function Stat({ icon: Icon, tone, label, value }) {
  return (
    <div className="stat">
      <span className={`stat-icon tone-${tone}`}>
        <Icon size={28} />
      </span>
      <span>
        <span className="stat-label">{label}</span>
        <span className="stat-value">{value}</span>
      </span>
    </div>
  );
}

export default async function IncidentsPage({ searchParams }) {
  await requireUser();
  const params = await searchParams;
  const status = STATUSES[params?.status] ? params.status : "";
  const age = AGES[params?.age] ? params.age : "30";
  const q = typeof params?.q === "string" ? params.q.slice(0, 200) : "";
  const oldestFirst = params?.order === "asc";
  const query = (changes) => {
    const next = new URLSearchParams();
    const merged = { q, status, age: age === "30" ? "" : age, order: oldestFirst ? "asc" : "", ...changes };
    for (const [k, v] of Object.entries(merged)) if (v) next.set(k, v);
    const text = next.toString();
    return text ? `/?${text}` : "/";
  };

  let all = [];
  let error = null;
  try {
    all = await atlas.listIncidents({ since: sinceFor(age), limit: LIMIT });
  } catch (failure) {
    error = messageOf(failure);
  }
  const summary = summarize(all);
  const filtered = filterIncidents(all, { q, status }); // newest first, as atlas-api returns them
  const rows = oldestFirst ? [...filtered].reverse() : filtered;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Incidents</h1>
          <p className="subtitle">Review investigations, root causes, and decisions.</p>
        </div>
        <Link href="/investigate" className="btn btn-primary btn-large">
          <SearchIcon size={22} />
          Investigate now
        </Link>
      </div>

      <section className="summary card" aria-label={`Summary, ${AGES[age].toLowerCase()}`}>
        <Stat icon={PulseIcon} tone="info" label="Total incidents" value={summary.total} />
        <Stat icon={CheckCircleIcon} tone="ok" label="Completed" value={summary.completed} />
        <Stat icon={DashedCircleIcon} tone="warn" label="Incomplete" value={summary.incomplete} />
        <Stat icon={CoinsIcon} tone="cost" label="Total cost" value={formatUsd(summary.cost)} />
      </section>

      <section className="card table-card" aria-label="Incidents">
        <IncidentFilters q={q} status={status} age={age} order={oldestFirst ? "asc" : ""} />

        {error && <p className="notice notice-error">{error}</p>}
        {!error && rows.length === 0 && (
          <p className="empty muted">
            {all.length ? "No incidents match the search or status." : "No incidents in this period."}{" "}
            <Link href="/?age=all">Clear filters</Link>
          </p>
        )}
        {rows.length > 0 && (
          <div className="table-wrap">
            <table className="table incidents">
              <thead>
                <tr>
                  <th scope="col">Incident</th>
                  <th scope="col" aria-sort={oldestFirst ? "ascending" : "descending"}>
                    <Link href={query({ order: oldestFirst ? "" : "asc" })} className="sort" scroll={false}>
                      When (UTC) {oldestFirst ? <ArrowUpIcon size={15} /> : <ArrowDownIcon size={15} />}
                      <span className="sr-only">{oldestFirst ? ", oldest first: show newest first" : ", newest first: show oldest first"}</span>
                    </Link>
                  </th>
                  <th scope="col">Status</th>
                  <th scope="col">Confidence</th>
                  <th scope="col">Root cause</th>
                  <th scope="col" className="num">
                    Cost
                  </th>
                  <th scope="col">Decision</th>
                  <th scope="col">
                    <span className="sr-only">Open</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((incident) => {
                  const href = `/incidents/${incident.incident_id}`;
                  return (
                    <tr key={incident.incident_id}>
                      <td>
                        <Link href={href} className="incident-title">
                          {shorten(titleOf(incident), 70)}
                        </Link>
                        <div className="muted small">
                          #{incident.incident_id} · {SOURCES[incident.source] || incident.source}
                          {incident.alert_count > 1 ? ` · ${incident.alert_count} firings` : ""}
                        </div>
                      </td>
                      <td data-label="When (UTC)">
                        <When value={incident.created_at} />
                      </td>
                      <td data-label="Status">
                        <StatusBadge status={incident.status} />
                      </td>
                      <td data-label="Confidence">
                        <Confidence value={incident.confidence} />
                      </td>
                      <td className="root-cause" data-label="Root cause">{shorten(incident.root_cause, 70) || <span className="muted">—</span>}</td>
                      <td className="num" data-label="Cost">{formatUsd(incident.cost_usd)}</td>
                      <td data-label="Decision">
                        {incident.latest_decision ? (
                          <span title={`by ${incident.latest_decision_by}`}>{decisionLabel(incident.latest_decision)}</span>
                        ) : (
                          <span className="muted">Pending</span>
                        )}
                      </td>
                      <td>
                        <Link href={href} className="row-open" aria-label={`Open incident ${incident.incident_id}`}>
                          <ChevronRightIcon size={20} />
                        </Link>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        {!error && (
          <p className="table-foot muted">
            Showing {rows.length} of {all.length} incident{all.length === 1 ? "" : "s"}
            {all.length === LIMIT ? " (the latest 100 of this period)" : ""}
          </p>
        )}
      </section>
    </>
  );
}
