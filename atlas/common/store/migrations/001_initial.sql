-- atlas/common/store/migrations/001_initial.sql
-- The Atlas store (Neon Postgres, project atlas-store; branch dev locally,
-- production in production). Four tables, one per thing Atlas keeps:
--   incidents       what was wrong: a plain-words symptom or an alert, and when
--   investigations  one attempt to explain an incident: model, budgets, usage, cost, outcome
--   steps           every model turn and tool call of an investigation, in order
--   diagnoses       the structured answer, validated against the diagnosis schema (B4)
-- Applied by atlas/common/store/migrate.py, in one transaction, recorded in
-- schema_migrations. Never edit an applied migration: add 002_..., 003_...
--
-- Times are timestamptz (stored as UTC). Money is numeric, never float: the
-- $1.00 budget is compared exactly.

CREATE TABLE incidents (
    incident_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at     timestamptz NOT NULL DEFAULT now(),
    environment    text        NOT NULL CHECK (environment IN ('local', 'prod')),
    source         text        NOT NULL CHECK (source IN ('symptom', 'alert')),
    symptom        text        NOT NULL,        -- the words given, or the alert's rule name and description
    alert_payload  jsonb,                       -- Azure Monitor's common alert schema, when source = 'alert'
    window_start   timestamptz NOT NULL,        -- the time window to investigate
    window_end     timestamptz NOT NULL,
    status         text        NOT NULL DEFAULT 'open'
                   CHECK (status IN ('open', 'investigating', 'diagnosed', 'incomplete', 'closed')),
    CHECK (window_end > window_start),
    CHECK ((source = 'alert') = (alert_payload IS NOT NULL))
);

CREATE TABLE investigations (
    investigation_id bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    incident_id      bigint      NOT NULL REFERENCES incidents (incident_id),
    started_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz,
    model_provider   text        NOT NULL,      -- e.g. 'anthropic-foundry' (the model client module)
    model_deployment text        NOT NULL,      -- what was passed as `model`
    model_id         text        NOT NULL,      -- the model behind it (pricing)
    prompt_version   text        NOT NULL,      -- the prompt files' version (B4)
    max_tool_calls   integer     NOT NULL CHECK (max_tool_calls > 0),
    max_tokens       integer     NOT NULL CHECK (max_tokens > 0),
    max_cost_usd     numeric(10, 4) NOT NULL CHECK (max_cost_usd > 0),
    tool_calls       integer     NOT NULL DEFAULT 0,
    input_tokens     bigint      NOT NULL DEFAULT 0,
    output_tokens    bigint      NOT NULL DEFAULT 0,
    cost_usd         numeric(10, 4) NOT NULL DEFAULT 0,
    status           text        NOT NULL DEFAULT 'running'
                     CHECK (status IN ('running', 'completed', 'incomplete', 'failed')),
    -- Why it stopped: 'diagnosed', a budget ('budget_tool_calls', 'budget_tokens',
    -- 'budget_cost'), 'model_gave_up', or 'error'.
    stop_reason      text,
    error_message    text,
    CHECK ((status = 'running') = (finished_at IS NULL))
);
CREATE INDEX investigations_incident ON investigations (incident_id);

CREATE TABLE steps (
    step_id          bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    investigation_id bigint      NOT NULL REFERENCES investigations (investigation_id),
    seq              integer     NOT NULL,      -- 1, 2, 3, ... within the investigation
    kind             text        NOT NULL CHECK (kind IN ('model_turn', 'tool_call')),
    started_at       timestamptz NOT NULL,
    duration_ms      integer     NOT NULL CHECK (duration_ms >= 0),
    tool_name        text,                      -- tool calls only
    tool_use_id      text,                      -- the model's ID for the call: evidence points at it
    input            jsonb       NOT NULL,      -- tool arguments, or the model turn's request summary
    output_text      text,                      -- tool result or model reply, TRUNCATED (see the next two)
    output_chars     integer,                   -- the full length before truncation
    output_truncated boolean     NOT NULL DEFAULT false,
    input_tokens     integer,                   -- model turns only
    output_tokens    integer,
    cost_usd         numeric(12, 6),
    error            text,                      -- a refused or failed tool call: kept, it's evidence too
    UNIQUE (investigation_id, seq),
    CHECK ((kind = 'tool_call') = (tool_name IS NOT NULL))
);

CREATE TABLE diagnoses (
    investigation_id bigint      PRIMARY KEY REFERENCES investigations (investigation_id),
    created_at       timestamptz NOT NULL DEFAULT now(),
    schema_version   text        NOT NULL,      -- the diagnosis schema's version (B4)
    complete         boolean     NOT NULL,      -- false when a budget stopped the investigation
    summary          text        NOT NULL,
    root_cause       text,                      -- null when it couldn't be determined
    confidence       text        NOT NULL CHECK (confidence IN ('low', 'medium', 'high')),
    diagnosis        jsonb       NOT NULL       -- the whole validated document: evidence, fix, verification, open questions
);
