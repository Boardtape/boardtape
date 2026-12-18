# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Make ``jobs.dedupe_key`` unique among active jobs.

Replaces schema 0001's plain index on ``jobs.dedupe_key`` with the partial
unique index ``uq_jobs_active_dedupe_key``: at most one job that has not
finished (``finished_at`` is NULL) may hold a given key. Finished jobs keep
their keys, as many as there are. Work package 3.1 of the implementation plan
decides this; ``boardtape.jobs.db_backend`` relies on it.

No released version has revision 0001, and nothing wrote jobs before this
revision, so no database can hold two active jobs with one key. The downgrade
loses nothing.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The rows the index covers: active jobs with a dedupe key.
ACTIVE_DEDUPE_KEY = "dedupe_key IS NOT NULL AND finished_at IS NULL"


def upgrade() -> None:
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_jobs_dedupe_key"))
        batch_op.create_index(
            "uq_jobs_active_dedupe_key",
            ["dedupe_key"],
            unique=True,
            sqlite_where=sa.text(ACTIVE_DEDUPE_KEY),
            postgresql_where=sa.text(ACTIVE_DEDUPE_KEY),
        )


def downgrade() -> None:
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.drop_index("uq_jobs_active_dedupe_key")
        batch_op.create_index(batch_op.f("ix_jobs_dedupe_key"), ["dedupe_key"], unique=False)
