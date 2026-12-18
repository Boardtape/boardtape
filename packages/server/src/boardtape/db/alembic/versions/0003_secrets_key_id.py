# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Record which secrets key encrypted each secret: ``secrets.key_id``.

Schema 0001 left the secrets key's id out of the ``secrets`` table. Work
package 4.2 of the implementation plan adds it: ``boardtape.secrets`` writes
the id of the key that encrypted each value, so a secret written with another
key (a database restored without its data directory's ``secrets.key``) is
reported as one to set again, not as a value that failed to decrypt for no
reason, and so that a later release can rotate the key.

No released version has revision 0001, and nothing wrote secrets before this
revision, so the table is empty and the new column needs no default. The
downgrade loses only the ids.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("secrets", schema=None) as batch_op:
        batch_op.add_column(sa.Column("key_id", sa.String(length=64), nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("secrets", schema=None) as batch_op:
        batch_op.drop_column("key_id")
