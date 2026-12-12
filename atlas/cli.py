"""Atlas's command line.

    .venv/bin/python -m atlas investigate --symptom "checkout is slow since 14:20" --minutes 60
    .venv/bin/python -m atlas investigate --alert alert.json
    .venv/bin/python -m atlas show 12
    .venv/bin/python -m atlas list

(From the repo root. `alias atlas=".venv/bin/python -m atlas"` makes it `atlas investigate ...`.)

investigate: runs the Database Investigator (atlas/agents/investigator.py) with the
tools reached through Atlas's MCP server, stores every step in the Atlas store
(locally the Neon branch dev), and writes a Markdown report to atlas/reports/.
Budgets come from the settings; --max-* override them for one run.
By default the TEAM investigates (Commander, specialists, auditor, scribe: atlas/agents/team.py);
--single runs the Phase 6 investigator alone (the Phase 9 baseline).
Exit codes: 0 diagnosed (and, for the team, approved by the auditor), 1 incomplete or
unreviewed, 2 a configuration problem or a failed investigation.
"""

from __future__ import annotations

from atlas.common import pg  # Postgres over IPv4 (Container Apps has no IPv6 outbound)
import argparse
import json
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from atlas.common.settings import SettingsError, load_settings

ATLAS_DIR = Path(__file__).resolve().parent
REPORTS_DIR = ATLAS_DIR / "reports"


def _utc(text: str, name: str) -> datetime:
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise SystemExit(f"{name}: '{text}' isn't an ISO 8601 time (e.g. 2026-12-04T14:20:00Z)")
    if value.tzinfo is None:
        raise SystemExit(f"{name}: give a time zone (UTC: end it with Z)")
    return value.astimezone(timezone.utc)


def build_incident(args, settings, now: datetime | None = None):
    from atlas.agents.investigator import Incident, incident_from_alert
    now = now or datetime.now(timezone.utc)
    if args.alert:
        payload = json.loads(Path(args.alert).read_text(encoding="utf-8"))
        return incident_from_alert(payload, settings.environment, now=now)
    until = _utc(args.until, "--until") if args.until else now
    since = _utc(args.since, "--since") if args.since else until - timedelta(minutes=args.minutes)
    if since >= until:
        raise SystemExit("--since must be before --until")
    return Incident(args.symptom, since, until, environment=settings.environment,
                    routine=bool(getattr(args, "routine", False)))


def with_budget_overrides(settings, args):
    changes = {}
    if args.max_tool_calls:
        changes["max_tool_calls"] = args.max_tool_calls
    if args.max_tokens:
        changes["max_tokens"] = args.max_tokens
    if args.max_cost:
        try:
            changes["max_cost_usd"] = Decimal(args.max_cost)
        except InvalidOperation:
            raise SystemExit(f"--max-cost: '{args.max_cost}' isn't a number")
    return replace(settings, **changes) if changes else settings


def write_report(text: str, name: str, reports_dir: Path) -> Path:
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"{name}.md"
    path.write_text(text, encoding="utf-8")
    return path


def cmd_investigate(args, settings, model=None, gateway=None, conn=None, reports_dir=REPORTS_DIR) -> int:
    from atlas.agents.investigator import investigate
    from atlas.agents.report import render
    from atlas.agents.team import budget_for, investigate_team
    settings = with_budget_overrides(settings, args)
    if getattr(args, "routine", False) and args.single:
        raise SystemExit("--routine is the team's routine-check budget: not with --single")
    incident = build_incident(args, settings)
    if model is None:
        from atlas.agents.model import model_client
        model = model_client(settings)
    own_gateway = gateway is None
    if own_gateway:
        from atlas.agents.gateway import InProcessGateway, McpGateway
        gateway = InProcessGateway(settings) if args.in_process else McpGateway()
    own_conn = conn is None and not args.no_store
    if own_conn:
        import psycopg
        conn = pg.connect(settings.store_url(), connect_timeout=15)
    try:
        team_budget = budget_for(settings, incident.routine)
        if args.single:
            budget = f"{settings.max_tool_calls} calls, {settings.max_tokens} tokens, ${settings.max_cost_usd}"
        else:
            budget = (f"{team_budget.max_tool_calls} calls, {team_budget.max_tokens} tokens, "
                      f"${team_budget.max_cost} for the team"
                      + (", ROUTINE CHECK (at most 2 specialist questions)" if incident.routine else ""))
        print(f"Investigating ({settings.environment}, {'single investigator' if args.single else 'team'}): "
              f"{incident.symptom}\nWindow {incident.window_start:%Y-%m-%d %H:%M} to {incident.window_end:%H:%M} UTC; "
              f"budget {budget}.", flush=True)
        run = investigate if args.single else investigate_team
        result = run(incident, settings, model, gateway, conn=conn)
    finally:
        if own_gateway:
            gateway.close()
        if own_conn:
            conn.close()

    meta = {"investigation_id": result.investigation_id, "symptom": incident.symptom,
            "environment": incident.environment, "window_start": incident.window_start,
            "window_end": incident.window_end, "status": result.status, "stop_reason": result.stop_reason,
            "model_deployment": model.deployment, "model_id": settings.model_id,
            "prompt_version": result.prompt_version, "tool_calls": result.tool_calls, "tokens": result.tokens,
            "cost_usd": result.cost_usd,
            "max_tool_calls": settings.max_tool_calls if args.single else team_budget.max_tool_calls,
            "max_tokens": settings.max_tokens if args.single else team_budget.max_tokens,
            "max_cost_usd": settings.max_cost_usd if args.single else team_budget.max_cost,
            "budget_profile": "routine" if incident.routine else "full",
            "cache_read_tokens": sum(s.cache_read_tokens or 0 for s in result.steps),
            "cache_creation_tokens": sum(s.cache_creation_tokens or 0 for s in result.steps)}
    name = str(result.investigation_id) if result.investigation_id else \
        "unstored-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = write_report(render(meta, result.diagnosis, result.steps), name, reports_dir)

    d = result.diagnosis or {}
    print(f"\n{result.status.upper()} ({result.stop_reason}), confidence {d.get('confidence', '-')}: "
          f"{d.get('root_cause') or 'root cause not determined'}\n"
          f"{result.tool_calls} tool calls, {result.tokens} tokens, ${result.cost_usd:.4f}"
          f"{'' if result.investigation_id else ' (not stored: --no-store)'}\nReport: {path}")
    return {"completed": 0, "unreviewed": 1, "incomplete": 1}.get(result.status, 2)


