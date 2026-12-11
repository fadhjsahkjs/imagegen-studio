"""Shared API errors and short-lived database sessions."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import Request

from ..db.connection import connect


class APIError(Exception):
    def __init__(self, status: int, code: str, message: str, details=None):
        super().__init__(message)
        self.status = status
        self.body = {"error": {"code": code, "message": message, "details": details}}


def invalid(message: str, details=None) -> APIError:
    return APIError(422, "invalid_input", message, details)


def missing(message: str) -> APIError:
    return APIError(404, "not_found", message)


def conflict(message: str, details=None) -> APIError:
    return APIError(409, "conflict", message, details)


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_id() -> str:
    return uuid4().hex


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


@contextmanager
def database(source, *, write=False):
    settings = source.app.state.settings if isinstance(source, Request) else source
    db = connect(settings.db_path)
    try:
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()
