# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The ORM models: schema 0001 and revision 0013 (``docs/database.md`` describes every table).

Conventions, the same on every table:

- **Ids** are integers, ``BIGINT`` on PostgreSQL and SQLite's ``INTEGER PRIMARY
  KEY AUTOINCREMENT``, so an id is never reused after its row is deleted (a
  purged performance, a job past retention) and a stale link can never name a
  different row.
- **Timestamps** are ``UTCDateTime`` (ADR-0017): stored in UTC, read back aware.
  Defaults are ``utcnow()``, never a naive ``datetime.now()``.
- **Stored values are open strings** (the core's side of ADR-0007): a state, a
  status, a kind or a role is a ``String(64)`` with no ``CHECK`` on its values,
  so a release that adds a value can be rolled back without a restore. The
  known values are the ``StrEnum`` constants below; readers keep a value they
  don't know and treat it as "other".
- **Durations are milliseconds** (``*_ms``) and absent values are ``NULL``,
  never ``""`` (ADR-0008).
- **``library_id``** is on every row that belongs to a library (ADR-0003).
  It is ``NULL`` only on a job (and its ``job_logs``), a schedule or an audit
  entry that is about no library, such as a plugin health check.
- **``created_by``** is on every row a person's action creates (ADR-0003). It
  is ``NULL`` when no person did: the CLI, the scheduler, a subscription run.
  Deleting a user keeps the rows and clears it.
- **No default lives in the database:** every default is set in Python, so the
  models and the migrations are the only two places that define the schema.
"""

from __future__ import annotations

import datetime as dt
import secrets
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

from .types import UTCDateTime

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

#: Every primary and foreign key. ``INTEGER`` on SQLite, where only that exact
#: type is an alias of the rowid (and can be ``AUTOINCREMENT``).
Id = BigInteger().with_variant(Integer(), "sqlite")
#: A JSON document: ``JSONB`` on PostgreSQL, JSON text on SQLite.
Json = JSON().with_variant(JSONB(), "postgresql")
#: An open stored value (ADR-0007): a state, status, kind, role or action.
Value = String(64)
#: A short, untrusted display string: a name, a username.
Name = String(255)


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _random_id() -> str:
    """128 random bits, as 32 lowercase hexadecimal digits."""
    return secrets.token_hex(16)


def _table_args(*items: Any) -> tuple[Any, ...]:
    """``__table_args__`` with the options every table shares."""
    return (*items, {"sqlite_autoincrement": True})


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    id: Mapped[int] = mapped_column(Id, primary_key=True, sort_order=-100)
    #: Inherited by every table that declares no arguments of its own.
    __table_args__: Any = _table_args()


# ---------------------------------------------------------------- known values


class Role(StrEnum):
    """``users.role``, ``library_members.role``, ``invitations.role`` (ADR-0003)."""

    ADMIN = "admin"  # users.role: the only instance role in v0.1
    OWNER = "owner"  # the library roles below arrive in Phase 2
    EDITOR = "editor"
    CONTRIBUTOR = "contributor"
    VIEWER = "viewer"


class PerformanceState(StrEnum):
    """``performances.state``: the one visible state of PIPE-1."""

    QUEUED = "queued"
    DOWNLOADING = "downloading"
    PROCESSING = "processing"
    PUBLISHED = "published"
    NEEDS_ATTENTION = "needs_attention"
    DELETED = "deleted"


class JobStatus(StrEnum):
    """``jobs.status`` (ADR-0002). A job waiting on ``depends_on_id`` is still queued."""

    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PluginKind(StrEnum):
    """``plugin_instances.kind``: the four entry-point groups (ADR-0001)."""

    SOURCE = "source"
    SETLIST = "setlist"
    STORAGE = "storage"
    PLAYER = "player"


class TracklistOrigin(StrEnum):
    """``tracklists.origin``, in the order SET-2 prefers them."""

    IMPORT = "import"  # the operator imported it: the bookmarklet or a file
    EDIT = "edit"  # the operator saved an edit of another tracklist (SET-7)
    SOURCE_CHAPTERS = "source_chapters"  # e.g. YouTube chapters (SET-3)
    SOURCE_DESCRIPTION = "source_description"  # timestamps in the description


class FileStatus(StrEnum):
    """``publication_files.status``: what the last reconciliation found (REC-1)."""

    UNCHECKED = "unchecked"
    UNCHANGED = "unchanged"
    MISSING = "missing"
    CHANGED = "changed"
    CONFLICTING = "conflicting"
    TRASHED = "trashed"  # moved into the library's trash with its performance (REC-7)


class DeliveryStatus(StrEnum):
    """``deliveries.status``: one player target's result for one change (PLY-2)."""

    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"


# ---------------------------------------------------------------- shared columns


class _Timestamps:
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow, sort_order=90)
    updated_at: Mapped[dt.datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow, sort_order=91
    )


