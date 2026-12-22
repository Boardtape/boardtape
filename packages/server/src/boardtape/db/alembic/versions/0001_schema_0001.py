# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Schema 0001: every table of Phase 1 (docs/database.md describes them).

Written by autogenerate from ``boardtape.db.models`` and kept free of
application imports, as every revision must be. ``ID`` and ``JSON`` are the
models' ``Id`` and ``Json`` types; ``sa.DateTime(timezone=True)`` is their
``UTCDateTime``. Tables are created parents first and dropped children first.

Before ``0.1.0b1`` the alphas' revisions ``0002`` to ``0012`` were squashed
into this one (work package 7.8, the M1 schema policy), so it is the first
revision a database from ``0.1.0b1`` on runs, and the one it keeps. A column
those revisions added is still the last of its table, as they left it. Their
ids are retired: no revision may use them again, and a database at one of
them, or at the alphas' smaller ``0001``, is refused as an alpha's
(``boardtape.db.migrate.AlphaDatabaseError``).

The downgrade drops every table, and with them every row: going below 0001
is a reset, not a step back (CLI-3).

Revision ID: 0001
Revises: 0000
Create Date: 2026-12-18 (squashed 2026-12-21)
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | Sequence[str] | None = "0000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Primary and foreign keys: BIGINT, but INTEGER on SQLite (the rowid alias).
ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
#: JSON documents: JSONB on PostgreSQL.
JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

#: A column this revision has and the alphas' 0001 never had (it came with their
#: 0012): ``boardtape.db.migrate`` refuses a database at 0001 without it as an
#: alpha's. Keep it naming a column this revision creates.
SQUASH_MARK = ("deliveries", "player_name")

#: The rows ``uq_jobs_active_dedupe_key`` covers: active jobs with a dedupe key.
#: ``migrate --check`` does not compare an index's ``WHERE``; a test does.
ACTIVE_DEDUPE_KEY = "dedupe_key IS NOT NULL AND finished_at IS NULL"

