# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Alembic environment (async). SQLite runs in batch mode so ALTER/DROP work there.

``boardtape.db.migrate`` always hands in a connection through
``config.attributes["connection"]`` (Alembic's connection-sharing recipe), already
inside a transaction and, on SQLite, with foreign keys off. Only a bare
``alembic -c .../alembic.ini`` run gets here without one; it then builds the same
kind of migration connection itself, which needs no running event loop.
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from alembic import context
from alembic.autogenerate.api import AutogenContext
from sqlalchemy.engine import Connection

from boardtape.config import get_settings
from boardtape.db.models import Base
from boardtape.db.types import UTCDateTime

config = context.config
target_metadata = Base.metadata


def render_item(type_: str, obj: Any, autogen_context: AutogenContext) -> str | Literal[False]:
    """Render model-only types as the plain SQLAlchemy types they create.

    Migrations must not import Boardtape (docs/database.md), so a ``UTCDateTime``
    column is written as ``sa.DateTime(timezone=True)``: the same column.
    """
    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "sa.DateTime(timezone=True)"
    return False


def _url() -> str:
    return config.get_main_option("sqlalchemy.url") or get_settings().database_url


def run_migrations_offline() -> None:
    url = _url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=url.startswith("sqlite"),
        render_item=render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",
        compare_type=True,
        render_item=render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        do_run_migrations(connection)
        return
    from boardtape.db.migrate import run_migration_work

    asyncio.run(run_migration_work(_url(), do_run_migrations))


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
