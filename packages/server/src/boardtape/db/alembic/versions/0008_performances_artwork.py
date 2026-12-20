# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Record a performance's uploaded artwork: ``performances.artwork`` and ``artwork_hash``.

Schema 0001 left out where an uploaded artwork lives. Work package 5.8 of the
implementation plan decides it: the image the operator uploads to replace the
source's thumbnail as the cover (PUB-3) is kept in the data directory, under
``artwork/performance-<id>/``, as it was uploaded: unlike a working copy it
cannot be downloaded again, so it is not in the work directory, which an
operator may put on a scratch disk or leave out of a backup. Every render makes the cover
from it, as it does from the thumbnail, so it outlasts every publish, as the
working copy does (REC-6); it goes when the performance is purged (REC-8).
``artwork`` is its path relative to the data directory; ``artwork_hash`` is the
content hash recorded when it was stored, so a file that changed or was cut
short is never published. Both are NULL while the cover comes from the
source's thumbnail.

Nothing uploaded artwork before this revision, so both columns are NULL and
need no default. The downgrade loses only which image each performance uses:
its covers go back to the source's thumbnail at the next publish, and the
uploaded files stay in the data directory.

On SQLite, dropping a column rebuilds the table in batch mode, so the
downgrade keeps ``AUTOINCREMENT`` on ``performances`` and its counter, as
revision ``0007`` does for ``jobs``.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-20
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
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
    with _altering_performances() as batch_op:
        batch_op.add_column(sa.Column("artwork", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("artwork_hash", sa.String(length=80), nullable=True))


def downgrade() -> None:
    with _altering_performances() as batch_op:
        batch_op.drop_column("artwork_hash")
        batch_op.drop_column("artwork")
