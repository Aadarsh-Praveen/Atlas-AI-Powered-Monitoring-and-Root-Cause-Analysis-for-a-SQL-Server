"""atlas-api (Phase 7, A4 and A6; Phase 8, A5): alerts in, investigations and decisions out.

    POST /alerts                          Azure Monitor's webhook: check the caller, parse, deduplicate, queue
    GET  /health                          the process is up (no database: probes mustn't keep Neon awake)

  read token (ATLAS_READ_TOKEN):
    GET  /incidents                       recent incidents: shown status, latest decision; ?status= &since= &until= &limit=
    GET  /incidents/{id}                  one incident: its investigations, decisions, alerts
    GET  /overview                        the overview page's numbers; ?days= (default 30)
    GET  /investigations                  recent investigations
    GET  /investigations/{id}             one investigation, its diagnosis and steps
    GET  /investigations/{id}/report      its Markdown report, as `atlas show` writes it
    GET  /chat/{conversation_id}          a conversation with the Assistant

  write token (ATLAS_WRITE_TOKEN) + X-Atlas-User (the dashboard's signed-in person):
    POST /incidents/{id}/decisions        record a person's decision (a record, never an action)
    POST /investigate                     "Investigate now": queue a manual incident (ATLAS_MANUAL_PER_DAY)
    POST /chat                            ask the Assistant (answers in the same request, Phase 8 decision 1)

It never investigates: alerts and "Investigate now" only queue; atlas-worker runs the queue. The
only model it calls is the Assistant's (stored data and knowledge only, no live tools).
Run (from the repo root):  .venv/bin/uvicorn --factory atlas.api.app:create_app --port 8001

Status codes matter to Azure Monitor: it retries a webhook on 408, 429, 503 and 504, and
after failed retries stops calling for 15 minutes. So a store outage answers 503 (retry:
deduplication makes a retry harmless); a bad caller or body answers 401/400 (no retry).
"""

from __future__ import annotations

from atlas.common import pg  # Postgres over IPv4 (Container Apps has no IPv6 outbound)
import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from atlas.api import alerts, auth

log = logging.getLogger("atlas.api")

MAX_BODY_BYTES = 1_000_000          # the common schema caps an alert at 256 KB; leave room, refuse junk
MAX_LIMIT = 200
MIN_MESSAGE_BUDGET = Decimal("0.02")    # below this, a conversation can't afford one more answer
MAX_MANUAL_WINDOW = timedelta(hours=24)
JOB_WAIT = "It waits for the next weekday job run (every 15 minutes, 13:00–22:45 UTC)."


class ConversationSpent(Exception):
    """The conversation's budget can't pay for another answer."""


# ---------------------------------------------------------------------------
# Request bodies (FastAPI checks them: a wrong shape is a 422 with the reason)
# ---------------------------------------------------------------------------
class DecisionBody(BaseModel):
    decision: str
    note: str | None = Field(default=None, max_length=2000)
    investigation_id: int | None = None


class InvestigateBody(BaseModel):
    symptom: str = Field(min_length=3, max_length=500)
    minutes: int | None = Field(default=None, ge=5, le=1440)     # the last N minutes (default 60)
    since: datetime | None = None                                # or an explicit window (UTC)
    until: datetime | None = None
    # The routine-check budget ($0.50, 30 calls, at most 2 specialist questions): ONLY when asked for.
    # The dashboard's "Investigate now" doesn't send it (full budget); nor do game days or the evaluation.
    routine: bool = False


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: int | None = None
    incident_id: int | None = None                               # a new conversation about this incident