class _CreatedBy:
    @declared_attr
    def created_by(cls) -> Mapped[int | None]:
        return mapped_column(
            Id, ForeignKey("users.id", ondelete="SET NULL"), index=True, sort_order=100
        )


class _Library:
    """A row that belongs to one library. Deleting a library is refused while it has any."""

    @declared_attr
    def library_id(cls) -> Mapped[int]:
        return mapped_column(
            Id, ForeignKey("libraries.id", ondelete="RESTRICT"), index=True, sort_order=-50
        )


class _LibraryChild:
    """A row that exists only as part of its library, and goes with it."""

    @declared_attr
    def library_id(cls) -> Mapped[int]:
        return mapped_column(
            Id, ForeignKey("libraries.id", ondelete="CASCADE"), index=True, sort_order=-50
        )


# ---------------------------------------------------------------- accounts (ADR-0003)


class User(_Timestamps, _CreatedBy, Base):
    """A person. Signs in with a username and password, or through Home Assistant.

    ``home_assistant_user_id`` links a user that Home Assistant's sign-in
    created (ADR-0023 decision 15, HA-8): such a user has no username and no
    password, and ``display_name`` comes from ``X-Remote-User-Display-Name``.
    """

    __tablename__ = "users"
    __table_args__ = _table_args(
        CheckConstraint(
            "username IS NOT NULL OR home_assistant_user_id IS NOT NULL", name="identified"
        ),
    )

    username: Mapped[str | None] = mapped_column(Name, unique=True)
    display_name: Mapped[str | None] = mapped_column(Name)
    #: Argon2id, through pwdlib (ADR-0003). NULL: no password sign-in.
    password_hash: Mapped[str | None] = mapped_column(Name)
    role: Mapped[str] = mapped_column(Value, default=Role.ADMIN)
    home_assistant_user_id: Mapped[str | None] = mapped_column(Name, unique=True)


class Session(Base):
    """A Boardtape sign-in (AUTH-4). Only the token's hash is stored; ``user_id`` made it."""

    __tablename__ = "sessions"

    user_id: Mapped[int] = mapped_column(Id, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(Name, unique=True)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_used_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    #: The absolute end (30 days); idleness (7 days) is measured from last_used_at.
    expires_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), index=True)


class ApiKey(_CreatedBy, Base):
    """An API key (AUTH-7): acts as ``user_id``, capped at that user's role. Stored as a hash."""

    __tablename__ = "api_keys"

    user_id: Mapped[int] = mapped_column(Id, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(Name)
    key_hash: Mapped[str] = mapped_column(Name, unique=True)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_used_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    revoked_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())


class Library(_Timestamps, _CreatedBy, Base):
    """A library (LIB-1): a name, a storage instance, a path layout, a genre, player targets."""

    __tablename__ = "libraries"

    name: Mapped[str] = mapped_column(Name, unique=True)
    #: A storage instance holds one library: its marker file names it (LIB-3, ADR-0020).
    storage_instance_id: Mapped[int] = mapped_column(
        Id, ForeignKey("plugin_instances.id", ondelete="RESTRICT"), unique=True
    )
    #: The path template (PUB-6), over its documented fields.
    path_layout: Mapped[str] = mapped_column(
        Text, default="{performer}/{date} {title}/{performer} - {title}.m4a"
    )
    #: Written to tags and CUE files (LIB-2).
    genre: Mapped[str] = mapped_column(Name, default="DJ Set")


