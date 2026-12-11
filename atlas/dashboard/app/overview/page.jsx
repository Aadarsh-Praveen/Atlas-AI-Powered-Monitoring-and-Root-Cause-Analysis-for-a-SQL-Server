// app/overview/page.jsx: how Atlas has been doing (Phase 8, A3): incidents by status,
// investigations per day (with cost), average cost and duration, the auditor's approval rate,
// the decisions people took; and a link to the Grafana dashboards for the server itself.

import StatusBadge from "../../components/StatusBadge";
import { atlas, messageOf } from "../../lib/atlas";
import { decisionLabel, DECISIONS, formatDuration, formatPercent, formatUsd, STATUSES } from "../../lib/format";
import { requireUser } from "../../lib/session";

export const metadata = { title: "Overview" };
export const dynamic = "force-dynamic";

const PERIODS = [7, 30, 90];

export default async function OverviewPage({ searchParams }) {
  await requireUser();
  const params = await searchParams;
  const days = PERIODS.includes(Number(params?.days)) ? Number(params.days) : 30;
  let o;
  try {
    o = await atlas.overview(days);
  } catch (error) {
    return <p className="notice notice-error">{messageOf(error)}</p>;
  }
  const perDay = o.investigations_per_day || [];
  const busiest = Math.max(1, ...perDay.map((d) => d.investigations));
  const grafana = process.env.ATLAS_GRAFANA_URL;

  return (
    <>
      <div className="page-head">
        <h1>Overview</h1>
        <nav className="filters" aria-label="Period">
          {PERIODS.map((p) => (
            <a key={p} href={`/overview?days=${p}`} className={p === days ? "btn btn-small active" : "btn btn-small"}>
              {p} days
            </a>
          ))}
        </nav>
      </div>

      <div className="stats">
        <div className="card stat">
          <span className="stat-value">{o.investigations}</span>
          <span className="muted small">investigations</span>
        </div>
        <div className="card stat">
          <span className="stat-value">{formatUsd(o.avg_cost_usd)}</span>
          <span className="muted small">average cost</span>
        </div>
        <div className="card stat">
          <span className="stat-value">{formatDuration(o.avg_duration_s)}</span>
          <span className="muted small">average duration</span>
        </div>
        <div className="card stat">
          <span className="stat-value">{formatPercent(o.auditor_approval_rate)}</span>
          <span className="muted small">approved by the auditor (team runs)</span>
        </div>
      </div>

      <section className="card">
        <h2>Incidents by status</h2>
        <ul className="inline-list">
          {Object.keys(STATUSES).map((status) => (
            <li key={status}>
              <StatusBadge status={status} /> {o.incidents_by_status?.[status] || 0}
            </li>
          ))}
        </ul>
      </section>

      <section className="card">
        <h2>Investigations per day</h2>
        {perDay.length === 0 ? (
          <p className="muted">None in this period.</p>
        ) : (
          <table className="table compact bars">
            <thead>
              <tr>
                <th>Day</th>
                <th>Investigations</th>
                <th className="num">Cost</th>
              </tr>
            </thead>
            <tbody>
              {perDay.map((d) => (
                <tr key={d.day}>
                  <td className="nowrap">{d.day}</td>
                  <td>
                    <span className="bar" style={{ width: `${(d.investigations / busiest) * 100}%` }} aria-hidden="true" />
                    {d.investigations}
                  </td>
                  <td className="num">{formatUsd(d.cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="card">
        <h2>Decisions taken</h2>
        <ul className="inline-list">
          {Object.keys(DECISIONS).map((decision) => (
            <li key={decision}>
              {decisionLabel(decision)}: <strong>{o.decisions?.[decision] || 0}</strong>
            </li>
          ))}
        </ul>
      </section>

      {grafana && (
        <p>
          <a href={grafana} target="_blank" rel="noopener noreferrer">
            The server's Grafana dashboards ↗
          </a>
        </p>
      )}
    </>
  );
}