# ---------------------------------------------------------------------------
# The store (and, for the chat, the model)
# ---------------------------------------------------------------------------
class StoreBackend:
    """The Atlas store, one short connection per request (a request is rare: an alert, a dashboard poll)."""

    def __init__(self, settings):
        self.settings = settings
        self._model = self._gateway = None

    def _connect(self):
        import psycopg
        return pg.connect(self.settings.store_url(), connect_timeout=15)

    # ---- alerts ----
    def receive(self, alert: alerts.Alert, wakes: bool) -> tuple[str, int | None]:
        from atlas.api import queue
        with self._connect() as conn:
            return queue.receive(conn, alert, self.settings.environment, wakes)

    # ---- reads ----
    def incidents(self, limit: int, status=None, since=None, until=None) -> list[dict]:
        from atlas.common.store import dashboard
        with self._connect() as conn:
            return dashboard.list_incidents(conn, limit, status, since, until)

    def incident(self, incident_id: int) -> dict | None:
        from atlas.common.store import dashboard
        with self._connect() as conn:
            return dashboard.get_incident(conn, incident_id)

    def overview(self, since: datetime) -> dict:
        from atlas.common.store import dashboard
        with self._connect() as conn:
            return dashboard.overview(conn, self.settings.environment, since)

    def investigations(self, limit: int) -> list[dict]:
        from atlas.common.store import store
        with self._connect() as conn:
            return store.list_investigations(conn, limit)

    def investigation(self, investigation_id: int) -> tuple[dict | None, list[dict]]:
        from atlas.common.store import store
        with self._connect() as conn:
            row = store.get_investigation(conn, investigation_id)
            return row, (store.get_steps(conn, investigation_id) if row else [])

    def conversation(self, conversation_id: int) -> dict | None:
        from atlas.common.store import dashboard
        with self._connect() as conn:
            return dashboard.get_conversation(conn, conversation_id)

    # ---- writes ----
    def decide(self, incident_id: int, body: DecisionBody, user: str) -> dict:
        from atlas.common.store import dashboard
        with self._connect() as conn:
            return dashboard.add_decision(conn, incident_id=incident_id, decision=body.decision, decided_by=user,
                                          note=body.note, investigation_id=body.investigation_id)

    def queue_manual(self, symptom: str, since: datetime, until: datetime, user: str, routine: bool = False) -> int:
        from atlas.api import queue
        with self._connect() as conn:
            return queue.queue_manual(conn, environment=self.settings.environment, symptom=symptom,
                                      window_start=since, window_end=until, requested_by=user,
                                      per_day=self.settings.manual_per_day,
                                      budget_profile="routine" if routine else "full")

    def chat(self, body: ChatBody, user: str) -> dict:
        from atlas.agents import assistant
        from atlas.common.store import dashboard, store
        s = self.settings
        with self._connect() as conn:
            if body.conversation_id is None:
                conversation_id = dashboard.start_conversation(
                    conn, environment=s.environment, incident_id=body.incident_id, started_by=user,
                    max_cost_usd=s.chat_conversation_max_cost_usd)
            else:
                conversation_id = body.conversation_id
            conversation = dashboard.get_conversation(conn, conversation_id)
            if conversation is None or conversation["environment"] != s.environment:
                raise LookupError(f"no conversation {conversation_id}")
            if body.incident_id is not None and body.incident_id != conversation["incident_id"]:
                raise ValueError(f"conversation {conversation_id} isn't about incident {body.incident_id}")
            left = conversation["max_cost_usd"] - conversation["spent_usd"]
            if left < MIN_MESSAGE_BUDGET:
                raise ConversationSpent(f"this conversation has spent its ${conversation['max_cost_usd']}; "
                                        "start a new one")

            class Records:                       # the store, as the Assistant reads it, on this connection
                investigation = staticmethod(lambda i: store.get_investigation(conn, i))
                steps = staticmethod(lambda i: store.get_steps(conn, i))
                incident = staticmethod(lambda i: dashboard.get_incident(conn, i))

            outcome = assistant.answer_question(
                body.message, scope=assistant.Scope(s.environment, conversation["incident_id"]),
                history=conversation["turns"], records=Records, settings=s, model=self._chat_model(),
                gateway=self._chat_gateway(), budget=min(s.chat_message_max_cost_usd, left))
            conn.rollback()                      # end the reads' transaction before writing the turn
            seq = dashboard.add_turn(
                conn, conversation_id, asked_by=user, question=body.message, status=outcome.status,
                answer=outcome.answer, message=outcome.message, prompt_version=outcome.prompt_version,
                tool_calls=outcome.tool_calls, input_tokens=outcome.input_tokens,
                output_tokens=outcome.output_tokens, cost_usd=outcome.cost_usd, duration_ms=outcome.duration_ms,
                steps=outcome.steps)
            return {"conversation_id": conversation_id,
                    "turn": {"seq": seq, "question": body.message, "status": outcome.status,
                             "answer": outcome.answer, "message": outcome.message, "cost_usd": outcome.cost_usd,
                             "duration_ms": outcome.duration_ms, "tool_calls": outcome.tool_calls},
                    "spent_usd": conversation["spent_usd"] + outcome.cost_usd,
                    "max_cost_usd": conversation["max_cost_usd"]}

    def _chat_model(self):
        if self._model is None:                  # created once per process, on the first chat message
            from atlas.agents.assistant import TURN_ALLOWANCE
            from atlas.agents.model import model_client
            self._model = model_client(self.settings, timeout=TURN_ALLOWANCE, max_retries=0)
        return self._model

    def _chat_gateway(self):
        if self._gateway is None:                # knowledge and memory tools only are offered to the Assistant
            from atlas.agents.gateway import InProcessGateway
            self._gateway = InProcessGateway(self.settings)
        return self._gateway


