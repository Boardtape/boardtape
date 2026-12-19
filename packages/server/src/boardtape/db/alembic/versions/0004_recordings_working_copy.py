# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Record a recording's working copy: ``recordings.working_copy`` and ``working_copy_hash``.

Schema 0001 left out where a recording's downloaded audio is kept. Work
package 4.5 of the implementation plan adds it: the download job stores the
source audio in the work directory, and every render starts from that copy,
so a republish does not download again. ``working_copy`` is its path relative
to the work directory; ``working_copy_hash`` is the content hash recorded when
it was stored, so a copy that changed or was cut short is never built on
(PUB-11), and one that is gone can be reported as gone (REC-6).

Nothing wrote recordings before this revision, so both columns are NULL and
need no default. The downgrade loses only where the working copies are; the
files stay in the work directory.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("recordings", schema=None) as batch_op:
        batch_op.add_column(sa.Column("working_copy", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("working_copy_hash", sa.String(length=80), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("recordings", schema=None) as batch_op:
        batch_op.drop_column("working_copy_hash")
        batch_op.drop_column("working_copy")
