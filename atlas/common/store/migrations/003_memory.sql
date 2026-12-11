-- atlas/common/store/migrations/003_memory.sql (Phase 7, B2): incident memory.
-- A short summary of each investigation the AUDITOR approved (Atlas's own accepted diagnoses:
-- never answer keys), per environment (local and production never mix). The Commander finds them
-- with similar_past_incidents, as hints to test, never conclusions.
-- investigations.memory records whether memory was on for that run (ATLAS_MEMORY): evaluation
-- runs switch it off (Phase 9), and the record shows which runs could have used it.

CREATE TABLE incident_memory (
    memory_id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at       timestamptz NOT NULL DEFAULT now(),
    environment      text        NOT NULL CHECK (environment IN ('local', 'prod')),
    investigation_id bigint      NOT NULL UNIQUE REFERENCES investigations (investigation_id),
    symptom          text        NOT NULL,
    root_cause       text        NOT NULL,
    fix              text        NOT NULL,
    evidence_tools   text[]      NOT NULL DEFAULT '{}',   -- which tools showed the evidence
    objects          text[]      NOT NULL DEFAULT '{}',   -- tables, indexes, jobs, ... the diagnosis names
    keywords         text        NOT NULL                 -- lower-case words for the plain-text search
);
CREATE INDEX incident_memory_environment ON incident_memory (environment, created_at DESC);

ALTER TABLE investigations
    ADD COLUMN memory text NOT NULL DEFAULT 'off' CHECK (memory IN ('on', 'off'));
