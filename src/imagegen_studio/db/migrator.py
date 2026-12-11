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

    with closing(connect(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            )
        """)
        applied = connection.execute(
            "SELECT version, name FROM schema_migrations ORDER BY version"
        ).fetchall()
        expected = [(version, resource.name) for version, resource in migrations]
        if [tuple(row) for row in applied] != expected[:len(applied)]:
            raise RuntimeError("Database migration history does not match this package")
        for version, resource in migrations[len(applied):]:
            _execute_script(connection, resource.read_text(encoding="utf-8"))
            connection.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                (version, resource.name),
            )
    return versions[-1]
