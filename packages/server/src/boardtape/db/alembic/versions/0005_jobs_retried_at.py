# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Record when an operator last retried a job: ``jobs.retried_at``.

Work package 6.9 of the implementation plan makes a cancelled pipeline step
hold its performance until an operator retries that step (PRD-0001 PIPE-1,
revision 12). A step that succeeds queues the steps after it only when it was
itself retried, so the job has to say whether, and when, it was: the job
backend's ``retry`` sets ``retried_at`` each time it queues a failed or
cancelled job again. A step cancelled after that time still holds.

Every job before this revision is NULL: none of them says it was retried.
The downgrade loses only when jobs were retried.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("retried_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.drop_column("retried_at")