class LibraryMember(_LibraryChild, _CreatedBy, Base):
    """A user's role in one library. Phase 2 (ADR-0003); empty in v0.1."""

    __tablename__ = "library_members"
    __table_args__ = _table_args(UniqueConstraint("library_id", "user_id"))

    user_id: Mapped[int] = mapped_column(Id, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(Value)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Invitation(_LibraryChild, _CreatedBy, Base):
    """A one-time link to join a library with a role. Phase 2 (ADR-0003); empty in v0.1."""

    __tablename__ = "invitations"

    role: Mapped[str] = mapped_column(Value)
    token_hash: Mapped[str] = mapped_column(Name, unique=True)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    expires_at: Mapped[dt.datetime] = mapped_column(UTCDateTime())
    accepted_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    accepted_by: Mapped[int | None] = mapped_column(
        Id, ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    revoked_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())


class AuditEntry(Base):
    """One audited action (AUTH-8): the actor, the action, the target and the time.

    ``actor_kind`` says who acted: ``user`` (``actor_user_id``, with
    ``actor_api_key_id`` when through a key), ``cli`` (access to the data
    directory, CLI-5), ``setup`` (the setup wizard), ``system``, or
    ``anonymous`` (nobody signed in: a failed sign-in). ``boardtape.auth.audit``
    writes them. ``details`` never holds a secret (SEC-7).
    ``library_id`` is set when the target is in a library, and cleared if it is deleted.
    Entries are never removed: ``plugins.defaults`` depends on that (``auth.audit``).
    """

    __tablename__ = "audit_log"

    occurred_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    actor_kind: Mapped[str] = mapped_column(Value)
    actor_user_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    actor_api_key_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("api_keys.id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(Value, index=True)
    target_type: Mapped[str | None] = mapped_column(Value)
    target_id: Mapped[str | None] = mapped_column(Name)
    library_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("libraries.id", ondelete="SET NULL"), index=True
    )
    details: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)


# ---------------------------------------------------------------- plugins and secrets


class PluginInstance(_Timestamps, _CreatedBy, Base):
    """One configured use of a plugin (CFG-3 to CFG-5). Instance-wide, never library-scoped.

    ``config`` holds the validated, non-secret settings; secret fields live in
    ``secrets`` (CFG-6). ``last_health`` is the last ``PluginHealth`` result.
    ``uid`` is what the plugin knows the instance by
    (``PluginContext.instance_id``), and what a library's marker names: random,
    so that no two installations' instances share one (ADR-0027). It never
    changes.
    """

    __tablename__ = "plugin_instances"
    __table_args__ = _table_args(UniqueConstraint("kind", "name"), UniqueConstraint("uid"))

    uid: Mapped[str] = mapped_column(String(32), default=_random_id)
    kind: Mapped[str] = mapped_column(Value)
    #: The plugin's entry-point name in its group, e.g. ``youtube``.
    plugin: Mapped[str] = mapped_column(Name)
    name: Mapped[str] = mapped_column(Name)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    config: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    last_health: Mapped[dict[str, Any] | None] = mapped_column(Json)
    health_checked_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())


class Secret(_Timestamps, _CreatedBy, Base):
    """The value of one secret field of a plugin instance, encrypted (CFG-6).

    ``ciphertext`` is unreadable without the secrets key, which is not in the
    database: a copy of the database alone reveals no secret. ``key_id`` names
    the key that encrypted it (``boardtape.secrets``).
    """

    __tablename__ = "secrets"
    __table_args__ = _table_args(UniqueConstraint("plugin_instance_id", "field"))

    plugin_instance_id: Mapped[int] = mapped_column(
        Id, ForeignKey("plugin_instances.id", ondelete="CASCADE"), index=True
    )
    field: Mapped[str] = mapped_column(Name)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    #: The id of the secrets key that encrypted ``ciphertext``: ``SecretsKey.key_id``.
    key_id: Mapped[str] = mapped_column(Value)


