-- atlas/common/store/migrations/006_budget_profile_and_cache.sql (Phase 7, 2026-12-12): the routine-check
-- budget profile, and prompt caching's token counts.
--
-- budget_profile: 'full' (the default: alert incidents, game days, evaluation, any manual run) or
-- 'routine' (a quick health check on a small budget: $0.50, 30 calls, at most 2 specialist questions).
-- Chosen ONLY by an explicit flag ("routine": true on POST /investigate, --routine on the command
-- line), never by an incident's source. On the incident (so the worker sees what was asked when it
-- claims it) and on each investigation (so reports and the evaluation can tell the runs apart).
--
-- Prompt caching: a model turn's input is now three counts, priced differently (cost.py): input
-- tokens (full price), cache writes (1.25x, or 2x for the 1-hour lifetime) and cache reads (0.05x).
-- input_tokens keeps its meaning (the uncached input); the two new columns hold the rest.

ALTER TABLE incidents
    ADD COLUMN budget_profile text NOT NULL DEFAULT 'full' CHECK (budget_profile IN ('full', 'routine'));

ALTER TABLE investigations
    ADD COLUMN budget_profile        text   NOT NULL DEFAULT 'full' CHECK (budget_profile IN ('full', 'routine')),
    ADD COLUMN cache_creation_tokens bigint NOT NULL DEFAULT 0,
    ADD COLUMN cache_read_tokens     bigint NOT NULL DEFAULT 0;

ALTER TABLE steps
    ADD COLUMN cache_creation_tokens integer,          -- model turns only, like input_tokens
    ADD COLUMN cache_read_tokens     integer;
