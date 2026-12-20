# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A file in the trash holds no path: ``uq_publication_files_key`` leaves trashed rows out.

Schema 0001 kept a trashed file's path unique until the purge
(``uq_publication_files_library_id_key_folded``), so a deleted performance
blocked a new one at its path for 30 days. The product owner accepted that
only for now, and preferred (on #81) that a deleted performance never blocks
a new one, and that a restore that would collide is refused with a message
that says why. Work package 6.6 follows that preference: two files of a
library still never share a case-folded key (PUB-7, PUB-9), unless one of
them is *trashed*. The partial unique index ``uq_publication_files_key``
replaces the constraint, on SQLite and on PostgreSQL alike.

Nothing was trashed before this revision, so every row is in the new index
and the upgrade cannot fail on existing data. The downgrade puts the
constraint back; it fails, and changes nothing, if a trashed file shares its
path with another file by then: restore or purge one of them first.

On SQLite, dropping a constraint rebuilds the table in batch mode, so both
directions keep ``AUTOINCREMENT`` on ``publication_files`` and its counter, as
revisions ``0007`` and ``0008`` do.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-20
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "publication_files"
_CONSTRAINT = "uq_publication_files_library_id_key_folded"
_INDEX = "uq_publication_files_key"
_NOT_TRASHED = "status <> 'trashed'"


@contextmanager
def _altering() -> Iterator[Any]:
    """``batch_alter_table`` on the table, keeping AUTOINCREMENT and its counter on SQLite."""
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    counter = f"SELECT seq FROM sqlite_sequence WHERE name = '{_TABLE}'"
    before = bind.execute(sa.text(counter)).scalar() if sqlite else None
    with op.batch_alter_table(
        _TABLE, schema=None, table_kwargs={"sqlite_autoincrement": True}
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
    with _altering() as batch_op:
        batch_op.drop_constraint(_CONSTRAINT, type_="unique")
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.create_index(
            _INDEX,
            ["library_id", "key_folded"],
            unique=True,
            sqlite_where=sa.text(_NOT_TRASHED),
            postgresql_where=sa.text(_NOT_TRASHED),
        )


def downgrade() -> None:
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.drop_index(_INDEX)
    with _altering() as batch_op:
        batch_op.create_unique_constraint(_CONSTRAINT, ["library_id", "key_folded"])