def cmd_show(args, settings, conn=None, reports_dir=REPORTS_DIR) -> int:
    from atlas.agents.report import render
    from atlas.common.store import store
    own = conn is None
    if own:
        import psycopg
        conn = pg.connect(settings.store_url(), connect_timeout=15)
    try:
        row = store.get_investigation(conn, args.investigation_id)
        if row is None:
            print(f"No investigation {args.investigation_id} in the store.")
            return 2
        steps = store.get_steps(conn, args.investigation_id)
    finally:
        if own:
            conn.close()
    text = render(row, row.get("diagnosis"), steps)
    path = write_report(text, str(args.investigation_id), reports_dir)
    print(text)
    print(f"\n(saved to {path})")
    return 0


def cmd_list(args, settings, conn=None) -> int:
    from atlas.common.store import store
    own = conn is None
    if own:
        import psycopg
        conn = pg.connect(settings.store_url(), connect_timeout=15)
    try:
        rows = store.list_investigations(conn, args.limit)
    finally:
        if own:
            conn.close()
    if not rows:
        print("No investigations yet.")
        return 0
    print(f"{'id':>5}  {'started (UTC)':16}  {'status':10}  {'cost':>8}  {'calls':>5}  {'conf':6}  symptom -> root cause")
    for r in rows:
        started = r["started_at"].strftime("%Y-%m-%d %H:%M") if r.get("started_at") else "-"
        cause = (r.get("root_cause") or "-")[:60]
        print(f"{r['investigation_id']:>5}  {started:16}  {r['status']:10}  ${Decimal(r['cost_usd'] or 0):>7.4f}  "
              f"{r['tool_calls']:>5}  {(r.get('confidence') or '-'):6}  {r['symptom'][:50]} -> {cause}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="atlas", description="Atlas: investigate SQL Server problems (read-only)")
    sub = p.add_subparsers(dest="command", required=True)

    inv = sub.add_parser("investigate", help="investigate a symptom or an alert")
    what = inv.add_mutually_exclusive_group(required=True)
    what.add_argument("--symptom", help='what is wrong, in plain words, e.g. "checkout is slow since 14:20"')
    what.add_argument("--alert", help="an Azure Monitor alert (common alert schema), as a JSON file")
    inv.add_argument("--since", help="window start, ISO 8601 UTC (default: --minutes before --until)")
    inv.add_argument("--until", help="window end, ISO 8601 UTC (default: now)")
    inv.add_argument("--minutes", type=int, default=60, help="window length when --since isn't given (default 60)")
    inv.add_argument("--max-tool-calls", type=int, help="override ATLAS_MAX_TOOL_CALLS for this run")
    inv.add_argument("--max-tokens", type=int, help="override ATLAS_MAX_TOKENS for this run")
    inv.add_argument("--max-cost", help="override ATLAS_MAX_COST_USD for this run, in dollars")
    inv.add_argument("--no-store", action="store_true", help="don't write to the Atlas store (report file only)")
    inv.add_argument("--routine", action="store_true",
                     help="the routine-check budget ($0.50, 30 calls, at most 2 specialist questions); team only. "
                          "Off by default: game days and the evaluation keep the full budget")
    inv.add_argument("--single", action="store_true",
                     help="run the single investigator (Phase 6) instead of the team: the Phase 9 baseline")
    inv.add_argument("--in-process", action="store_true",
                     help="call the tools directly instead of through the MCP server (debugging)")

    show = sub.add_parser("show", help="show a stored investigation (and save its report)")
    show.add_argument("investigation_id", type=int)

    lst = sub.add_parser("list", help="list recent investigations")
    lst.add_argument("--limit", type=int, default=20)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        settings = load_settings()
        if args.command == "investigate":
            return cmd_investigate(args, settings)
        if args.command == "show":
            return cmd_show(args, settings)
        return cmd_list(args, settings)
    except SettingsError as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 2