class PlayerTarget(_LibraryChild, _CreatedBy, Base):
    """A player plugin instance that a library notifies after publication (LIB-1, PLY-1)."""

    __tablename__ = "player_targets"
    __table_args__ = _table_args(UniqueConstraint("library_id", "player_instance_id"))

    player_instance_id: Mapped[int] = mapped_column(
        Id, ForeignKey("plugin_instances.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)


# ---------------------------------------------------------------- jobs (ADR-0002)

#: The rows ``uq_jobs_active_dedupe_key`` covers: active jobs with a dedupe key.
ACTIVE_DEDUPE_KEY = "dedupe_key IS NOT NULL AND finished_at IS NULL"


class Job(_CreatedBy, Base):
    """A durable unit of background work (ADR-0002).

    ``created_at`` is when it was queued. ``progress`` is the latest progress
    report (fraction, stage, message, done, total); ``error`` is
    ``boardtape.errors.ErrorFields``. Leasing and every write for a running job
    are fenced on ``lease_owner``, ``status`` and ``lease_expires_at``
    (``boardtape.jobs.db_backend``). ``library_id`` is NULL for a job about no
    library.

    A job is *active* until it finishes: ``finished_at`` is NULL exactly while
    its status is queued, running or cancelling. At most one active job has a
    given ``dedupe_key`` (``uq_jobs_active_dedupe_key``), so enqueueing the same
    work twice returns the job already queued (PIPE-3). The predicate names
    ``finished_at``, not the statuses, so a status a later release adds needs no
    change to the index.
    """

    __tablename__ = "jobs"
    __table_args__ = _table_args(
        Index("ix_jobs_lease", "status", "run_after", "priority"),
        Index("ix_jobs_performance_kind", "performance_id", "kind", "created_at"),
        Index(
            "uq_jobs_active_dedupe_key",
            "dedupe_key",
            unique=True,
            sqlite_where=text(ACTIVE_DEDUPE_KEY),
            postgresql_where=text(ACTIVE_DEDUPE_KEY),
        ),
    )

    library_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("libraries.id", ondelete="RESTRICT"), index=True
    )
    kind: Mapped[str] = mapped_column(Value)
    status: Mapped[str] = mapped_column(Value, default=JobStatus.QUEUED)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    run_after: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    dedupe_key: Mapped[str | None] = mapped_column(Name)
    #: ADR-0002's ``depends_on``: the job this one waits for.
    depends_on_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("jobs.id", ondelete="SET NULL"), index=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    progress: Mapped[dict[str, Any] | None] = mapped_column(Json)
    result: Mapped[dict[str, Any] | None] = mapped_column(Json)
    error: Mapped[dict[str, Any] | None] = mapped_column(Json)
    lease_owner: Mapped[str | None] = mapped_column(Name)
    lease_expires_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    heartbeat_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    #: When an operator last queued it again after it failed or was cancelled
    #: (``JobBackend.retry``); NULL if never.
    retried_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    #: The job whose cancel took this one along, as one queued behind it
    #: (``JobBackend.cancel``); NULL for a job cancelled itself, or not
    #: cancelled.
    cancelled_with_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("jobs.id", ondelete="SET NULL"), index=True
    )
    #: What the job is about, for Activity's links (ACT-1).
    performance_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("performances.id", ondelete="SET NULL")
    )
    subscription_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("subscriptions.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    started_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    finished_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime(), index=True)
    updated_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class JobLog(Base):
    """One line of a job's log, redacted before it is written (ACT-3, SEC-7).

    A warning carries its ``code`` and ``hint``. ``library_id`` is the job's.
    """

    __tablename__ = "job_logs"
    __table_args__ = _table_args(Index("ix_job_logs_job_id_id", "job_id", "id"))

    job_id: Mapped[int] = mapped_column(Id, ForeignKey("jobs.id", ondelete="CASCADE"))
    library_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("libraries.id", ondelete="RESTRICT"), index=True
    )
    attempt: Mapped[int] = mapped_column(Integer)
    logged_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    level: Mapped[str] = mapped_column(Value)
    message: Mapped[str] = mapped_column(Text)
    code: Mapped[str | None] = mapped_column(Value)
    hint: Mapped[str | None] = mapped_column(Text)


class Schedule(_Timestamps, _CreatedBy, Base):
    """A recurring run for the scheduler's tick (ADR-0002, SUB-1, REC-9).

    ``kind`` says what runs: a subscription's discovery, a library's check.
    ``enabled`` false pauses it (SUB-4). ``cron`` is the expression a preset
    stands for, evaluated in ``timezone``.
    """

    __tablename__ = "schedules"
    __table_args__ = _table_args(Index("ix_schedules_due", "enabled", "next_run_at"))

    kind: Mapped[str] = mapped_column(Value)
    library_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("libraries.id", ondelete="CASCADE"), index=True
    )
    subscription_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("subscriptions.id", ondelete="CASCADE"), unique=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    cron: Mapped[str] = mapped_column(Name)
    timezone: Mapped[str] = mapped_column(Value, default="UTC")
    next_run_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    last_run_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    payload: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)


