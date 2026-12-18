# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Column types shared by the models.

``UTCDateTime`` is the type of every timestamp column (ADR-0017). SQLite has no
time zone type: SQLAlchemy stores a datetime there as text and drops its
offset, so an aware value would read back naive, and two values written in
different zones would compare wrongly. This type stores every value in UTC and
returns it aware, in UTC, on both databases:

- On PostgreSQL the column is ``TIMESTAMP WITH TIME ZONE``.
- On SQLite the value is converted to UTC and stored without an offset, so the
  stored text sorts in time order; reading attaches UTC again.

A naive datetime is refused when it is written (``ValueError``, raised by the
driver call as a ``StatementError``) rather than guessed at: ``datetime.now()``
without a zone is a bug, and ``datetime.now(UTC)`` is what to write.

Migrations do not import this module (``docs/database.md``, "No application
imports"): autogenerate renders the type as
``sa.DateTime(timezone=True)`` (``render_item`` in ``db/alembic/env.py``), which
creates the same column.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator[datetime]):
    """A timestamp stored in UTC and always returned aware, in UTC."""

    impl = DateTime
    cache_ok = True

    def __init__(self) -> None:
        super().__init__(timezone=True)

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"naive datetime {value.isoformat()}: give it a time zone (UTC)")
        value = value.astimezone(UTC)
        if dialect.name == "sqlite":
            return value.replace(tzinfo=None)
        return value

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def __repr__(self) -> str:
        return "UTCDateTime()"
