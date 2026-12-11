-- atlas/common/store/migrations/004_queue.sql (Phase 7, B3): alerts in, the queue, deduplication.
-- atlas-api turns an Azure Monitor alert into a QUEUED incident; atlas-worker claims queued
-- incidents one at a time. The queue is this table (Phase 7 A4): no extra service.
--   - one OPEN incident per alert rule and environment (queued or being investigated): a repeat
--     firing attaches to it instead of starting a second investigation;
--   - every alert received is kept (incident_alerts), once: Azure Monitor retries a webhook it
--     thinks failed, and the same (alertId, monitorCondition) must not count twice;
--   - a Resolved alert updates its incident (resolved_at); it never starts an investigation.

ALTER TABLE incidents
    ADD COLUMN alert_rule    text,                 -- data.essentials.alertRule, for deduplication
    ADD COLUMN severity      text,                 -- Sev0..Sev4
    ADD COLUMN alert_count   integer NOT NULL DEFAULT 0,   -- firings attached (the first included)
    ADD COLUMN last_alert_at timestamptz,
    ADD COLUMN resolved_at   timestamptz,          -- when Azure Monitor said the alert resolved
    ADD COLUMN claimed_at    timestamptz;          -- when a worker took it from the queue

ALTER TABLE incidents DROP CONSTRAINT incidents_status_check;
ALTER TABLE incidents ADD CONSTRAINT incidents_status_check
    CHECK (status IN ('open', 'queued', 'investigating', 'diagnosed', 'unreviewed', 'incomplete', 'closed'));

-- At most one open incident per rule: concurrent webhooks for the same rule can't both create one.
CREATE UNIQUE INDEX incidents_one_open_per_rule ON incidents (environment, alert_rule)
    WHERE status IN ('queued', 'investigating') AND alert_rule IS NOT NULL;
CREATE INDEX incidents_queue ON incidents (created_at) WHERE status = 'queued';

CREATE TABLE incident_alerts (
    alert_row_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    received_at       timestamptz NOT NULL DEFAULT now(),
    incident_id       bigint      REFERENCES incidents (incident_id),   -- null: received, not attached
    alert_id          text        NOT NULL,        -- data.essentials.alertId
    monitor_condition text        NOT NULL,        -- Fired or Resolved
    alert_rule        text,
    action            text        NOT NULL,        -- queued, attached, resolved, ignored
    payload           jsonb       NOT NULL,
    UNIQUE (alert_id, monitor_condition)
);