# ---------------------------------------------------------------- the archive


class Subscription(_Library, _Timestamps, _CreatedBy, Base):
    """A playlist or channel that yields source items over time (SUB-1 to SUB-7).

    ``source``, ``source_kind``, ``external_id`` and ``source_url`` are the
    SDK's ``SourceRef``; ``cursor`` and ``since`` are what discovery stores
    between runs (ADR-0012): the cursor is a hint for the source, and
    ``subscription_seen_items`` says what a run has dealt with (ADR-0031).
    ``backfill`` is the choice of SUB-2: ``new``,
    ``recent`` (with ``backfill_count``) or ``all``; ``baseline_at`` is when
    the first successful run applied it. ``title_filter``
    and ``title_filter_mode`` (``include`` or ``exclude``) are SUB-7's filter
    on the item title, NULL for none. The schedule is in
    ``schedules``. Deleting a subscription keeps its performances (SUB-4).
    """

    __tablename__ = "subscriptions"
    __table_args__ = _table_args(
        UniqueConstraint("library_id", "source", "source_kind", "external_id"),
    )

    source_instance_id: Mapped[int] = mapped_column(
        Id, ForeignKey("plugin_instances.id", ondelete="RESTRICT"), index=True
    )
    source: Mapped[str] = mapped_column(Value)
    source_kind: Mapped[str] = mapped_column(Value)
    external_id: Mapped[str] = mapped_column(Name)
    source_url: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    backfill: Mapped[str] = mapped_column(Value, default="new")
    backfill_count: Mapped[int | None] = mapped_column(Integer)
    cursor: Mapped[str | None] = mapped_column(Text)
    since: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    title_filter: Mapped[str | None] = mapped_column(Text)
    title_filter_mode: Mapped[str | None] = mapped_column(Value)
    baseline_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())


class SubscriptionSeenItem(_Library, Base):
    """An item a subscription has seen, so that no later check takes it for new (ADR-0031).

    ``library_id`` is the subscription's (ADR-0003), and ``external_id`` the
    item's id at its source, as ``recordings.external_id`` is. A check records
    an item once it has queued it, found it in the library, or left it out by
    the title filter or the backfill choice; never a live or upcoming one,
    which a later check adds once it has ended (ING-5). The row holds nothing
    else about the item: no title, address or date. It stays when the item
    leaves the library, so that the subscription does not add it again, and
    goes with the subscription.
    """

    __tablename__ = "subscription_seen_items"
    __table_args__ = _table_args(UniqueConstraint("subscription_id", "external_id"))

    subscription_id: Mapped[int] = mapped_column(
        Id, ForeignKey("subscriptions.id", ondelete="CASCADE")
    )
    external_id: Mapped[str] = mapped_column(Name)


def _given_performer(context: Any) -> Any:
    """A new performance's ``source_performer``: the ``performer`` it was created with."""
    return context.get_current_parameters().get("performer")


