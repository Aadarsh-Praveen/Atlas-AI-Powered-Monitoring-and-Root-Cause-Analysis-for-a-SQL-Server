"""The vendor's Postgres, as the read-only shoplite_reader: is the feed fresh, and does it
still match the data contract (knowledge/contracts/vendor-supplier-feed.yml)?

Connection rules: the URL's login must be shoplite_reader (any other, e.g. the
vendor admin, is refused before connecting); the session is READ ONLY with a
statement timeout. The contract check is the ETL's own code
(server/etl/contract.py), so Atlas sees exactly what the ETL saw, in the same
words ("supply.prices.unit_cost: column missing").
"""

from __future__ import annotations

from atlas.common import pg  # Postgres over IPv4 (Container Apps has no IPv6 outbound)
import sys
from pathlib import Path

from psycopg.conninfo import conninfo_to_dict

from .base import ToolError, evidence, tool

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = REPO_ROOT / "knowledge" / "contracts" / "vendor-supplier-feed.yml"
READER_LOGIN = "shoplite_reader"
STATEMENT_TIMEOUT_MS = 30_000

FRESHNESS = """
SELECT (SELECT max(updated_at) FROM supply.prices)         AS newest_price_change,
       (SELECT max(updated_at) FROM supply.stock)          AS newest_stock_change,
       (SELECT max(updated_at) FROM supply.catalog_items)  AS newest_catalog_change,
       (SELECT count(*) FROM supply.catalog_items)         AS catalog_items,
       (SELECT count(*) FROM supply.catalog_items WHERE is_discontinued) AS discontinued_items,
       (SELECT count(*) FROM supply.suppliers)             AS suppliers,
       now()                                               AS vendor_now
"""


def connect(ctx):
    import psycopg
    url = ctx.settings.vendor_reader_url
    if not url:
        raise ToolError("the vendor isn't configured: locally SHOPLITE_READER_PASSWORD (and POSTGRES_DB) in the "
                        "root .env; in production ATLAS_VENDOR_READER_URL")
    try:
        login = conninfo_to_dict(url).get("user")
    except Exception:
        raise ToolError("the vendor URL isn't a valid Postgres URL") from None
    if login != READER_LOGIN:
        raise ToolError(f"the vendor URL must use the read-only login {READER_LOGIN}, not {login!r}")
    try:
        conn = pg.connect(url, connect_timeout=15, application_name="Atlas/0.1",
                               options=f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_TIMEOUT_MS}")
    except psycopg.Error as error:
        raise ToolError(f"the vendor is unreachable: {str(error).strip().splitlines()[0]}") from None
    conn.read_only = True
    return conn


@tool("vendor_feed_freshness", "vendor", """
How fresh the vendor's feed is right now (its Postgres, read-only): the newest price, stock and
catalog changes (UTC) and their age in hours (the contract allows 36 hours for prices), catalog
and discontinued item counts, and supplier count.""")
def vendor_feed_freshness(ctx) -> dict:
    with connect(ctx) as conn:
        cur = conn.execute(FRESHNESS)
        columns = [c.name for c in cur.description]
        row = dict(zip(columns, cur.fetchone()))
    now = row["vendor_now"]
    for name in ("newest_price_change", "newest_stock_change", "newest_catalog_change"):
        if row[name] is not None:
            row[name.replace("newest_", "") + "_age_hours"] = round((now - row[name]).total_seconds() / 3600, 1)
    return evidence("vendor_feed_freshness", [row], source="vendor Postgres supply.* (shoplite_reader)")


ETL_DIR = REPO_ROOT / "server" / "etl"                  # contract.py: in the image too (atlas/Dockerfile)


def contract_module():
    """The ETL's own checks (server/etl/contract.py), so Atlas checks exactly what the ETL checks."""
    if str(ETL_DIR) not in sys.path:
        sys.path.insert(0, str(ETL_DIR))
    import contract
    return contract


@tool("vendor_contract_check", "vendor", """
Checks the vendor's database against the data contract right now, exactly as the ETL does before
loading: columns and types, minimum row counts, keys, values (SKU format, cost, currency), every
item having a price and stock row, and freshness. Returns ok, every problem in plain words (e.g.
'supply.prices.unit_cost: column missing'), the row counts, and the newest change. These are the
same checks, in the same words, as the ETL's 'validate' stage.""")
def vendor_contract_check(ctx) -> dict:
    contract = contract_module()
    rules = contract.load_contract(CONTRACT)
    with connect(ctx) as conn:
        result = contract.validate(conn, rules)
    return evidence("vendor_contract_check", [{"ok": result.ok, "problems": result.problems,
                                               "row_counts": result.row_counts,
                                               "newest_change_at": result.newest_change_at}],
                    source=f"vendor Postgres vs {CONTRACT.relative_to(REPO_ROOT).as_posix()} "
                           f"(contract {rules['version']})")
