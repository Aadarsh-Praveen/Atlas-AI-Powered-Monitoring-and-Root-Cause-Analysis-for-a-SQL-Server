"""Reading an Azure Monitor alert and deciding what to do with it (Phase 7, A6).

Pure functions, no database: atlas/api/queue.py carries out the decision.

    queued     a new open incident for this rule: the worker will investigate it
    attached   the rule already has an open incident: this firing joins it
    duplicate  the same alert (alertId + Fired/Resolved) arrived before: Azure Monitor retried
    resolved   the alert resolved: update its incident; never a new investigation
    ignored    a rule that doesn't wake Atlas (email-only), or a Resolved with nothing to update
"""

from __future__ import annotations

from dataclasses import dataclass


class NotAnAlert(ValueError):
    """The body isn't an Azure Monitor common-schema alert."""


@dataclass(frozen=True)
class Alert:
    alert_id: str
    rule: str
    severity: str                   # Sev0..Sev4
    condition: str                  # Fired or Resolved
    fired: str                      # ISO time
    payload: dict


def parse(payload) -> Alert:
    try:
        e = payload["data"]["essentials"]
        alert = Alert(alert_id=str(e["alertId"]), rule=str(e["alertRule"]), severity=str(e.get("severity", "")),
                      condition=str(e.get("monitorCondition", "Fired")), fired=str(e["firedDateTime"]), payload=payload)
    except (KeyError, TypeError):
        raise NotAnAlert("not an Azure Monitor common-schema alert (data.essentials with alertId, alertRule, "
                         "firedDateTime expected; enable the common alert schema on the action group)") from None
    if alert.condition not in ("Fired", "Resolved"):
        raise NotAnAlert(f"unknown monitorCondition {alert.condition!r}")
    return alert


def wakes_atlas(alert: Alert, rules: tuple[str, ...], severities: tuple[str, ...]) -> bool:
    """Which alerts start an investigation (Phase 7 A6): the listed severities, plus listed rules."""
    return alert.severity in severities or alert.rule in rules


def decide(alert: Alert, *, seen_before: bool, open_incident: int | None, latest_incident: int | None,
           wakes: bool) -> str:
    """What to do with one received alert. open_incident: the rule's queued/investigating incident;
    latest_incident: its most recent incident of any status (for a Resolved)."""
    if seen_before:
        return "duplicate"
    if alert.condition == "Resolved":
        return "resolved" if latest_incident is not None else "ignored"
    if not wakes:
        return "ignored"
    return "attached" if open_incident is not None else "queued"