#: Every table, parents first.
TABLES = (
    "users",
    "api_keys",
    "plugin_instances",
    "sessions",
    "libraries",
    "secrets",
    "audit_log",
    "invitations",
    "library_members",
    "player_targets",
    "subscriptions",
    "performances",
    "schedules",
    "jobs",
    "publications",
    "recordings",
    "deliveries",
    "job_logs",
    "publication_files",
    "tracklists",
)


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", ID, nullable=False),
        sa.Column("username", sa.String(length=255), nullable=True),
        sa.Column("display_name", sa.String(length=255), nullable=True),
        sa.Column("password_hash", sa.String(length=255), nullable=True),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("home_assistant_user_id", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.CheckConstraint(
            "username IS NOT NULL OR home_assistant_user_id IS NOT NULL",
            name=op.f("ck_users_identified"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_users_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("home_assistant_user_id", name=op.f("uq_users_home_assistant_user_id")),
        sa.UniqueConstraint("username", name=op.f("uq_users_username")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_users_created_by"), ["created_by"], unique=False)

    op.create_table(
        "api_keys",
        sa.Column("id", ID, nullable=False),
        sa.Column("user_id", ID, nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("key_hash", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", ID, nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_api_keys_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_api_keys_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_keys")),
        sa.UniqueConstraint("key_hash", name=op.f("uq_api_keys_key_hash")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("api_keys", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_api_keys_created_by"), ["created_by"], unique=False)
        batch_op.create_index(batch_op.f("ix_api_keys_user_id"), ["user_id"], unique=False)

    op.create_table(
        "plugin_instances",
        sa.Column("id", ID, nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("plugin", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "config",
            JSON,
            nullable=False,
        ),
        sa.Column(
            "last_health",
            JSON,
            nullable=True,
        ),
        sa.Column("health_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.Column("uid", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_plugin_instances_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_plugin_instances")),
        sa.UniqueConstraint("kind", "name", name=op.f("uq_plugin_instances_kind_name")),
        sa.UniqueConstraint("uid", name=op.f("uq_plugin_instances_uid")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("plugin_instances", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_plugin_instances_created_by"), ["created_by"], unique=False
        )

    op.create_table(
        "sessions",
        sa.Column("id", ID, nullable=False),
        sa.Column("user_id", ID, nullable=False),
        sa.Column("token_hash", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_sessions_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_sessions_token_hash")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("sessions", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_sessions_expires_at"), ["expires_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_sessions_user_id"), ["user_id"], unique=False)

    op.create_table(
        "libraries",
        sa.Column("id", ID, nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column(
            "storage_instance_id",
            ID,
            nullable=False,
        ),
        sa.Column("path_layout", sa.Text(), nullable=False),
        sa.Column("genre", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_libraries_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["storage_instance_id"],
            ["plugin_instances.id"],
            name=op.f("fk_libraries_storage_instance_id_plugin_instances"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_libraries")),
        sa.UniqueConstraint("name", name=op.f("uq_libraries_name")),
        sa.UniqueConstraint("storage_instance_id", name=op.f("uq_libraries_storage_instance_id")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("libraries", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_libraries_created_by"), ["created_by"], unique=False)

    op.create_table(
        "secrets",
        sa.Column("id", ID, nullable=False),
        sa.Column(
            "plugin_instance_id",
            ID,
            nullable=False,
        ),
        sa.Column("field", sa.String(length=255), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_secrets_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["plugin_instance_id"],
            ["plugin_instances.id"],
            name=op.f("fk_secrets_plugin_instance_id_plugin_instances"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_secrets")),
        sa.UniqueConstraint(
            "plugin_instance_id", "field", name=op.f("uq_secrets_plugin_instance_id_field")
        ),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("secrets", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_secrets_created_by"), ["created_by"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_secrets_plugin_instance_id"), ["plugin_instance_id"], unique=False
        )

    op.create_table(
        "audit_log",
        sa.Column("id", ID, nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_kind", sa.String(length=64), nullable=False),
        sa.Column("actor_user_id", ID, nullable=True),
        sa.Column("actor_api_key_id", ID, nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=64), nullable=True),
        sa.Column("target_id", sa.String(length=255), nullable=True),
        sa.Column("library_id", ID, nullable=True),
        sa.Column(
            "details",
            JSON,
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["actor_api_key_id"],
            ["api_keys.id"],
            name=op.f("fk_audit_log_actor_api_key_id_api_keys"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_audit_log_actor_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_audit_log_library_id_libraries"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("audit_log", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_audit_log_action"), ["action"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_audit_log_actor_user_id"), ["actor_user_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_audit_log_library_id"), ["library_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_audit_log_occurred_at"), ["occurred_at"], unique=False)

    op.create_table(
        "invitations",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=False),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("token_hash", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_by", ID, nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", ID, nullable=True),
        sa.ForeignKeyConstraint(
            ["accepted_by"],
            ["users.id"],
            name=op.f("fk_invitations_accepted_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_invitations_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_invitations_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invitations")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_invitations_token_hash")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("invitations", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_invitations_accepted_by"), ["accepted_by"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_invitations_created_by"), ["created_by"], unique=False)
        batch_op.create_index(batch_op.f("ix_invitations_library_id"), ["library_id"], unique=False)

    op.create_table(
        "library_members",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=False),
        sa.Column("user_id", ID, nullable=False),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_library_members_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_library_members_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_library_members_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_library_members")),
        sa.UniqueConstraint(
            "library_id", "user_id", name=op.f("uq_library_members_library_id_user_id")
        ),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("library_members", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_library_members_created_by"), ["created_by"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_library_members_library_id"), ["library_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_library_members_user_id"), ["user_id"], unique=False)

    op.create_table(
        "player_targets",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=False),
        sa.Column(
            "player_instance_id",
            ID,
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_player_targets_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_player_targets_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["player_instance_id"],
            ["plugin_instances.id"],
            name=op.f("fk_player_targets_player_instance_id_plugin_instances"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_player_targets")),
        sa.UniqueConstraint(
            "library_id",
            "player_instance_id",
            name=op.f("uq_player_targets_library_id_player_instance_id"),
        ),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("player_targets", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_player_targets_created_by"), ["created_by"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_player_targets_library_id"), ["library_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_player_targets_player_instance_id"), ["player_instance_id"], unique=False
        )

    op.create_table(
        "subscriptions",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=False),
        sa.Column(
            "source_instance_id",
            ID,
            nullable=False,
        ),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("source_kind", sa.String(length=64), nullable=False),
        sa.Column("external_id", sa.String(length=255), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("backfill", sa.String(length=64), nullable=False),
        sa.Column("backfill_count", sa.Integer(), nullable=True),
        sa.Column("cursor", sa.Text(), nullable=True),
        sa.Column("since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.Column("title_filter", sa.Text(), nullable=True),
        sa.Column("title_filter_mode", sa.String(length=64), nullable=True),
        sa.Column("baseline_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_subscriptions_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_subscriptions_library_id_libraries"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_instance_id"],
            ["plugin_instances.id"],
            name=op.f("fk_subscriptions_source_instance_id_plugin_instances"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subscriptions")),
        sa.UniqueConstraint(
            "library_id",
            "source",
            "source_kind",
            "external_id",
            name=op.f("uq_subscriptions_library_id_source_source_kind_external_id"),
        ),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("subscriptions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_subscriptions_created_by"), ["created_by"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_subscriptions_library_id"), ["library_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_subscriptions_source_instance_id"), ["source_instance_id"], unique=False
        )

    op.create_table(
        "performances",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=False),
        sa.Column("state", sa.String(length=64), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("performer", sa.Text(), nullable=True),
        sa.Column("performed_on", sa.Date(), nullable=True),
        sa.Column("subscription_id", ID, nullable=True),
        sa.Column("tracklist_chosen", sa.Boolean(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.Column("artwork", sa.Text(), nullable=True),
        sa.Column("artwork_hash", sa.String(length=80), nullable=True),
        sa.Column("performer_edited", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("source_performer", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_performances_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_performances_library_id_libraries"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id"],
            ["subscriptions.id"],
            name=op.f("fk_performances_subscription_id_subscriptions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_performances")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("performances", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_performances_created_by"), ["created_by"], unique=False
        )
        batch_op.create_index(
            "ix_performances_library_created", ["library_id", "created_at"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_performances_library_id"), ["library_id"], unique=False
        )
        batch_op.create_index(
            "ix_performances_library_state", ["library_id", "state"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_performances_subscription_id"), ["subscription_id"], unique=False
        )

    op.create_table(
        "schedules",
        sa.Column("id", ID, nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("library_id", ID, nullable=True),
        sa.Column("subscription_id", ID, nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("cron", sa.String(length=255), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "payload",
            JSON,
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_schedules_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_schedules_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id"],
            ["subscriptions.id"],
            name=op.f("fk_schedules_subscription_id_subscriptions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schedules")),
        sa.UniqueConstraint("subscription_id", name=op.f("uq_schedules_subscription_id")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("schedules", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_schedules_created_by"), ["created_by"], unique=False)
        batch_op.create_index("ix_schedules_due", ["enabled", "next_run_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_schedules_library_id"), ["library_id"], unique=False)

    op.create_table(
        "jobs",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=True),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("run_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dedupe_key", sa.String(length=255), nullable=True),
        sa.Column("depends_on_id", ID, nullable=True),
        sa.Column(
            "payload",
            JSON,
            nullable=False,
        ),
        sa.Column(
            "progress",
            JSON,
            nullable=True,
        ),
        sa.Column(
            "result",
            JSON,
            nullable=True,
        ),
        sa.Column(
            "error",
            JSON,
            nullable=True,
        ),
        sa.Column("lease_owner", sa.String(length=255), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("performance_id", ID, nullable=True),
        sa.Column("subscription_id", ID, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.Column("retried_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_with_id", ID, nullable=True),
        sa.ForeignKeyConstraint(
            ["cancelled_with_id"],
            ["jobs.id"],
            name=op.f("fk_jobs_cancelled_with_id_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_jobs_created_by_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["depends_on_id"],
            ["jobs.id"],
            name=op.f("fk_jobs_depends_on_id_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_jobs_library_id_libraries"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["performance_id"],
            ["performances.id"],
            name=op.f("fk_jobs_performance_id_performances"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id"],
            ["subscriptions.id"],
            name=op.f("fk_jobs_subscription_id_subscriptions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_jobs_cancelled_with_id"), ["cancelled_with_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_jobs_created_at"), ["created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_jobs_created_by"), ["created_by"], unique=False)
        batch_op.create_index(batch_op.f("ix_jobs_depends_on_id"), ["depends_on_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_jobs_finished_at"), ["finished_at"], unique=False)
        batch_op.create_index("ix_jobs_lease", ["status", "run_after", "priority"], unique=False)
        batch_op.create_index(batch_op.f("ix_jobs_library_id"), ["library_id"], unique=False)
        batch_op.create_index(
            "ix_jobs_performance_kind", ["performance_id", "kind", "created_at"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_jobs_subscription_id"), ["subscription_id"], unique=False
        )
        batch_op.create_index(
            "uq_jobs_active_dedupe_key",
            ["dedupe_key"],
            unique=True,
            sqlite_where=sa.text(ACTIVE_DEDUPE_KEY),
            postgresql_where=sa.text(ACTIVE_DEDUPE_KEY),
        )

    op.create_table(
        "publications",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=False),
        sa.Column("performance_id", ID, nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_publications_library_id_libraries"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["performance_id"],
            ["performances.id"],
            name=op.f("fk_publications_performance_id_performances"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_publications")),
        sa.UniqueConstraint("performance_id", name=op.f("uq_publications_performance_id")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("publications", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_publications_library_id"), ["library_id"], unique=False
        )

    op.create_table(
        "recordings",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=False),
        sa.Column("performance_id", ID, nullable=False),
        sa.Column("origin", sa.String(length=64), nullable=False),
        sa.Column(
            "source_instance_id",
            ID,
            nullable=True,
        ),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("source_kind", sa.String(length=64), nullable=False),
        sa.Column("external_id", sa.String(length=255), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("import_path", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.BigInteger(), nullable=True),
        sa.Column(
            "metadata",
            JSON,
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.Column("working_copy", sa.Text(), nullable=True),
        sa.Column("working_copy_hash", sa.String(length=80), nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_recordings_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_recordings_library_id_libraries"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["performance_id"],
            ["performances.id"],
            name=op.f("fk_recordings_performance_id_performances"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_instance_id"],
            ["plugin_instances.id"],
            name=op.f("fk_recordings_source_instance_id_plugin_instances"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recordings")),
        sa.UniqueConstraint(
            "library_id",
            "source",
            "source_kind",
            "external_id",
            name=op.f("uq_recordings_library_id_source_source_kind_external_id"),
        ),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("recordings", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_recordings_created_by"), ["created_by"], unique=False)
        batch_op.create_index(batch_op.f("ix_recordings_library_id"), ["library_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_recordings_performance_id"), ["performance_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_recordings_source_instance_id"), ["source_instance_id"], unique=False
        )

    op.create_table(
        "deliveries",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=False),
        sa.Column("publication_id", ID, nullable=True),
        sa.Column(
            "player_instance_id",
            ID,
            nullable=True,
        ),
        sa.Column("job_id", ID, nullable=True),
        sa.Column("event", sa.String(length=64), nullable=False),
        sa.Column(
            "change",
            JSON,
            nullable=False,
        ),
        sa.Column("status", sa.String(length=64), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("retryable", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("player_name", sa.String(length=255), nullable=True),
        sa.CheckConstraint(
            "player_instance_id IS NOT NULL OR player_name IS NOT NULL",
            name=op.f("ck_deliveries_player_known"),
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_deliveries_job_id_jobs"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_deliveries_library_id_libraries"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["player_instance_id"],
            ["plugin_instances.id"],
            name=op.f("fk_deliveries_player_instance_id_plugin_instances"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["publication_id"],
            ["publications.id"],
            name=op.f("fk_deliveries_publication_id_publications"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deliveries")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("deliveries", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_deliveries_job_id"), ["job_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_deliveries_library_id"), ["library_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_deliveries_player_instance_id"), ["player_instance_id"], unique=False
        )
        batch_op.create_index(
            "ix_deliveries_publication_created", ["publication_id", "created_at"], unique=False
        )

    op.create_table(
        "job_logs",
        sa.Column("id", ID, nullable=False),
        sa.Column("job_id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("logged_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("level", sa.String(length=64), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=True),
        sa.Column("hint", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_job_logs_job_id_jobs"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_job_logs_library_id_libraries"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_logs")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("job_logs", schema=None) as batch_op:
        batch_op.create_index("ix_job_logs_job_id_id", ["job_id", "id"], unique=False)
        batch_op.create_index(batch_op.f("ix_job_logs_library_id"), ["library_id"], unique=False)

    op.create_table(
        "publication_files",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=False),
        sa.Column("publication_id", ID, nullable=False),
        sa.Column("rendition", sa.String(length=64), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("key_folded", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=80), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trash_key", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_publication_files_library_id_libraries"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["publication_id"],
            ["publications.id"],
            name=op.f("fk_publication_files_publication_id_publications"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_publication_files")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("publication_files", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_publication_files_library_id"), ["library_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_publication_files_publication_id"), ["publication_id"], unique=False
        )
        batch_op.create_index(
            "uq_publication_files_key",
            ["library_id", "key_folded"],
            unique=True,
            sqlite_where=sa.text("status <> 'trashed'"),
            postgresql_where=sa.text("status <> 'trashed'"),
        )

    op.create_table(
        "tracklists",
        sa.Column("id", ID, nullable=False),
        sa.Column("library_id", ID, nullable=False),
        sa.Column("performance_id", ID, nullable=False),
        sa.Column("recording_id", ID, nullable=True),
        sa.Column("provider", sa.String(length=255), nullable=False),
        sa.Column("provider_ref", sa.Text(), nullable=True),
        sa.Column("origin", sa.String(length=64), nullable=False),
        sa.Column("edited_from_id", ID, nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("timed", sa.Boolean(), nullable=False),
        sa.Column(
            "candidate",
            JSON,
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", ID, nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_tracklists_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["edited_from_id"],
            ["tracklists.id"],
            name=op.f("fk_tracklists_edited_from_id_tracklists"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_tracklists_library_id_libraries"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["performance_id"],
            ["performances.id"],
            name=op.f("fk_tracklists_performance_id_performances"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["recording_id"],
            ["recordings.id"],
            name=op.f("fk_tracklists_recording_id_recordings"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tracklists")),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("tracklists", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_tracklists_created_by"), ["created_by"], unique=False)
        batch_op.create_index(batch_op.f("ix_tracklists_library_id"), ["library_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_tracklists_performance_id"), ["performance_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_tracklists_recording_id"), ["recording_id"], unique=False
        )
        batch_op.create_index(
            "uq_tracklists_active",
            ["performance_id"],
            unique=True,
            sqlite_where=sa.text("is_active"),
            postgresql_where=sa.text("is_active"),
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)  # its indexes and constraints go with it
