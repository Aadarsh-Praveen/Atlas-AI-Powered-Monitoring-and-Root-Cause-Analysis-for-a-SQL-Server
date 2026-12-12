"""atlas-worker (Phase 7, A4): runs queued incidents, one at a time.

    .venv/bin/python -m atlas.api.worker --drain    hosted: a scheduled Container Apps Job
    .venv/bin/python -m atlas.api.worker            a long-running loop (local testing)
    (from the repo root)

--drain (decision 17, how it runs in Azure): requeue abandoned incidents, investigate until the
queue is empty, exit. The job's schedule (*/15 13-22 * * 1-5, UTC) is the polling window, so drain
mode doesn't check ATLAS_WORKER_DAYS/HOURS: a run you start by hand works at any hour. Runs never
overlap: each first takes a Postgres advisory lock and exits at once if another run holds it (a
run can last up to the job's 30-minute timeout, longer than the 15 minutes between runs).

The loop: put back incidents a dead worker abandoned; then, until told to stop, claim the
oldest queued incident, let the team investigate it (atlas/agents/team.py, which records
everything in the store), and sleep ATLAS_WORKER_POLL_SECONDS when the queue is empty.

When it polls (decision 14): only in the VM's business hours (ATLAS_WORKER_DAYS and
ATLAS_WORKER_HOURS, UTC), and every 15 minutes by default. Each poll wakes the Neon store, which
stays up for its idle-suspend time afterwards; outside the window the worker doesn't touch the
store at all, so its compute can sleep. The trade-off: an alert waits up to one poll interval
before its investigation starts, and an alert outside the window (the API still queues it) waits
for the window to open. After an investigation the next queued incident is claimed at once.

Kill switch: ATLAS_WORKER_ENABLED=false, and the worker claims nothing (it keeps running,
so turning it back on is one setting, and the queue keeps its incidents meanwhile).

Shutdown (SIGTERM from Container Apps, Ctrl+C locally): no new incident is claimed; the
running investigation is allowed to finish. If the platform kills the process first, the
incident stays 'investigating' and the next worker start requeues it (requeue_stale).

The tools run IN PROCESS here (InProcessGateway), not through the MCP server as a child
process: the child wouldn't inherit the container's managed-identity variables. Same tools,
same read-only checks and audit (atlas/mcp/server.py's call_tool_sync).
"""

from __future__ import annotations

from atlas.common import pg  # Postgres over IPv4 (Container Apps has no IPv6 outbound)
import logging
import signal
import threading
from datetime import datetime, timedelta, timezone

from atlas.agents.investigator import Incident

log = logging.getLogger("atlas.worker")

# The advisory lock key that keeps drain runs from overlapping (any fixed number; one per store).
DRAIN_LOCK = 7_000_701


def in_window(now: datetime, days: tuple[int, ...], hours: tuple[int, int] | None) -> bool:
    """Whether the worker polls at `now` (UTC): one of `days`, within [start, end) minutes."""
    now = now.astimezone(timezone.utc)
    if now.weekday() not in days:
        return False
    if hours is None:
        return True
    minute = now.hour * 60 + now.minute
    return hours[0] <= minute < hours[1]


def incident_of(row: dict) -> Incident:
    """A claimed incidents row -> what the team investigates."""
    return Incident(row["symptom"], row["window_start"], row["window_end"], environment=row["environment"],
                    source=row.get("source") or ("alert" if row.get("alert_payload") is not None else "symptom"),
                    alert_payload=row.get("alert_payload"),
                    routine=row.get("budget_profile") == "routine")      # only what was explicitly asked for


