"""What the evaluation reads from the Atlas store: READ-ONLY queries, after Atlas has finished.
(The scorer, B2, reads diagnoses the same way.) The evaluation never writes to Atlas's store.
"""

from __future__ import annotations

from decimal import Decimal


class StoreReader:
    def __init__(self, url: str | None):
        self.url = url

    def _connect(self):
        if not self.url:
            raise RuntimeError("The Atlas store isn't configured (ATLAS_STORE_HOST, _USER, _PASSWORD)")
        import psycopg
        conn = psycopg.connect(self.url, connect_timeout=15)
        conn.read_only = True                                   # belt and braces: this session can't write
        return conn

    def cost_averages(self, environment: str) -> dict[str, tuple[Decimal, int]]:
        """mode -> (average cost, number of runs), over finished investigations of this environment."""
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT i.mode, avg(i.cost_usd), count(*)
                FROM investigations AS i JOIN incidents AS n ON n.incident_id = i.incident_id
                WHERE n.environment = %s AND i.finished_at IS NOT NULL AND i.cost_usd > 0
                GROUP BY i.mode""", (environment,)).fetchall()
        return {mode: (Decimal(avg).quantize(Decimal("0.0001")), count) for mode, avg, count in rows}

    def investigation(self, investigation_id: int) -> dict | None:
        with self._connect() as conn:
            cur = conn.execute("""
                SELECT investigation_id, incident_id, status, stop_reason, mode, memory, prompt_version,
                       cost_usd, tool_calls, started_at, finished_at, budget_profile
                FROM investigations WHERE investigation_id = %s""", (investigation_id,))
            row = cur.fetchone()
            return dict(zip([c.name for c in cur.description], row)) if row else None

    def latest_for_incident(self, incident_id: int) -> int | None:
        with self._connect() as conn:
            row = conn.execute("SELECT max(investigation_id) FROM investigations WHERE incident_id = %s",
                               (incident_id,)).fetchone()
            return row[0] if row else None

    # ---- for the scorer (B2) ----
    def diagnosis(self, investigation_id: int) -> dict | None:
        """The stored diagnosis document and the investigation's status, or None."""
        with self._connect() as conn:
            row = conn.execute("""
                SELECT i.status, i.stop_reason, i.mode, i.cost_usd, d.diagnosis, d.complete
                FROM investigations AS i LEFT JOIN diagnoses AS d ON d.investigation_id = i.investigation_id
                WHERE i.investigation_id = %s""", (investigation_id,)).fetchone()
        if not row:
            return None
        status, stop_reason, mode, cost, diagnosis, complete = row
        return {"status": status, "stop_reason": stop_reason, "mode": mode, "cost_usd": cost,
                "diagnosis": diagnosis, "complete": complete}

    def tool_names(self, investigation_id: int) -> dict[str, str]:
        """tool_use_id -> tool name, for every tool call of the investigation (to read what evidence cites)."""
        with self._connect() as conn:
            rows = conn.execute("""SELECT tool_use_id, tool_name FROM steps
                                   WHERE investigation_id = %s AND kind = 'tool_call' AND tool_use_id IS NOT NULL""",
                                (investigation_id,)).fetchall()
        return {use_id: name for use_id, name in rows}
