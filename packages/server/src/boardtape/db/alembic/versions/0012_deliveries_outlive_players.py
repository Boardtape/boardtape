# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A player's deliveries outlive it: ``deliveries.player_instance_id`` may be NULL.

A plugin instance can be deleted (CFG-12), and deleting a player keeps its
delivery records. Until now ``deliveries.player_instance_id`` was required and
its foreign key cascaded, so deleting a player would have deleted every record
of what it was told. From here on the key is ``ON DELETE SET NULL``, and a new
column, ``player_name``, keeps the name of a deleted player: the deletion
writes it into the player's deliveries just before the instance goes. A live
player's deliveries leave it NULL and take its current name from the instance.
A check constraint, ``ck_deliveries_player_known``, makes every delivery name
its player one way or the other.

The upgrade changes no row. The downgrade deletes the deliveries of players
that were deleted: the version it goes back to cannot hold a delivery without
its player. It then drops the column and makes the key required and cascading
again.

On SQLite both directions rebuild the table in batch mode and keep
``AUTOINCREMENT`` and its counter, as revisions ``0009`` and ``0011`` do.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-21
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "deliveries"
_PLAYER_KEY = "fk_deliveries_player_instance_id_plugin_instances"
_PLAYER_KNOWN = "ck_deliveries_player_known"

ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _deliveries(*, player_ondelete: str, player_nullable: bool, known: bool) -> sa.Table:
    """``deliveries`` with ``player_name``, its player key as given.

    The rebuild on SQLite copies from this instead of reflecting the table:
    every test database is migrated from scratch, and reflection is slow.
    """
    items: list[Any] = [
        sa.Column("id", ID, primary_key=True, autoincrement=True),
        sa.Column("library_id", ID, nullable=False),
        sa.Column("publication_id", ID, nullable=True),
        sa.Column("player_instance_id", ID, nullable=player_nullable),
        sa.Column("job_id", ID, nullable=True),
        sa.Column("event", sa.String(64), nullable=False),
        sa.Column("change", JSON, nullable=False),
        sa.Column("status", sa.String(64), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("retryable", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("player_name", sa.String(255), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name="fk_deliveries_job_id_jobs", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name="fk_deliveries_library_id_libraries",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["player_instance_id"],
            ["plugin_instances.id"],
            name=_PLAYER_KEY,
            ondelete=player_ondelete,
        ),
        sa.ForeignKeyConstraint(
            ["publication_id"],
            ["publications.id"],
            name="fk_deliveries_publication_id_publications",
            ondelete="SET NULL",
        ),
        sa.Index("ix_deliveries_job_id", "job_id"),
        sa.Index("ix_deliveries_library_id", "library_id"),
        sa.Index("ix_deliveries_player_instance_id", "player_instance_id"),
        sa.Index("ix_deliveries_publication_created", "publication_id", "created_at"),
    ]
    if known:
        items.append(
            sa.CheckConstraint(
                "player_instance_id IS NOT NULL OR player_name IS NOT NULL", name=_PLAYER_KNOWN
            )
        )
    return sa.Table(_TABLE, sa.MetaData(), *items, sqlite_autoincrement=True)


@contextmanager
def _altering(copy_from: sa.Table) -> Iterator[Any]:
    """``batch_alter_table`` on the table, keeping AUTOINCREMENT and its counter on SQLite."""
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    counter = f"SELECT seq FROM sqlite_sequence WHERE name = '{_TABLE}'"
    before = bind.execute(sa.text(counter)).scalar() if sqlite else None
    with op.batch_alter_table(_TABLE, schema=None, copy_from=copy_from) as batch_op:
        yield batch_op
    if sqlite and before is not None:
        after = bind.execute(sa.text(counter)).scalar() or 0
        bind.execute(sa.text(f"DELETE FROM sqlite_sequence WHERE name = '{_TABLE}'"))
        bind.execute(
            sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES (:name, :seq)"),
            {"name": _TABLE, "seq": max(before, after)},
        )


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("player_name", sa.String(255), nullable=True))
    with _altering(
        _deliveries(player_ondelete="CASCADE", player_nullable=False, known=False)
    ) as batch_op:
        batch_op.drop_constraint(_PLAYER_KEY, type_="foreignkey")
        batch_op.create_foreign_key(
            _PLAYER_KEY, "plugin_instances", ["player_instance_id"], ["id"], ondelete="SET NULL"
        )
        batch_op.alter_column("player_instance_id", existing_type=ID, nullable=True)
        batch_op.create_check_constraint(
            "player_known", "player_instance_id IS NOT NULL OR player_name IS NOT NULL"
        )


def downgrade() -> None:
    op.execute(f"DELETE FROM {_TABLE} WHERE player_instance_id IS NULL")
    with _altering(
        _deliveries(player_ondelete="SET NULL", player_nullable=True, known=True)
    ) as batch_op:
        batch_op.drop_constraint(op.f(_PLAYER_KNOWN), type_="check")
        batch_op.drop_constraint(_PLAYER_KEY, type_="foreignkey")
        batch_op.create_foreign_key(
            _PLAYER_KEY, "plugin_instances", ["player_instance_id"], ["id"], ondelete="CASCADE"
        )
        batch_op.alter_column("player_instance_id", existing_type=ID, nullable=False)
        batch_op.drop_column("player_name")
