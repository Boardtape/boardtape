# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The items each subscription has seen (ADR-0031, #504).

Adds ``subscription_seen_items`` and changes no row: a subscription made
before this revision has none, and its first check afterwards builds its list
(``boardtape.pipeline.subscriptions``). The downgrade drops the table, and a
subscription then goes by its cursor alone again, as before.

Free of application imports, as every revision must be: ``ID`` is the models'
``Id`` type.

Revision ID: 0013
Revises: 0001
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Primary and foreign keys: BIGINT, but INTEGER on SQLite (the rowid alias).
ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "subscription_seen_items",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=False),
        sa.Column("subscription_id", ID, nullable=False),
        sa.Column("external_id", sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_subscription_seen_items_library_id_libraries"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id"],
            ["subscriptions.id"],
            name=op.f("fk_subscription_seen_items_subscription_id_subscriptions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subscription_seen_items")),
        sa.UniqueConstraint(
            "subscription_id",
            "external_id",
            name=op.f("uq_subscription_seen_items_subscription_id_external_id"),
        ),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("subscription_seen_items", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_subscription_seen_items_library_id"), ["library_id"], unique=False
        )


def downgrade() -> None:
    op.drop_table("subscription_seen_items")  # its index and constraints go with it
