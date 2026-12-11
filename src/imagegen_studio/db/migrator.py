"""Apply packaged SQL migrations and record them in the same transaction."""

import re
import sqlite3
from contextlib import closing
from importlib.resources import files
from pathlib import Path

from .connection import connect


def _execute_script(connection: sqlite3.Connection, script: str) -> None:
    # executescript() would implicitly commit the open transaction.
    pending = ""
    for fragment in re.findall(r"[^;]*;|[^;]+$", script):
        pending += fragment
        if sqlite3.complete_statement(pending):
            connection.execute(pending)
            pending = ""
    if pending.strip():
        connection.execute(pending)


def _applied_count(connection: sqlite3.Connection, expected: list[tuple[int, str]]) -> int:
    applied = [tuple(row) for row in connection.execute(
        "SELECT version, name FROM schema_migrations ORDER BY version"
    )]
    if applied != expected[:len(applied)]:
        raise RuntimeError("Database migration history does not match this package")
    return len(applied)


def migrate(path: Path) -> int:
    resources = files(__package__).joinpath("migrations")
    migrations = []
    for resource in sorted(resources.iterdir(), key=lambda entry: entry.name):
        match = re.fullmatch(r"(\d{4})_.+\.sql", resource.name)
        if match:
            migrations.append((int(match[1]), resource))
    versions = [version for version, _ in migrations]
    if versions != list(range(1, len(versions) + 1)) or not versions:
        raise RuntimeError("Packaged migrations must be consecutive, starting at 0001")

    expected = [(version, resource.name) for version, resource in migrations]
    with closing(connect(path)) as connection:
        has_history = connection.execute("""
            SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'
        """).fetchone()
        if has_history and _applied_count(connection, expected) == len(migrations):
            return versions[-1]

        try:
            # SQLite only changes foreign key enforcement outside a transaction.
            connection.execute("PRAGMA foreign_keys = OFF")
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY,
                        name TEXT NOT NULL,
                        applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                    )
                """)
                # Another process may have migrated the database before we acquired the lock.
                pending = migrations[_applied_count(connection, expected):]
                for version, resource in pending:
                    _execute_script(connection, resource.read_text(encoding="utf-8"))
                    connection.execute(
                        "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                        (version, resource.name),
                    )
                if pending:
                    violation = connection.execute("PRAGMA foreign_key_check").fetchone()
                    if violation is not None:
                        table, rowid, parent, key = violation
                        raise sqlite3.IntegrityError(
                            f"Foreign key check failed: {table} rowid {rowid} references "
                            f"{parent} (foreign key {key})"
                        )
        finally:
            connection.execute("PRAGMA foreign_keys = ON")
    return versions[-1]
