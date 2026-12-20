# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Record which cancel took a job along: ``jobs.cancelled_with_id``.

PRD-0001 PIPE-1 says an operator's cancel of a step holds until the operator
retries that step, and issue #232 asks a retry to queue again only the jobs
that were cancelled along with the step retried. A cancel ends a queued job
with every queued job that waits on it (``JobBackend.cancel``), so a cancelled
job has to say which of the two it was: ``cancelled_with_id`` is the job whose
cancel took this one along, and NULL for a job that was cancelled itself, or
was never cancelled.

**Existing rows.** A cancel writes the job it ends and the jobs it takes along
in one transaction, with one ``finished_at``. So a cancelled job whose
``depends_on`` job was cancelled at that same instant was taken along by it,
and the job its cancel started from is found by walking up while that holds.
The upgrade fills in those rows; every other cancelled job keeps NULL, as an
operator's own cancel. The downgrade loses only which jobs were taken along.

**SQLite rebuilds the table** to add or drop a foreign key (batch mode). The
rebuilt table keeps ``AUTOINCREMENT``, and its counter in ``sqlite_sequence``
is put back afterwards: copying the rows would otherwise reset it to the
highest id left, and a purged job's id could be given out again.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-19
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


@contextmanager
def _altering_jobs() -> Iterator[Any]:
    """``batch_alter_table("jobs")``, keeping AUTOINCREMENT and its counter on SQLite."""
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    counter = "SELECT seq FROM sqlite_sequence WHERE name = 'jobs'"
    before = bind.execute(sa.text(counter)).scalar() if sqlite else None
    with op.batch_alter_table(
        "jobs", schema=None, table_kwargs={"sqlite_autoincrement": True}
    ) as batch_op:
        yield batch_op
    if sqlite and before is not None:
        after = bind.execute(sa.text(counter)).scalar() or 0
        bind.execute(sa.text("DELETE FROM sqlite_sequence WHERE name = 'jobs'"))
        bind.execute(
            sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES ('jobs', :seq)"),
            {"seq": max(before, after)},
        )


def upgrade() -> None:
    with _altering_jobs() as batch_op:
        batch_op.add_column(sa.Column("cancelled_with_id", ID, nullable=True))
        batch_op.create_index(
            batch_op.f("ix_jobs_cancelled_with_id"), ["cancelled_with_id"], unique=False
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_jobs_cancelled_with_id_jobs"),
            "jobs",
            ["cancelled_with_id"],
            ["id"],
            ondelete="SET NULL",
        )
    _fill_in_taken_along()


def _fill_in_taken_along() -> None:
    jobs = sa.table(
        "jobs",
        sa.column("id", ID),
        sa.column("status", sa.String()),
        sa.column("depends_on_id", ID),
        sa.column("finished_at", sa.DateTime(timezone=True)),
        sa.column("cancelled_with_id", ID),
    )
    bind = op.get_bind()
    rows = bind.execute(
        sa.select(jobs.c.id, jobs.c.depends_on_id, jobs.c.finished_at).where(
            jobs.c.status == "cancelled"
        )
    ).all()
    cancelled: dict[int, tuple[int | None, Any]] = {
        row.id: (row.depends_on_id, row.finished_at) for row in rows
    }
    for job_id, (parent, finished_at) in cancelled.items():
        root = None
        while parent in cancelled and cancelled[parent][1] == finished_at:
            root = parent
            parent = cancelled[parent][0]
        if root is not None:
            bind.execute(sa.update(jobs).where(jobs.c.id == job_id).values(cancelled_with_id=root))


def downgrade() -> None:
    with _altering_jobs() as batch_op:
        batch_op.drop_constraint(batch_op.f("fk_jobs_cancelled_with_id_jobs"), type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_jobs_cancelled_with_id"))
        batch_op.drop_column("cancelled_with_id")
