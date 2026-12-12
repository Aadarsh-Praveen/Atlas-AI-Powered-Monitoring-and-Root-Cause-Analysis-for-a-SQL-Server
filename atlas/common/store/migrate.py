"""Apply the Atlas store's migrations (atlas/common/store/migrations/NNN_*.sql).

    .venv/bin/python -m atlas.common.store.migrate            # apply what's new
    .venv/bin/python -m atlas.common.store.migrate --status   # list, change nothing

Connects with the ATLAS_STORE_* settings: locally the Neon branch `dev`.
Each file runs in its own transaction and is recorded in schema_migrations,
so a file is applied once, and a failing file leaves nothing half done.
Applied files must never change: their checksum is stored, and a mismatch
stops everything (add a new numbered file instead).
"""

from atlas.common import pg  # Postgres over IPv4 (Container Apps has no IPv6 outbound)
import argparse
import hashlib
import re
import sys
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
FILE_NAME = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")

CREATE_TRACKING = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    text        PRIMARY KEY,
    file_name  text        NOT NULL,
    checksum   text        NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
)"""


class MigrationError(Exception):
    pass


def migration_files(directory: Path = MIGRATIONS_DIR) -> list[tuple[str, Path]]:
    """(version, path), in order. Refuses a stray or duplicate-numbered file."""
    found = []
    for path in sorted(directory.glob("*.sql")):
        match = FILE_NAME.match(path.name)
        if not match:
            raise MigrationError(f"{path.name}: migration files are named NNN_lowercase_words.sql")
        found.append((match.group(1), path))
    versions = [version for version, _ in found]
    if len(versions) != len(set(versions)):
        raise MigrationError(f"two migrations share a number: {versions}")
    return found


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pending(conn, directory: Path = MIGRATIONS_DIR) -> list[tuple[str, Path]]:
    """The files not applied yet. Stops if an applied file was edited or is gone."""
    conn.execute(CREATE_TRACKING)
    conn.commit()
    applied = {row[0]: (row[1], row[2]) for row in
               conn.execute("SELECT version, file_name, checksum FROM schema_migrations").fetchall()}
    files = migration_files(directory)
    by_version = dict(files)
    for version, (file_name, stored) in applied.items():
        if version not in by_version:
            raise MigrationError(f"{file_name} was applied but no longer exists")
        if checksum(by_version[version]) != stored:
            raise MigrationError(f"{file_name} changed after it was applied: add a new migration instead")
    return [(version, path) for version, path in files if version not in applied]


def apply(conn, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply every pending file, each in its own transaction. Returns their names."""
    done = []
    for version, path in pending(conn, directory):
        try:
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations (version, file_name, checksum) VALUES (%s, %s, %s)",
                         (version, path.name, checksum(path)))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        done.append(path.name)
    return done


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply the Atlas store's migrations")
    parser.add_argument("--status", action="store_true", help="list pending migrations; change nothing")
    args = parser.parse_args()

    import psycopg
    from atlas.common.settings import SettingsError, load_settings
    try:
        url = load_settings().store_url()
    except SettingsError as error:
        print(f"[FAIL] {error}")
        return 2
    with pg.connect(url, connect_timeout=15) as conn:
        todo = pending(conn)
        if args.status:
            print("Pending:", ", ".join(path.name for _, path in todo) if todo else "none")
            return 0
        for name in apply(conn):
            print(f"[OK] applied {name}")
        if not todo:
            print("Nothing to apply: the store is up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