class Performance(_Library, _Timestamps, _CreatedBy, Base):
    """One recorded event, the unit the Archive lists (ARC-1).

    ``state`` is PIPE-1's one visible state; a failed step's job is the
    performance's latest failed job of that kind (``jobs.performance_id``).
    ``title``, ``performer`` and ``performed_on`` start as the source's and are
    the operator's once edited (PUB-5). Until the operator edits it, the
    performer is the active tracklist's when that names one, otherwise the
    source's (``boardtape.pipeline.performer``): ``performer_edited`` says the
    operator set it, and ``source_performer`` keeps the source's, or an
    import's, so that it comes back when no tracklist names one.
    ``tracklist_chosen`` is true once the
    operator has picked or edited the active tracklist (SET-2). ``deleted_at``
    is when it moved to the trash (REC-7), for the 30 days of REC-8.

    ``artwork`` is the image the operator uploaded to replace the source's
    thumbnail as the cover (PUB-3), as a path inside the data directory, and
    ``artwork_hash`` that file's content hash, recorded when it was put there.
    Both are NULL while the cover comes from the source's thumbnail. The image
    outlasts every publish, as the working copy does, and goes when the
    performance is purged (REC-8).
    """

    __tablename__ = "performances"
    __table_args__ = _table_args(
        Index("ix_performances_library_state", "library_id", "state"),
        Index("ix_performances_library_created", "library_id", "created_at"),
    )

    state: Mapped[str] = mapped_column(Value, default=PerformanceState.QUEUED)
    title: Mapped[str | None] = mapped_column(Text)
    performer: Mapped[str | None] = mapped_column(Text)
    #: True once the operator has set the performer; a cleared one is theirs no longer.
    performer_edited: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    #: The performer the source's metadata, or an import, gave; by default the first ``performer``.
    source_performer: Mapped[str | None] = mapped_column(Text, default=_given_performer)
    performed_on: Mapped[dt.date | None] = mapped_column(Date)
    subscription_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("subscriptions.id", ondelete="SET NULL"), index=True
    )
    tracklist_chosen: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    artwork: Mapped[str | None] = mapped_column(Text)
    artwork_hash: Mapped[str | None] = mapped_column(String(80))


class Recording(_Library, _Timestamps, _CreatedBy, Base):
    """The audio of a performance, with the source item it came from (PRD section 7).

    ``source``, ``source_kind``, ``external_id`` and ``source_url`` are the
    source item's ``SourceRef``: the same item is in a library at most once
    (PIPE-3). An imported file has them too, from its name (IMP-1);
    ``origin`` is ``download`` or ``import``. ``metadata`` is the source's
    ``SourceMetadata`` as fetched, ``provider_data`` included (ADR-0012, SET-3).

    ``working_copy`` is where the recording's source audio is kept once it has
    been downloaded, relative to the work directory, and ``working_copy_hash``
    its content hash, recorded when it was put there. Every
    render starts from it, so a republish needs no new download; a working copy
    that is gone, or no longer has its hash, is gone (REC-6, PUB-11).
    """

    __tablename__ = "recordings"
    __table_args__ = _table_args(
        UniqueConstraint("library_id", "source", "source_kind", "external_id"),
    )

    performance_id: Mapped[int] = mapped_column(
        Id, ForeignKey("performances.id", ondelete="CASCADE"), index=True
    )
    origin: Mapped[str] = mapped_column(Value)
    source_instance_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("plugin_instances.id", ondelete="SET NULL"), index=True
    )
    source: Mapped[str] = mapped_column(Value)
    source_kind: Mapped[str] = mapped_column(Value)
    external_id: Mapped[str] = mapped_column(Name)
    source_url: Mapped[str | None] = mapped_column(Text)
    #: Where an import came from, as the import root sees it (IMP-1, IMP-3).
    import_path: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    metadata_: Mapped[dict[str, Any] | None] = mapped_column("metadata", Json)
    #: The downloaded audio, relative to ``work_dir`` (REC-6). NULL until downloaded.
    working_copy: Mapped[str | None] = mapped_column(Text)
    #: ``sha256:`` and 64 hex digits: the working copy's content when it was stored.
    working_copy_hash: Mapped[str | None] = mapped_column(String(80))


class Tracklist(_Library, _CreatedBy, Base):
    """One provider's tracklist for a performance (SET-1): one per provider and import.

    ``candidate`` is the SDK's ``SetlistCandidate`` as validated.
    ``row_count`` and ``timed`` are kept for the Archive (SET-1). At most one
    tracklist of a performance is active (``uq_tracklists_active``); the
    pipeline keeps exactly one active while there are any. An edit is a new
    tracklist whose ``edited_from_id`` is the original, which is kept (SET-7).
    ``created_at`` is when it was imported.
    """

    __tablename__ = "tracklists"
    __table_args__ = _table_args(
        Index(
            "uq_tracklists_active",
            "performance_id",
            unique=True,
            sqlite_where=text("is_active"),
            postgresql_where=text("is_active"),
        ),
    )

    performance_id: Mapped[int] = mapped_column(
        Id, ForeignKey("performances.id", ondelete="CASCADE"), index=True
    )
    recording_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("recordings.id", ondelete="SET NULL"), index=True
    )
    provider: Mapped[str] = mapped_column(Name)
    provider_ref: Mapped[str | None] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(Value)
    edited_from_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("tracklists.id", ondelete="SET NULL")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    row_count: Mapped[int] = mapped_column(Integer)
    timed: Mapped[bool] = mapped_column(Boolean)
    candidate: Mapped[dict[str, Any]] = mapped_column(Json)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Publication(_Library, _Timestamps, Base):
    """A performance's renditions at their paths in its library (PRD section 7).

    One per performance. Its files are ``publication_files``; its player
    results are ``deliveries``. ``checked_at`` is the last reconciliation (ARC-3).
    """

    __tablename__ = "publications"

    performance_id: Mapped[int] = mapped_column(
        Id, ForeignKey("performances.id", ondelete="CASCADE"), unique=True
    )
    published_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    checked_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())