def _store_unavailable(error: Exception) -> bool:
    """A connection-level failure (worth Azure Monitor's retry), not a bug."""
    try:
        import psycopg
    except ImportError:
        return False
    return isinstance(error, psycopg.OperationalError)


def _utc(text: str | None, name: str) -> datetime | None:
    if not text:
        return None
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, f"{name} must be an ISO 8601 time, e.g. 2026-12-10T14:00:00Z")
    if value.tzinfo is None:
        raise HTTPException(400, f"{name} needs a time zone (UTC: end it with Z)")
    return value.astimezone(timezone.utc)


def manual_window(body: InvestigateBody, now: datetime) -> tuple[datetime, datetime]:
    """The window to investigate: --minutes before now (default 60), or since/until (UTC, at most
    24 hours, not in the future)."""
    if body.since is None and body.until is None:
        return now - timedelta(minutes=body.minutes or 60), now
    if body.minutes is not None:
        raise HTTPException(400, "give minutes, or since and until, not both")
    if body.since is None or body.until is None or body.since.tzinfo is None or body.until.tzinfo is None:
        raise HTTPException(400, "since and until both, with a time zone (UTC: end with Z)")
    since, until = body.since.astimezone(timezone.utc), body.until.astimezone(timezone.utc)
    if since >= until:
        raise HTTPException(400, "since must be before until")
    if until > now + timedelta(minutes=5):
        raise HTTPException(400, "until is in the future")
    if until - since > MAX_MANUAL_WINDOW:
        raise HTTPException(400, "the window can be at most 24 hours")
    return since, until


