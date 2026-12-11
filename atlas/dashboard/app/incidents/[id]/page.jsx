// app/incidents/[id]/page.jsx: one incident, as a person checks Atlas's reasoning (Phase 8, A3),
// in the owner's report design (2026-12-10): a header, five tabs (?tab=: diagnosis, evidence,
// agent steps, decisions, Ask Atlas) and a sidebar (summary, timeline, agent usage).
//
// Everything shown comes from the store: the diagnosis and its evidence (with the steps they cite),
// the steps, the decisions, the recorded times. Nothing is typed in or inferred here; what the store
// doesn't hold isn't shown. Everything Atlas or a tool wrote is rendered as TEXT, never as HTML (A6).
// Polls while Atlas is still working on the incident.

import Link from "next/link";
import { notFound } from "next/navigation";
import AutoRefresh from "../../../components/AutoRefresh";
import AskPanel from "../../../components/AskPanel";
import DecisionPanel from "../../../components/DecisionPanel";
import {
  ArrowLeftIcon,
  ArrowRightIcon,
  BranchIcon,
  CalendarIcon,
  ChevronDownIcon,
  ClipboardCheckIcon,
  ClockIcon,
  DatabaseIcon,
  FileSearchIcon,
  InfoIcon,
  PulseIcon,
  ShieldIcon,
  SparkleIcon,
  TriangleAlertIcon,
  WorkflowIcon,
} from "../../../components/Icons";
import StatusBadge from "../../../components/StatusBadge";
import { atlas, messageOf } from "../../../lib/atlas";
import { evidenceWithSteps, isDataCall } from "../../../lib/diagnosis";
import { decisionLabel, formatUsd, formatUtc } from "../../../lib/format";
import { SOURCES, titleOf } from "../../../lib/incidents";
import { requireUser } from "../../../lib/session";
import { buildTimeline, TABS, tabOf } from "../../../lib/timeline";
import { recordDecision } from "../../actions";

export const dynamic = "force-dynamic";

export async function generateMetadata({ params }) {
  const { id } = await params;
  return { title: `Incident ${id}` };
}

const TAB_ICONS = { diagnosis: PulseIcon, evidence: FileSearchIcon, steps: WorkflowIcon, decisions: ClipboardCheckIcon, ask: SparkleIcon };
const SUGGESTIONS = ["What caused this incident?", "What evidence supports the root cause?", "What did the auditor object to?"];

function Box({ icon: Icon, title, extra, children, id }) {
  return (
    <section className="box" id={id}>
      <div className="boxtitle">
        <Icon size={22} />
        <h2>{title}</h2>
        {extra}
      </div>
      {children}
    </section>
  );
}

function List({ items, ordered = false }) {
  if (!items?.length) return <p className="muted">None recorded.</p>;
  const Tag = ordered ? "ol" : "ul";
  return (
    <Tag>
      {items.map((item, i) => (
        <li key={i}>{item}</li>
      ))}
    </Tag>
  );
}

const hhmm = (value) => (value ? new Date(value).toISOString().slice(11, 16) : "–");
const day = (value) =>
  value ? new Date(value).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" }) : "–";

