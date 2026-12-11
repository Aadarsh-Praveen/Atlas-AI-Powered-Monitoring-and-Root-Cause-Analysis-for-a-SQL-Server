-- atlas/common/store/migrations/002_team.sql (Phase 7, B1): the agent team.
--   - every step records WHICH agent took it (commander, a specialist, the single investigator);
--   - an investigation records its mode: 'single' (Phase 6's investigator, the Phase 9 baseline)
--     or 'team';
--   - 'unreviewed': a diagnosis the auditor didn't approve (Phase 7 A7), on investigations and incidents.
-- Steps and investigations from before this migration were single-investigator runs.

ALTER TABLE steps
    ADD COLUMN agent text NOT NULL DEFAULT 'investigator';
CREATE INDEX steps_agent ON steps (investigation_id, agent);

ALTER TABLE investigations
    ADD COLUMN mode text NOT NULL DEFAULT 'single' CHECK (mode IN ('single', 'team'));

-- The inline CHECKs of 001 got Postgres's default names (<table>_<column>_check).
ALTER TABLE investigations DROP CONSTRAINT investigations_status_check;
ALTER TABLE investigations ADD CONSTRAINT investigations_status_check
    CHECK (status IN ('running', 'completed', 'unreviewed', 'incomplete', 'failed'));

ALTER TABLE incidents DROP CONSTRAINT incidents_status_check;
ALTER TABLE incidents ADD CONSTRAINT incidents_status_check
    CHECK (status IN ('open', 'investigating', 'diagnosed', 'unreviewed', 'incomplete', 'closed'));