class Worker:
    """connect: () -> a new store connection. investigate: (Incident, conn, incident_id) -> result.
    Both injectable, so tests run without Postgres or a model."""

    def __init__(self, settings, connect, investigate, stop: threading.Event | None = None, clock=None):
        self.settings = settings
        self.connect = connect
        self.investigate = investigate
        self.stop = stop or threading.Event()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.recovered = False                      # requeue_stale runs at the first poll IN the window

    def polling_now(self) -> bool:
        return in_window(self.clock(), self.settings.worker_days, self.settings.worker_hours)

    def recover(self) -> int:
        from atlas.api import queue
        with self.connect() as conn:
            requeued, given_up = queue.requeue_stale(conn, timedelta(minutes=self.settings.worker_stale_minutes))
        if requeued:
            log.warning("requeued %d incident(s) a stopped worker left behind", requeued)
        if given_up:
            log.error("gave up on %d incident(s): their runs were stopped %d times (marked incomplete)",
                      given_up, queue.MAX_ABANDONED)
        return requeued

    def drain(self) -> int:
        """One job run: investigate until the queue is empty. Returns how many were investigated."""
        if not self.settings.worker_enabled:
            log.warning("ATLAS_WORKER_ENABLED=false: the kill switch is on; this run does nothing")
            return 0
        with self.connect() as lock_conn:
            # A session-level lock: held until released or the connection closes (also if the process dies).
            if not lock_conn.execute("SELECT pg_try_advisory_lock(%s)", (DRAIN_LOCK,)).fetchone()[0]:
                log.info("another run is still draining the queue; this one exits")
                return 0
            lock_conn.commit()                      # end the transaction; the session keeps the lock
            try:
                self.recover()
                done = 0
                while not self.stop.is_set() and self.run_once() is not None:
                    done += 1
                log.info("queue drained: %d incident(s) investigated", done)
                return done
            finally:
                lock_conn.execute("SELECT pg_advisory_unlock(%s)", (DRAIN_LOCK,))
                lock_conn.commit()

    def run_once(self) -> int | None:
        """Claim and investigate one incident. Returns its id, or None if the queue was empty."""
        from atlas.api import queue
        from atlas.common.store import store
        with self.connect() as conn:
            row = queue.claim_next(conn)
            if row is None:
                return None
            incident_id = row["incident_id"]
            log.info("investigating incident %s: %s", incident_id, row["symptom"])
            try:
                result = self.investigate(incident_of(row), conn, incident_id)
                log.info("incident %s: %s (%s), $%s", incident_id, result.status, result.stop_reason,
                         result.cost_usd)
                if result.status == "failed":
                    # The cause, as the model service (or the store) gave it: never the request itself.
                    log.error("incident %s: investigation %s failed after %s tool call(s): %s", incident_id,
                              result.investigation_id, result.tool_calls, getattr(result, "error", None) or "(no detail)")
            except Exception:
                # The team records its own failures; this is for anything before it could (bad settings, ...).
                log.exception("incident %s: the investigation raised", incident_id)
                conn.rollback()
                store.set_incident_status(conn, incident_id, "incomplete")
                conn.commit()
            return incident_id

    def run(self) -> None:
        if not self.settings.worker_enabled:
            log.warning("ATLAS_WORKER_ENABLED=false: the kill switch is on; no investigation will start")
        log.info("polling every %ss on days %s, hours %s UTC", self.settings.worker_poll_seconds,
                 self.settings.worker_days, self.settings.worker_hours or "all day")
        was_polling = None
        while not self.stop.is_set():
            claimed = None
            polling = self.settings.worker_enabled and self.polling_now()
            if polling != was_polling and self.settings.worker_enabled:
                log.info("inside the polling window" if polling else "outside the polling window: the store can sleep")
                was_polling = polling
            if polling:
                try:
                    if not self.recovered:
                        self.recover()
                        self.recovered = True
                    claimed = self.run_once()
                except Exception:
                    log.exception("the queue couldn't be read; retrying after the poll interval")
            if claimed is None:
                self.stop.wait(self.settings.worker_poll_seconds)
        log.info("stopped")


def production_worker(settings) -> Worker:
    import psycopg

    from atlas.agents.gateway import InProcessGateway
    from atlas.agents.model import model_client
    from atlas.agents.team import investigate_team

    settings.require_model()
    model = model_client(settings)

    def investigate(incident, conn, incident_id):
        gateway = InProcessGateway(settings)
        try:
            return investigate_team(incident, settings, model, gateway, conn=conn, incident_id=incident_id)
        finally:
            gateway.close()

    return Worker(settings, lambda: pg.connect(settings.store_url(), connect_timeout=15), investigate)


def main(argv: list[str] | None = None) -> int:
    import argparse
    from atlas.common.settings import SettingsError, load_settings
    parser = argparse.ArgumentParser(prog="atlas.api.worker", description="Run queued Atlas investigations")
    parser.add_argument("--drain", action="store_true",
                        help="investigate until the queue is empty, then exit (the scheduled job)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = load_settings()
        worker = production_worker(settings)
    except SettingsError as error:
        log.error("%s", error)
        return 2

    def request_stop(signum, _frame):
        log.info("signal %s: finishing the current investigation, then stopping", signum)
        worker.stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    if args.drain:
        worker.drain()                              # an exception exits non-zero: the job run shows failed
    else:
        worker.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