def create_app(settings=None, backend=None, webhook_auth=None, clock=None) -> FastAPI:
    if settings is None:
        from atlas.common.settings import load_settings
        settings = load_settings()
    backend = backend or StoreBackend(settings)
    webhook_auth = webhook_auth or auth.WebhookAuth(settings)
    clock = clock or (lambda: datetime.now(timezone.utc))
    # No /docs or /openapi.json: nobody browses this API, and less surface is better.
    app = FastAPI(title="atlas-api", docs_url=None, redoc_url=None, openapi_url=None)

    def read_access(request: Request) -> None:
        try:
            auth.check_read_token(settings, request.headers.get("authorization"))
        except auth.NotConfigured as error:
            log.error("read API: %s", error)
            raise HTTPException(503, "the read API is not configured")
        except auth.Unauthorized:
            raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})

    def write_access(request: Request) -> str:
        """The signed-in person's name, as the dashboard sent it."""
        try:
            return auth.check_write_token(settings, request.headers.get("authorization"),
                                          request.headers.get(auth.USER_HEADER))
        except auth.NotConfigured as error:
            log.error("write API: %s", error)
            raise HTTPException(503, "the write endpoints are not configured")
        except auth.Unauthorized as error:
            log.warning("write refused: %s", error)
            raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})

    def limit_of(request: Request) -> int:
        try:
            return max(1, min(int(request.query_params.get("limit", 20)), MAX_LIMIT))
        except ValueError:
            raise HTTPException(400, "limit must be a whole number")

    @app.get("/health")
    def health():
        return {"status": "ok", "environment": settings.environment}

    # ---- the webhook ----
    @app.post("/alerts", status_code=202)
    async def receive_alert(request: Request):
        try:
            caller = webhook_auth.check(request.headers, request.query_params)
        except auth.NotConfigured as error:
            log.error("webhook: %s", error)
            raise HTTPException(500, "the webhook is not configured")   # 500: not retried, unlike 503
        except auth.Unauthorized as error:
            log.warning("webhook refused: %s", error)
            raise HTTPException(401, "unauthorized")

        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(413, "body too large")
        try:
            alert = alerts.parse(json.loads(body))
        except (ValueError, alerts.NotAnAlert) as error:                 # bad JSON, or not an alert
            raise HTTPException(400, str(error) if isinstance(error, alerts.NotAnAlert) else "body is not JSON")

        wakes = alerts.wakes_atlas(alert, settings.wake_rules, settings.wake_severities)
        try:
            action, incident_id = backend.receive(alert, wakes)
        except Exception as error:
            if _store_unavailable(error):
                log.error("webhook: the store is unavailable: %s", error)
                raise HTTPException(503, "store unavailable, retry")
            raise
        log.info("alert %s %s (%s, %s) -> %s, incident %s [%s]", alert.rule, alert.condition, alert.severity,
                 alert.alert_id, action, incident_id, caller.get("auth"))
        return {"action": action, "incident_id": incident_id}

    # ---- reads ----
    @app.get("/incidents")
    def incidents(request: Request):
        read_access(request)
        from atlas.common.store.dashboard import SHOWN_STATUSES
        q = request.query_params
        status = q.get("status") or None
        if status is not None and status not in SHOWN_STATUSES:
            raise HTTPException(400, f"status must be one of {', '.join(SHOWN_STATUSES)}")
        return backend.incidents(limit_of(request), status, _utc(q.get("since"), "since"),
                                 _utc(q.get("until"), "until"))

    @app.get("/incidents/{incident_id}")
    def incident(incident_id: int, request: Request):
        read_access(request)
        row = backend.incident(incident_id)
        if row is None:
            raise HTTPException(404, f"no incident {incident_id}")
        return row

    @app.get("/overview")
    def overview(request: Request):
        read_access(request)
        try:
            days = int(request.query_params.get("days", 30))
        except ValueError:
            raise HTTPException(400, "days must be a whole number")
        if not 1 <= days <= 365:
            raise HTTPException(400, "days must be between 1 and 365")
        return backend.overview(clock() - timedelta(days=days))

    @app.get("/investigations")
    def investigations(request: Request):
        read_access(request)
        return backend.investigations(limit_of(request))

    @app.get("/investigations/{investigation_id}")
    def investigation(investigation_id: int, request: Request):
        read_access(request)
        row, steps = backend.investigation(investigation_id)
        if row is None:
            raise HTTPException(404, f"no investigation {investigation_id}")
        return {"investigation": row, "steps": steps}

    @app.get("/investigations/{investigation_id}/report", response_class=PlainTextResponse)
    def report(investigation_id: int, request: Request):
        read_access(request)
        from atlas.agents.report import render
        row, steps = backend.investigation(investigation_id)
        if row is None:
            raise HTTPException(404, f"no investigation {investigation_id}")
        return PlainTextResponse(render(row, row.get("diagnosis"), steps), media_type="text/markdown")

    @app.get("/chat/{conversation_id}")
    def conversation(conversation_id: int, request: Request):
        read_access(request)
        row = backend.conversation(conversation_id)
        if row is None or row.get("environment") != settings.environment:
            raise HTTPException(404, f"no conversation {conversation_id}")
        return row

    # ---- writes (the dashboard only) ----
    @app.post("/incidents/{incident_id}/decisions", status_code=201)
    def decide(incident_id: int, body: DecisionBody, request: Request):
        user = write_access(request)
        from atlas.common.store.dashboard import DecisionError
        try:
            row = backend.decide(incident_id, body, user)
        except LookupError as error:
            raise HTTPException(404, str(error))
        except DecisionError as error:
            raise HTTPException(400, str(error))
        log.info("decision on incident %s: %s by %s", incident_id, body.decision, user)
        return row

    @app.post("/investigate", status_code=202)
    def investigate_now(body: InvestigateBody, request: Request):
        user = write_access(request)
        from atlas.api.queue import ManualLimitReached
        since, until = manual_window(body, clock())
        try:
            incident_id = backend.queue_manual(body.symptom.strip(), since, until, user, routine=body.routine)
        except ManualLimitReached as error:
            raise HTTPException(429, str(error))
        log.info("manual investigation queued: incident %s by %s%s", incident_id, user,
                 " (routine check)" if body.routine else "")
        return {"incident_id": incident_id, "window_start": since, "window_end": until,
                "budget_profile": "routine" if body.routine else "full",
                "message": f"Queued as incident {incident_id}. {JOB_WAIT}"}

    @app.post("/chat")
    def chat(body: ChatBody, request: Request):
        user = write_access(request)
        try:
            return backend.chat(body, user)
        except LookupError as error:
            raise HTTPException(404, str(error))
        except ValueError as error:
            raise HTTPException(400, str(error))
        except ConversationSpent as error:
            raise HTTPException(409, str(error))

    return app