class PublicationFile(_Library, _Timestamps, Base):
    """One published file: its storage key in the library and its recorded hash.

    ``key_folded`` is the key case-folded: two files whose keys differ only by
    letter case are the same path (PUB-9), and no two may share one in a
    library (PUB-7), whichever performances they belong to, unless one is in
    the trash: a deleted performance never blocks a new one at its path
    (``uq_publication_files_key``). A trashed file keeps its
    key, and a restore that would collide is refused (REC-8, work package
    6.6). ``trash_key`` is the id the file has in the library's trash. The core
    makes it, 32 random hexadecimal digits, and records it here *before* the
    file moves (ADR-0027), so a file whose status is not *trashed* yet may
    already have one: its move is under way, or was cut short.
    """

    __tablename__ = "publication_files"
    __table_args__ = _table_args(
        Index(
            "uq_publication_files_key",
            "library_id",
            "key_folded",
            unique=True,
            sqlite_where=text("status <> 'trashed'"),
            postgresql_where=text("status <> 'trashed'"),
        ),
    )

    publication_id: Mapped[int] = mapped_column(
        Id, ForeignKey("publications.id", ondelete="CASCADE"), index=True
    )
    #: Which rendition: the audio, the CUE sidecar, the cover (PUB-1).
    rendition: Mapped[str] = mapped_column(Value)
    key: Mapped[str] = mapped_column(Text)
    key_folded: Mapped[str] = mapped_column(Text)
    #: ``sha256:`` and 64 hex digits, as the SDK's ``ObjectMeta.content_hash``.
    content_hash: Mapped[str] = mapped_column(String(80))
    size: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Value, default=FileStatus.UNCHECKED)
    checked_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    trash_key: Mapped[str | None] = mapped_column(Text)


class Delivery(_Library, Base):
    """One player target's notification of one published change (PLY-1, PLY-2).

    The notify job (``job_id``) sends a debounced batch; each change in it has
    its row and its result here, so the result is recorded on the publication
    and never changes its status (PIPE-2). ``change`` is the SDK's
    ``PublishedChange``, kept when the publication itself is purged.

    A player's deliveries outlive it (CFG-12): deleting the
    player instance sets ``player_instance_id`` to NULL, and its deletion first
    writes the player's name into ``player_name``. A delivery to a live player
    leaves ``player_name`` NULL and takes the instance's current name.
    """

    __tablename__ = "deliveries"
    __table_args__ = _table_args(
        Index("ix_deliveries_publication_created", "publication_id", "created_at"),
        CheckConstraint(
            "player_instance_id IS NOT NULL OR player_name IS NOT NULL", name="player_known"
        ),
    )

    publication_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("publications.id", ondelete="SET NULL")
    )
    player_instance_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("plugin_instances.id", ondelete="SET NULL"), index=True
    )
    job_id: Mapped[int | None] = mapped_column(
        Id, ForeignKey("jobs.id", ondelete="SET NULL"), index=True
    )
    event: Mapped[str] = mapped_column(Value)
    change: Mapped[dict[str, Any]] = mapped_column(Json)
    status: Mapped[str] = mapped_column(Value, default=DeliveryStatus.PENDING)
    detail: Mapped[str | None] = mapped_column(Text)
    retryable: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), default=utcnow)
    attempted_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    #: The name of the player, once its instance is deleted; NULL while it exists.
    player_name: Mapped[str | None] = mapped_column(Name)
