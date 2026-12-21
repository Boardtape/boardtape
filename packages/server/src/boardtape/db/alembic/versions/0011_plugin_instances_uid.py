# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An id for each plugin instance that no other installation has: ``plugin_instances.uid``.

A library's marker names the plugin instance that the library belongs to
(PUB-8). Until now that was the row's number, and the first storage instance of
a fresh installation always has the same one, so two installations pointed at
one folder both took it for theirs. ADR-0027 (decision 5) gives each instance
128 random bits, made when it is created, and that is the id a plugin sees
(``PluginContext.instance_id``).

**An instance that exists already keeps the id its plugin knows:** its row's
number, as text. Its library's marker holds that number, nothing writes a
marker again once a library is created, and a random id would therefore shut the
library out. Such an instance can still share its id with one of another
installation; every one created from here on cannot.

The new column is unique, and no row number can equal one of the new ids: they
have 32 digits. The downgrade drops the column. The version it goes back to
knows an instance by its row's number again, and refuses a library that was
created after the upgrade: its marker names an id that version cannot know.

On SQLite both directions rebuild the table in batch mode and keep
``AUTOINCREMENT`` and its counter, as revision ``0009`` does.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-21
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "plugin_instances"
_CONSTRAINT = "uq_plugin_instances_uid"


def _with_uid() -> sa.Table:
    """``plugin_instances`` as revision ``0010`` leaves it, with ``uid`` just added.

    The upgrade rebuilds the table from this on SQLite instead of reflecting
    it: every test database is migrated from scratch, and reflection is slow.
    """
    return sa.Table(
        _TABLE,
        sa.MetaData(),
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("plugin", sa.String(255), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("last_health", sa.JSON()),
        sa.Column("health_checked_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column(
            "created_by",
            sa.Integer(),
            sa.ForeignKey(
                "users.id", name="fk_plugin_instances_created_by_users", ondelete="SET NULL"
            ),
        ),
        sa.Column("uid", sa.String(32)),
        sa.UniqueConstraint("kind", "name", name="uq_plugin_instances_kind_name"),
        sa.Index("ix_plugin_instances_created_by", "created_by"),
        sqlite_autoincrement=True,
    )


@contextmanager
def _altering(copy_from: sa.Table | None = None) -> Iterator[Any]:
    """``batch_alter_table`` on the table, keeping AUTOINCREMENT and its counter on SQLite.

    Without ``copy_from`` the table is reflected.
    """
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    counter = f"SELECT seq FROM sqlite_sequence WHERE name = '{_TABLE}'"
    before = bind.execute(sa.text(counter)).scalar() if sqlite else None
    with op.batch_alter_table(
        _TABLE,
        schema=None,
        copy_from=copy_from,
        table_kwargs={} if copy_from is not None else {"sqlite_autoincrement": True},
    ) as batch_op:
        yield batch_op
    if sqlite and before is not None:
        after = bind.execute(sa.text(counter)).scalar() or 0
        bind.execute(sa.text(f"DELETE FROM sqlite_sequence WHERE name = '{_TABLE}'"))
        bind.execute(
            sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES (:name, :seq)"),
            {"name": _TABLE, "seq": max(before, after)},
        )


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("uid", sa.String(32), nullable=True))
    op.execute(f"UPDATE {_TABLE} SET uid = CAST(id AS VARCHAR(32))")
    with _altering(_with_uid()) as batch_op:
        batch_op.alter_column("uid", existing_type=sa.String(32), nullable=False)
        batch_op.create_unique_constraint(_CONSTRAINT, ["uid"])


def downgrade() -> None:
    with _altering() as batch_op:
        batch_op.drop_constraint(_CONSTRAINT, type_="unique")
        batch_op.drop_column("uid")
