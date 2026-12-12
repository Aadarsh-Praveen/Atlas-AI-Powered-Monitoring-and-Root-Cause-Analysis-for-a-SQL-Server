"""Incident memory: summaries of earlier investigations the auditor approved (Phase 7, A3).

Atlas's OWN accepted diagnoses only (never answer keys), per environment (a local run
never sees production's memory, and the reverse). Offered to the Commander as hints to
TEST, never as conclusions: an earlier incident with the same symptom may have had a
different cause. Off when ATLAS_MEMORY=off (evaluation runs), and then not offered at all.

Reads the Atlas store (Neon), read-only: it's Atlas's own data, not the monitored system's.
"""

from __future__ import annotations

from atlas.common import pg  # Postgres over IPv4 (Container Apps has no IPv6 outbound)
import re

from .base import ToolError, evidence, tool

STOP = set("a an and are as at be by for from has have in is it its of on or that the this to was were with".split())


def score(memory: dict, words: list[str]) -> int:
    haystack = (memory["keywords"] + " " + " ".join(memory.get("objects") or [])).lower()
    return sum(3 if w in (o.lower() for o in memory.get("objects") or []) else 1 for w in words if w in haystack)


def _memories(ctx) -> list[dict]:
    if "memory_rows" in ctx.cache:                       # tests (and a cache within one investigation)
        return ctx.cache["memory_rows"]
    import psycopg
    from atlas.common.store import store
    try:
        with pg.connect(ctx.settings.store_url(), connect_timeout=15) as conn:
            rows = store.recent_memories(conn, ctx.settings.environment)
    except psycopg.Error as error:
        raise ToolError(f"the Atlas store is unreachable: {str(error).splitlines()[0]}") from None
    ctx.cache["memory_rows"] = rows
    return rows


@tool("similar_past_incidents", "memory", """
Earlier incidents in this environment whose diagnosis the auditor approved: their symptom, root
cause, fix, which tools showed the evidence, and the objects involved, best keyword match first.
These are HINTS TO TEST with the specialists, never conclusions: a similar symptom can have a
different cause this time. Empty = nothing similar remembered.""",
      {"query": {"type": "string", "minLength": 3, "maxLength": 300,
                 "description": "Words from the symptom and suspected area, e.g. 'checkout slow inventory locks'."},
       "top": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Default 5."}},
      required=["query"], enabled_when=lambda s: s.memory_enabled and bool(s.store_host))
def similar_past_incidents(ctx, query: str, top: int = 5) -> dict:
    words = [w for w in re.findall(r"[a-z0-9_.]+", query.lower()) if len(w) >= 3 and w not in STOP]
    if not words:
        raise ToolError("similar_past_incidents: give a few specific words")
    ranked = sorted(((score(m, words), m) for m in _memories(ctx)), key=lambda pair: -pair[0])
    rows = [{k: v for k, v in m.items() if k != "keywords"} | {"match_score": s} for s, m in ranked if s > 0]
    return evidence("similar_past_incidents", rows, source=f"Atlas memory ({ctx.settings.environment})", limit=top,
                    notes=["Hints to test, not conclusions."])
