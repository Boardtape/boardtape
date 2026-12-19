# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A subscription's title filter, and when its first run took its baseline.

Work package 6.4 of the implementation plan builds subscriptions on the
``subscriptions`` table of schema 0001, which has no room for two things:

- SUB-7's filter on the item title: ``title_filter`` is the text to look for,
  and ``title_filter_mode`` says whether an item whose title contains it is
  the only kind queued (``include``) or is never queued (``exclude``). Both
  are NULL for a subscription without a filter.
- ``baseline_at``: when the subscription's first successful run applied the
  backfill choice of SUB-2. Until then every run is a first run; afterwards
  every item a run finds is new. ``cursor`` cannot say this alone: a playlist
  that was empty when its subscription was created leaves it NULL.

Nothing wrote subscriptions before this revision, so the three columns are
NULL and need no default. The downgrade loses the filters.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("subscriptions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("title_filter", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("title_filter_mode", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("baseline_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("subscriptions", schema=None) as batch_op:
        batch_op.drop_column("baseline_at")
        batch_op.drop_column("title_filter_mode")
        batch_op.drop_column("title_filter")
