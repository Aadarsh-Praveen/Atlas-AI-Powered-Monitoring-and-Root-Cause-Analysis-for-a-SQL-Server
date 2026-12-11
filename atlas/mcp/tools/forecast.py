"""A short capacity forecast from ADX history (Phase 7, A1): will a database's transaction-log
usage or data size cross a threshold within N days?

A FIXED query (the model only picks the database, the metric, the horizon and a threshold
from checked values): 14 days of the collector's hourly SqlDatabases_CL values, made into a
series, gaps filled linearly, then ADX's series_decompose_forecast (trend + seasonality)
projected `horizon_days` ahead. It reports the last value, the forecast at the horizon, and
when (if ever) the forecast first crosses the threshold. Nothing more: a trend, not a promise.
Scope decided 2026-12-10: log used % and data size only (CPU credits aren't in ADX).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .base import INVESTIGATED_DATABASES, ToolError, evidence, tool

METRICS = {"log_used_pct": ("LogUsedPercent", "%", 70.0),          # the log-full alert fires above 70%
           "data_size_mb": ("DataSizeMB", "MB", None)}
LOOKBACK_DAYS = 14
STEP_HOURS = 1
MIN_POINTS = 72                                                   # under 3 days of data: no forecast

FORECAST_KQL = """SqlDatabases_CL
| where TimeGenerated > ago({lookback}d) and DatabaseName == '{database}' and isnotnull({column})
| make-series v = avg(todouble({column})) default = double(null)
    on TimeGenerated from bin(ago({lookback}d), 1h) to bin(now(), 1h) + {horizon}d step {step}h
| extend v = series_fill_linear(v)
| extend f = series_decompose_forecast(v, {points})
| project TimeGenerated, v, f, actual_points = array_length(v) - {points}"""


def analyse(times: list, actual: list, forecast: list, actual_points: int, threshold: float | None) -> dict:
    """Pure function (unit-tested): last value, forecast at the end, first crossing."""
    if actual_points < MIN_POINTS:
        raise ToolError(f"only {actual_points} hours of history: at least {MIN_POINTS} are needed for a forecast")
    last_i = actual_points - 1
    out = {"last_time": times[last_i], "last_value": round(actual[last_i], 2),
           "forecast_time": times[-1], "forecast_value": round(forecast[-1], 2)}
    if threshold is not None:
        out["threshold"] = threshold
        crossing = next((i for i in range(actual_points, len(forecast)) if forecast[i] >= threshold), None)
        out["crosses_at"] = times[crossing] if crossing is not None else None
        out["already_above"] = actual[last_i] >= threshold
    return out


def _to_time(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


@tool("capacity_forecast", "adx", """
Forecasts a database's transaction-log usage (%) or data size (MB) from the last 14 days of hourly
history in ADX, `horizon_days` ahead (default 7): the last value, the forecast at the horizon,
and when the forecast first crosses `threshold` (default 70 for log_used_pct, the log-full alert's
level; none for data size unless given). A trend projection, not a guarantee; needs 3+ days of
history.""",
      {"database": {"type": "string", "enum": list(INVESTIGATED_DATABASES)},
       "metric": {"type": "string", "enum": list(METRICS)},
       "horizon_days": {"type": "integer", "minimum": 1, "maximum": 30},
       "threshold": {"type": "number", "minimum": 0}},
      required=["database", "metric"], enabled_when=lambda s: s.adx_enabled)
def capacity_forecast(ctx, database: str, metric: str, horizon_days: int = 7, threshold: float | None = None) -> dict:
    column, unit, default_threshold = METRICS[metric]
    threshold = threshold if threshold is not None else default_threshold
    points = horizon_days * 24 // STEP_HOURS
    query = FORECAST_KQL.format(lookback=LOOKBACK_DAYS, database=database, column=column, horizon=horizon_days,
                                step=STEP_HOURS, points=points)
    from .kql import run_adx
    runner = ctx.cache.get("adx_runner") or run_adx
    now = datetime.now(timezone.utc)
    rows = runner(ctx, query, (now - timedelta(days=LOOKBACK_DAYS), now))
    if not rows or not rows[0].get("TimeGenerated"):
        raise ToolError(f"no {column} history for {database} in ADX ({ctx.settings.adx_database}) in the last "
                        f"{LOOKBACK_DAYS} days")
    row = rows[0]
    times = [_to_time(t) for t in row["TimeGenerated"]]
    result = analyse(times, [float(x) for x in row["v"]], [float(x) for x in row["f"]], int(row["actual_points"]),
                     threshold)
    return evidence("capacity_forecast", [{"database": database, "metric": metric, "unit": unit,
                                           "horizon_days": horizon_days, **result}],
                    source=f"ADX {ctx.settings.adx_database} SqlDatabases_CL (series_decompose_forecast)",
                    query_sent=query, notes=["A trend projection from 14 days of hourly values, not a guarantee."])
