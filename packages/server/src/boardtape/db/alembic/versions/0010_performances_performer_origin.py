# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Where a performance's performer came from: ``performer_edited`` and ``source_performer``.

PUB-5, as revision 15 of PRD-0001 words it: until the operator edits it, a
performance's performer is the active tracklist's performer when it names
one, otherwise the source's. Schema 0001 holds only the performer itself, so
it cannot tell an operator's edit from a value the source gave, and an
operator's edit would be overwritten when the active tracklist changes.
``performer_edited`` records that the operator set it. ``source_performer``
keeps the source's performer, or an import's (from its folder), so that it
comes back when the active tracklist names none.

Before this revision every performer is the source's or an import's, except
one an operator edited: 5.8's edit form has not been in a release, so only a
development database can hold one, and it counts as the source's here. The
upgrade copies each performer into ``source_performer`` and sets
``performer_edited`` false. It changes no performer, so it republishes
nothing: the rule applies when a performance's tracklist is next attached,
changed or republished.

The upgrade adds both columns in place, on SQLite too, so it rebuilds no
table. The downgrade loses only where each performer came from; on SQLite it
rebuilds ``performances`` in batch mode and keeps ``AUTOINCREMENT`` and its
counter, as revision ``0008`` does.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-20
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


@contextmanager
def _altering_performances() -> Iterator[Any]:
    """``batch_alter_table("performances")``, keeping AUTOINCREMENT and its counter on SQLite."""
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    counter = "SELECT seq FROM sqlite_sequence WHERE name = 'performances'"
    before = bind.execute(sa.text(counter)).scalar() if sqlite else None
    with op.batch_alter_table(
        "performances", schema=None, table_kwargs={"sqlite_autoincrement": True}
    ) as batch_op:
        yield batch_op
    if sqlite and before is not None:
        after = bind.execute(sa.text(counter)).scalar() or 0
        bind.execute(sa.text("DELETE FROM sqlite_sequence WHERE name = 'performances'"))
        bind.execute(
            sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES ('performances', :seq)"),
            {"seq": max(before, after)},
        )


def upgrade() -> None:
    op.add_column(
        "performances",
        sa.Column("performer_edited", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("performances", sa.Column("source_performer", sa.Text(), nullable=True))
    op.execute("UPDATE performances SET source_performer = performer")


def downgrade() -> None:
    with _altering_performances() as batch_op:
        batch_op.drop_column("source_performer")
        batch_op.drop_column("performer_edited")