export default async function IncidentPage({ params, searchParams }) {
  await requireUser();
  const { id } = await params;
  if (!/^\d+$/.test(id)) notFound();
  const tab = tabOf((await searchParams)?.tab);

  let incident;
  try {
    incident = await atlas.incident(id);
  } catch (error) {
    if (error.status === 404) notFound();
    return <p className="notice notice-error">{messageOf(error)}</p>;
  }
  const latest = incident.investigations?.[0] || null;
  let investigation = null;
  let steps = [];
  if (latest) {
    try {
      const data = await atlas.investigation(latest.investigation_id);
      investigation = data.investigation;
      steps = data.steps || [];
    } catch (error) {
      return <p className="notice notice-error">{messageOf(error)}</p>;
    }
  }
  const working = ["queued", "investigating"].includes(incident.shown_status);
  const d = investigation?.diagnosis || {};
  const fix = d.recommended_fix || {};
  const review = d.review || null;
  const evidence = evidenceWithSteps(d, steps);
  const timeline = buildTimeline(incident);
  const latestDecision = incident.decisions?.[0] || null;
  const tokens = (investigation?.input_tokens || 0) + (investigation?.output_tokens || 0);
  const affected = Object.entries(d.affected || {}).filter(([, v]) => (Array.isArray(v) ? v.length : v));
  const counts = { evidence: evidence.length, steps: steps.length };
  const href = (t) => (t === "diagnosis" ? `/incidents/${id}` : `/incidents/${id}?tab=${t}`);

  return (
    <div className="report">
      <div className="crumb">
        <Link href="/">
          <ArrowLeftIcon size={18} />
          Incidents
        </Link>
        <span aria-hidden="true">/</span> Incident #{incident.incident_id}
      </div>

      <header className="report-head">
        <div>
          <div className="headline">
            <h1>{titleOf(incident)}</h1>
            <StatusBadge status={incident.shown_status} />
          </div>
          <div className="meta">
            <span>
              <CalendarIcon size={18} />
              {day(incident.created_at)}
            </span>
            <span>
              <ClockIcon size={18} />
              {hhmm(incident.window_start)} – {hhmm(incident.window_end)} UTC
            </span>
            <span>
              <DatabaseIcon size={18} />
              {incident.environment === "prod" ? "Production" : "Local"} · {SOURCES[incident.source] || incident.source}
            </span>
          </div>
        </div>
        <Link href={href("decisions")} className="btn btn-primary">
          <ClipboardCheckIcon size={20} />
          Review decision
        </Link>
      </header>

      {working && <AutoRefresh seconds={5} />}
      {investigation?.status === "unreviewed" && (
        <p className="notice notice-warn">
          <strong>Unreviewed:</strong> the auditor did not approve this diagnosis (see Review). Treat it as a proposal.
        </p>
      )}
      {investigation && !["completed", "unreviewed", "running"].includes(investigation.status) && (
        <p className="notice notice-warn">
          <strong>Incomplete</strong> ({investigation.stop_reason}): this is what was found before the investigation stopped.
        </p>
      )}

      <nav className="sections" aria-label="Incident sections">
        {TABS.map(({ key, label }) => {
          const Icon = TAB_ICONS[key];
          return (
            <Link key={key} href={href(key)} aria-current={tab === key ? "page" : undefined} scroll={false}>
              <Icon size={18} />
              {label}
              {counts[key] !== undefined && <b>{counts[key]}</b>}
            </Link>
          );
        })}
      </nav>

      {tab === "ask" ? (
        <AskPanel
          incidentId={incident.incident_id}
          investigationId={latest?.investigation_id ?? null}
          stepsIndex={Object.fromEntries(steps.map((s) => [s.seq, { tool: s.tool_name, agent: s.agent, kind: s.kind }]))}
          fix={fix.action ? { action: fix.action } : null}
          snapshotTime={investigation?.finished_at || investigation?.started_at || null}
          suggestions={SUGGESTIONS}
        />
      ) : (
      <div className="columns">
        <div className="stack">
          {!investigation && tab !== "decisions" && (
            <Box icon={InfoIcon} title="No investigation yet">
              <p>Atlas's next job run will pick this incident up (weekdays, every 15 minutes, 13:00–22:45 UTC).</p>
            </Box>
          )}

          {investigation && tab === "diagnosis" && (
            <>
              {d.prose?.narrative && (
                <Box icon={InfoIcon} title="Summary">
                  <p className="prose">{d.prose.narrative}</p>
                  <small>Written by Atlas's scribe; the evidence is shown from the record.</small>
                </Box>
              )}
              <Box
                icon={BranchIcon}
                title="Root cause"
                extra={d.confidence ? <span className={`pill pill-${d.confidence}`}>{d.confidence} confidence</span> : null}
              >
                <h3>{d.root_cause || "Not determined"}</h3>
                <p className="prose">{d.summary || "(no diagnosis)"}</p>
                {affected.length > 0 && (
                  <div className="affected">
                    {affected.map(([key, value]) => (
                      <div key={key}>
                        <span>{key.replaceAll("_", " ")}</span>
                        <b>{Array.isArray(value) ? value.join(", ") : String(value)}</b>
                      </div>
                    ))}
                  </div>
                )}
              </Box>
              <Box
                icon={ShieldIcon}
                title="Recommended fix"
                extra={fix.urgency ? <span className="pill pill-urgency">Urgency: {fix.urgency}</span> : null}
              >
                <p className="muted small">For a person to review and apply. Atlas never applies it.</p>
                <p className="prose">{fix.action || "–"}</p>
                {fix.commands && (
                  <details>
                    <summary>
                      View the commands <ChevronDownIcon size={18} />
                    </summary>
                    <pre className="code">{fix.commands}</pre>
                  </details>
                )}
                {fix.risk && (
                  <div className="warn">
                    <TriangleAlertIcon size={20} />
                    <span>
                      <strong>Risk:</strong> {fix.risk}
                    </span>
                  </div>
                )}
              </Box>
              <Box icon={ClipboardCheckIcon} title="Verify the fix">
                <List items={d.verify_fix} ordered />
              </Box>
              <Box icon={InfoIcon} title="Open questions">
                <List items={d.open_questions} />
              </Box>
              {d.hypotheses_ruled_out?.length > 0 && (
                <Box icon={FileSearchIcon} title="Ruled out">
                  <ul>
                    {d.hypotheses_ruled_out.map((h, i) => (
                      <li key={i}>
                        <strong>{h.hypothesis}</strong>: {h.why}
                      </li>
                    ))}
                  </ul>
                </Box>
              )}
              {review && (
                <Box
                  icon={ShieldIcon}
                  title="The auditor's review"
                  extra={<span className={review.approved ? "pill pill-high" : "pill pill-urgency"}>{review.approved ? "Approved" : "Not approved"}</span>}
                >
                  <p>
                    After {review.rounds || 0} review(s).{review.note ? ` ${review.note}` : ""}
                  </p>
                  <ol>
                    {(review.reviews || []).map((r, i) => (
                      <li key={i}>
                        <strong>{(r.verdict || "?").replaceAll("_", " ")}</strong>: {r.summary}
                        {r.objections?.length > 0 && (
                          <ul>
                            {r.objections.map((o, j) => (
                              <li key={j}>
                                <em>{(o.about || "").replaceAll("_", " ")}</em>: {o.issue} <strong>To fix:</strong> {o.to_fix}
                              </li>
                            ))}
                          </ul>
                        )}
                      </li>
                    ))}
                  </ol>
                </Box>
              )}
            </>
          )}

          {investigation && tab === "evidence" && (
            <Box icon={FileSearchIcon} title="Evidence">
              <p>
                {evidence.length} finding{evidence.length === 1 ? "" : "s"} from investigation {investigation.investigation_id} ·{" "}
                {formatUtc(investigation.finished_at || investigation.started_at)}
              </p>
              {evidence.map((item) => (
                <details key={item.n} open={item.n === 1}>
                  <summary>
                    #{item.n} · {item.finding}
                    <ChevronDownIcon size={18} />
                  </summary>
                  {item.supports && <p className="muted small">Supports: {item.supports}</p>}
                  {item.step ? (
                    <>
                      <p className="muted small">
                        {item.step.tool} by {item.step.agent?.replaceAll("_", " ")} at {formatUtc(item.step.startedAt)} · arguments{" "}
                        {JSON.stringify(item.step.input)}
                      </p>
                      <pre className="code">
                        {item.step.excerpt}
                        {item.step.cut ? "\n… (cut)" : ""}
                      </pre>
                      <Link className="link" href={`${href("steps")}#step-${item.step.seq}`}>
                        Step {item.step.seq} · {item.step.tool} →
                      </Link>
                    </>
                  ) : (
                    <p className="muted small">The cited tool call isn't in the steps.</p>
                  )}
                </details>
              ))}
            </Box>
          )}

          {investigation && tab === "steps" && (
            <Box icon={WorkflowIcon} title="Agent steps">
              <p>
                {investigation.mode === "team" ? "The team" : "Single investigator"} · prompt {investigation.prompt_version} ·{" "}
                {formatUtc(investigation.started_at)}
              </p>
              <ol className="trace">
                {steps.map((step) => {
                  const stepTokens = (step.input_tokens || 0) + (step.output_tokens || 0);
                  return (
                    <li key={step.seq} id={`step-${step.seq}`}>
                      <b>{step.seq}</b>
                      <div>
                        {step.kind === "model_turn" ? "Model" : step.tool_name}
                        <small>
                          {(step.agent || "investigator").replaceAll("_", " ")}
                          {stepTokens ? ` · ${stepTokens.toLocaleString("en-US")} tokens` : ""}
                          {step.cost_usd ? ` · ${formatUsd(step.cost_usd, 4)}` : ""}
                        </small>
                        {step.error && <small className="error-line">{step.error.slice(0, 200)}</small>}
                      </div>
                      <span>{step.duration_ms === null || step.duration_ms === undefined ? "—" : `${step.duration_ms} ms`}</span>
                    </li>
                  );
                })}
              </ol>
            </Box>
          )}

          {tab === "decisions" && (
            <>
              <DecisionPanel incidentId={incident.incident_id} investigationId={latest?.investigation_id ?? null} action={recordDecision} />
              <Box icon={ClockIcon} title="Decision history">
                {incident.decisions?.length ? (
                  incident.decisions.map((x) => (
                    <div className="item" key={x.decision_id}>
                      <b>{decisionLabel(x.decision)}</b> · {x.decided_by} · {formatUtc(x.decided_at)}
                      {x.note ? <p className="prose">{x.note}</p> : null}
                    </div>
                  ))
                ) : (
                  <p>No decisions recorded.</p>
                )}
              </Box>
            </>
          )}

        </div>

        <aside className="stack">
          <Box icon={PulseIcon} title="Incident summary">
            {[
              ["Decision", latestDecision ? decisionLabel(latestDecision.decision) : "Pending"],
              ["Type", SOURCES[incident.source] || incident.source],
              incident.alert_rule ? ["Alert", `${incident.alert_rule} (${incident.severity || "?"})`] : null,
              ["Confidence", d.confidence || "–"],
              ["Investigation cost", investigation ? formatUsd(investigation.cost_usd, 4) : "–"],
            ]
              .filter(Boolean)
              .map(([label, value]) => (
                <div className="pair" key={label}>
                  {label}
                  <b>{value}</b>
                </div>
              ))}
            {investigation && (
              <Link className="more" href={href(tab === "evidence" ? "diagnosis" : "evidence")} scroll={false}>
                {tab === "evidence" ? "Back to diagnosis" : "View evidence"}
                <ArrowRightIcon size={18} />
              </Link>
            )}
          </Box>

          <Box icon={ClockIcon} title="Timeline" extra={<small>UTC</small>}>
            {timeline.map((event, i) => (
              <div className="event" key={i}>
                <small>
                  {day(event.time)} {hhmm(event.time)}
                </small>
                <b>{event.title}</b>
                {event.detail ? <p>{event.detail}</p> : null}
              </div>
            ))}
          </Box>

          {investigation && (
            <Box icon={WorkflowIcon} title="Agent usage">
              <p>
                {steps.filter(isDataCall).length} investigative tool calls · {tokens.toLocaleString("en-US")} tokens
              </p>
              <progress
                value={Number(investigation.cost_usd) || 0}
                max={Number(investigation.max_cost_usd) || 1}
                aria-label="Budget used"
              />
              <small>
                {formatUsd(investigation.cost_usd, 4)} of {formatUsd(investigation.max_cost_usd)} budget
              </small>
            </Box>
          )}
        </aside>
      </div>
      )}
    </div>
  );
}
