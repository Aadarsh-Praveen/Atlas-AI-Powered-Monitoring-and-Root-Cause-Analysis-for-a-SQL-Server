-- atlas/common/store/migrations/005_dashboard.sql (Phase 8, B1): what the dashboard records.
--   - decisions: what a PERSON decided about an incident (approve or reject the fix, applied,
--     resolved without action), with who and when. A record, never an action: nothing reads a
--     decision to change a system. Decisions don't change the incident's status (Phase 8
--     decision 4): what Atlas concluded and what a person did stay apart.
--   - chat: the Assistant's conversations and turns, with tokens and cost (budgets per message
--     and per conversation), and what it looked at.
--   - incidents.source 'manual': "Investigate now" from the dashboard, with who asked.

ALTER TABLE incidents DROP CONSTRAINT incidents_source_check;
ALTER TABLE incidents ADD CONSTRAINT incidents_source_check CHECK (source IN ('symptom', 'alert', 'manual'));
ALTER TABLE incidents ADD COLUMN requested_by text;          -- manual: the signed-in user who asked
CREATE INDEX incidents_manual_per_day ON incidents (environment, created_at) WHERE source = 'manual';

CREATE TABLE decisions (
    decision_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    incident_id      bigint      NOT NULL REFERENCES incidents (incident_id),
    investigation_id bigint      REFERENCES investigations (investigation_id),   -- the diagnosis decided on
    decided_at       timestamptz NOT NULL DEFAULT now(),
    decided_by       text        NOT NULL CHECK (btrim(decided_by) <> ''),
    decision         text        NOT NULL
                     CHECK (decision IN ('approve_fix', 'reject_fix', 'applied', 'resolved_without_action')),
    note             text,
    -- a rejection says why; "applied" says what was done (the dashboard asks for both)
    CHECK (decision NOT IN ('reject_fix', 'applied') OR coalesce(btrim(note), '') <> '')
);
CREATE INDEX decisions_incident ON decisions (incident_id, decided_at DESC);

CREATE TABLE chat_conversations (
    conversation_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at       timestamptz NOT NULL DEFAULT now(),
    environment      text        NOT NULL CHECK (environment IN ('local', 'prod')),
    incident_id      bigint      REFERENCES incidents (incident_id),   -- null: the general chat page
    started_by       text        NOT NULL,
    max_cost_usd     numeric(10, 4) NOT NULL CHECK (max_cost_usd > 0)  -- the conversation's budget
);

CREATE TABLE chat_turns (
    turn_id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id  bigint      NOT NULL REFERENCES chat_conversations (conversation_id),
    seq              integer     NOT NULL,
    asked_at         timestamptz NOT NULL DEFAULT now(),
    asked_by         text        NOT NULL,
    question         text        NOT NULL,
    -- answered; timeout, budget (ran out before a valid answer), invalid (no answer passed the
    -- citation check), failed (an error)
    status           text        NOT NULL CHECK (status IN ('answered', 'timeout', 'budget', 'invalid', 'failed')),
    answer           jsonb,                       -- {answer, citations, unknowns}, when answered
    message          text,                        -- what the person is told when there's no answer
    prompt_version   text        NOT NULL,
    tool_calls       integer     NOT NULL DEFAULT 0,
    input_tokens     bigint      NOT NULL DEFAULT 0,
    output_tokens    bigint      NOT NULL DEFAULT 0,
    cost_usd         numeric(10, 4) NOT NULL DEFAULT 0,
    duration_ms      integer     NOT NULL DEFAULT 0,
    steps            jsonb       NOT NULL DEFAULT '[]',   -- what it looked at (outputs cut short)
    UNIQUE (conversation_id, seq)
);
