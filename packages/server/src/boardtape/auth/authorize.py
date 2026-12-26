# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``authorize(actor, action, resource)``: the one authorization check (ADR-0003, AUTH-6).

Every route that is not on the short public list checks, through
``boardtape.api.deps.require``, that its actor may perform its action on its
resource. This module holds the parts that do not depend on HTTP:

- ``Actor``: who is asking. A Boardtape user, and the credential that proved
  it: a session cookie, an API key or, from work package 2.10, Home
  Assistant's identity on an Ingress request (``Via``).
- ``Resource``: what the action is on. ``INSTANCE`` for anything
  instance-wide (settings, plugins, storage, secrets, import roots, the
  system), or ``InLibrary(library_id)`` for anything that belongs to one
  library.
- ``Action``: what the actor wants to do, named ``<area>.<verb>`` like an
  error code, with the kind of resource it applies to. Each route's work
  package declares its own actions here, next to the others.
- ``authorize()``, which raises ``Forbidden`` unless the actor may.

The rule in Phase 1: an instance administrator may do everything, and v0.1
has no other kind of user. Phase 2 adds library roles (owner, editor,
contributor, viewer). A role can then only grant an action whose scope is
``InLibrary``: instance-wide actions stay with administrators, so a library
role can never reach the instance's settings (ADR-0003).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..api.errors import Forbidden
from ..db.models import Role, User

__all__ = [
    "ACCOUNT_CHANGE_PASSWORD",
    "ACCOUNT_END_OTHER_SESSIONS",
    "ACCOUNT_FIRST_PASSWORD",
    "ACCOUNT_READ",
    "ACCOUNT_SIGN_OUT",
    "API_KEYS_CREATE",
    "API_KEYS_READ",
    "API_KEYS_REVOKE",
    "AUDIT_READ",
    "DEVELOPMENT_FAKE_JOBS",
    "EVENTS_READ",
    "INGEST_ADD",
    "INGEST_PREVIEW",
    "INGEST_RECOGNISE",
    "INSTANCE",
    "JOBS_CANCEL",
    "JOBS_LIST",
    "JOBS_READ",
    "JOBS_RETRY",
    "LIBRARIES_CHECK",
    "LIBRARIES_CREATE",
    "LIBRARIES_LIST",
    "LIBRARIES_PREVIEW_LAYOUT",
    "LIBRARIES_READ",
    "LIBRARIES_RELAYOUT",
    "LIBRARIES_UPDATE",
    "LIBRARY_OR_INSTANCE",
    "PERFORMANCES_CHECK",
    "PERFORMANCES_DELETE",
    "PERFORMANCES_DOWNLOAD",
    "PERFORMANCES_EDIT",
    "PERFORMANCES_LIST",
    "PERFORMANCES_READ",
    "PERFORMANCES_REPUBLISH",
    "PERFORMANCES_RESTORE",
    "PLUGINS_READ",
    "PLUGINS_UPDATE_YT_DLP",
    "PLUGIN_INSTANCES_CHECK_HEALTH",
    "PLUGIN_INSTANCES_CREATE",
    "PLUGIN_INSTANCES_DELETE",
    "PLUGIN_INSTANCES_SEND_TEST_NOTIFICATION",
    "PLUGIN_INSTANCES_UPDATE",
    "SETTINGS_READ",
    "SUBSCRIPTIONS_CHECK_SCHEDULE",
    "SUBSCRIPTIONS_CREATE",
    "SUBSCRIPTIONS_DELETE",
    "SUBSCRIPTIONS_LIST",
    "SUBSCRIPTIONS_READ",
    "SUBSCRIPTIONS_RUN",
    "SUBSCRIPTIONS_UPDATE",
    "TRACKLISTS_ACTIVATE",
    "TRACKLISTS_EDIT",
    "Action",
    "Actor",
    "InLibrary",
    "Instance",
    "Resource",
    "Via",
    "authorize",
    "is_permitted",
]


class Via(StrEnum):
    """The credential an actor arrived with."""

    SESSION = "session"  # the session cookie (AUTH-4, work package 2.1)
    API_KEY = "api_key"  # an API key (AUTH-7, work package 2.4)
    HOME_ASSISTANT = "home_assistant"  # an Ingress request (HA-8, work package 2.10)


@dataclass(frozen=True, slots=True)
class Actor:
    """Who is making a request: a Boardtape user and how they proved it.

    ``credential_id`` is the id of the ``sessions`` or ``api_keys`` row that
    proved it, so a route can tell "this session" from the others (AUTH-9) or
    record a key's last use; ``None`` for Home Assistant's identity, which has
    no row of its own. An API key acts as its user, capped at that user's role
    (ADR-0003): it carries the user's ``role``, never more.
    """

    user_id: int
    role: str
    via: Via
    credential_id: int | None = None

    @classmethod
    def of(cls, user: User, via: Via, credential_id: int | None = None) -> Actor:
        return cls(user_id=user.id, role=user.role, via=via, credential_id=credential_id)

    @property
    def is_admin(self) -> bool:
        return self.role == Role.ADMIN


@dataclass(frozen=True, slots=True)
class Instance:
    """The instance as a whole: settings, plugins, storage, secrets, import roots, the system."""


#: The one instance-wide resource.
INSTANCE = Instance()


@dataclass(frozen=True, slots=True)
class InLibrary:
    """Anything in one library: the library itself, or a row with its ``library_id``."""

    library_id: int


type Resource = Instance | InLibrary

#: The scope of an action on something that belongs to a library or, when it
#: belongs to none, to the instance: a job, whose ``library_id`` may be NULL.
#: Phase 2 lets a library role grant such an action on an ``InLibrary``
#: resource only; on the instance it stays with administrators, as every
#: instance-wide action does.
LIBRARY_OR_INSTANCE = (InLibrary, Instance)


@dataclass(frozen=True, slots=True)
class Action:
    """Something an actor may do, and the kind of resource it is done to.

    ``name`` is ``<area>.<verb>`` (``jobs.read``, ``libraries.update``), unique
    and stable: the audit log records it (AUTH-8). ``scope`` is ``Instance``,
    ``InLibrary`` or ``LIBRARY_OR_INSTANCE``; ``authorize()`` refuses a
    resource of another kind, as a bug in the route.
    """

    name: str
    scope: type[Instance] | type[InLibrary] | tuple[type[InLibrary], type[Instance]]

    def __str__(self) -> str:
        return self.name


# The actions. Each work package that adds a route adds the actions it checks
# here, for example:
#
#   LIBRARIES_UPDATE = Action("libraries.update", InLibrary)
#   SETTINGS_UPDATE = Action("settings.update", Instance)

# Your own account and its credentials (work package 2.4). Instance-wide here,
# where every user is an administrator; Phase 2, whose users are not all
# administrators, needs a resource for "the actor's own account" for these,
# since a library role cannot grant an instance-wide action.

#: Read who the request is signed in as (``GET /api/v1/auth/session``).
ACCOUNT_READ = Action("account.read", Instance)
#: Sign out: end the current session (AUTH-5).
ACCOUNT_SIGN_OUT = Action("account.sign_out", Instance)
#: Change your own password, giving the current one (AUTH-5).
ACCOUNT_CHANGE_PASSWORD = Action("account.change_password", Instance)
#: End every session of yours but the current one (AUTH-5).
ACCOUNT_END_OTHER_SESSIONS = Action("account.end_other_sessions", Instance)
#: Set a first username and password, for a user Home Assistant's sign-in made,
#: to sign in on HA-10's own port (ADR-0023 decision 26).
ACCOUNT_FIRST_PASSWORD = Action("account.first_password", Instance)
#: Reset your own password without the current one, through Home Assistant only
#: (HA-10, ADR-0032). Also what ``boardtape reset-password`` records
#: (``audit.PASSWORD_RESET``): the entry's actor tells the two apart.
ACCOUNT_RESET_PASSWORD = Action("account.reset_password", Instance)
#: List your API keys (AUTH-7).
API_KEYS_READ = Action("api_keys.read", Instance)
#: Create an API key (AUTH-7).
API_KEYS_CREATE = Action("api_keys.create", Instance)
#: Revoke an API key (AUTH-7).
API_KEYS_REVOKE = Action("api_keys.revoke", Instance)
#: Read the audit log (AUTH-9).
AUDIT_READ = Action("audit.read", Instance)

#: Watch the live event stream of every library's jobs (``GET /api/v1/events``,
#: work package 3.3). Instance-wide in Phase 1, where the stream carries every
#: library; Phase 2 filters it by membership.
EVENTS_READ = Action("events.read", Instance)

#: List the jobs of every library, and the instance's own (``GET /api/v1/jobs``,
#: work package 3.5). Instance-wide in Phase 1, like the event stream; Phase 2
#: filters the list by membership.
JOBS_LIST = Action("jobs.list", Instance)
#: Read one job and its log. The resource is the job's library, or the instance
#: for a job that belongs to no library (``api.v1.jobs.job_resource``).
JOBS_READ = Action("jobs.read", LIBRARY_OR_INSTANCE)
#: Retry a failed or cancelled job, on the same resource as ``JOBS_READ``.
JOBS_RETRY = Action("jobs.retry", LIBRARY_OR_INSTANCE)
#: Cancel a queued or running job, on the same resource as ``JOBS_READ``.
JOBS_CANCEL = Action("jobs.cancel", LIBRARY_OR_INSTANCE)

#: List the installed plugins and the plugin instances, with their settings but
#: never a secret's value (``GET /api/v1/plugins``, ``/plugins/instances``, work
#: package 4.2). Plugins are instance-wide (ADR-0003).
PLUGINS_READ = Action("plugins.read", Instance)
#: Create a plugin instance (CFG-3).
PLUGIN_INSTANCES_CREATE = Action("plugin_instances.create", Instance)
#: Change a plugin instance's name, settings, secrets or whether it is enabled (CFG-3, CFG-6).
PLUGIN_INSTANCES_UPDATE = Action("plugin_instances.update", Instance)
#: Delete a plugin instance that nothing uses, with its secrets (CFG-12).
PLUGIN_INSTANCES_DELETE = Action("plugin_instances.delete", Instance)
#: Run a plugin instance's health check now (CFG-5).
PLUGIN_INSTANCES_CHECK_HEALTH = Action("plugin_instances.check_health", Instance)
#: *Update yt-dlp now*: install the newest yt-dlp from the Python package index,
#: for every YouTube source (SRC-8). The one route that downloads code.
PLUGINS_UPDATE_YT_DLP = Action("plugins.update_yt_dlp", Instance)
#: Send a player instance a test notification now (PLY-7).
PLUGIN_INSTANCES_SEND_TEST_NOTIFICATION = Action(
    "plugin_instances.send_test_notification", Instance
)

#: Read the boot-time settings, a secret one only as set or not (``GET
#: /api/v1/settings``, CFG-2). They are the instance's, and only read here. Making the
#: bookmarklet for an address (``GET /api/v1/bookmarklet``, CFG-7) needs it too.
SETTINGS_READ = Action("settings.read", Instance)

#: List the libraries (``GET /api/v1/libraries``, work package 4.3). Instance-wide
#: in Phase 1, like the job list; Phase 2 filters the list by membership.
LIBRARIES_LIST = Action("libraries.list", Instance)
#: Read one library and its settings.
LIBRARIES_READ = Action("libraries.read", InLibrary)
#: Create a library on a storage instance (LIB-1, LIB-3). Instance-wide: it uses
#: a storage instance, which no library role reaches (ADR-0003).
LIBRARIES_CREATE = Action("libraries.create", Instance)
#: Rename a library, or change its layout, genre or player targets (LIB-2, LIB-5, PUB-6).
LIBRARIES_UPDATE = Action("libraries.update", InLibrary)
#: Move a library's published files to the paths its layout now gives, and tell its
#: players (PUB-12; work package 6.8).
LIBRARIES_RELAYOUT = Action("libraries.relayout", InLibrary)
#: Check a library's published files against the library (REC-1, REC-2; work package 6.5).
#: Its scheduled check (REC-9) is changed with ``LIBRARIES_UPDATE``.
LIBRARIES_CHECK = Action("libraries.check", InLibrary)
#: Render a path layout for a sample performance (PUB-6). Touches no library, so
#: instance-wide; Phase 2 may open it to whoever may update a library.
LIBRARIES_PREVIEW_LAYOUT = Action("libraries.preview_layout", Instance)

#: List the performances of every library (``GET /api/v1/performances``, work
#: package 4.8). Instance-wide in Phase 1, like the job list; Phase 2 filters the
#: list by membership.
PERFORMANCES_LIST = Action("performances.list", Instance)
#: Read one performance, with its recordings, tracklists, chapter plan,
#: publication and jobs (ARC-3). The resource is its library.
PERFORMANCES_READ = Action("performances.read", InLibrary)
#: Edit one performance's title, performer and date (PUB-5), or replace or
#: remove its uploaded artwork (PUB-3), each of which queues a republish
#: (PIPE-4; work package 5.8). The resource is its library.
PERFORMANCES_EDIT = Action("performances.edit", InLibrary)
#: Check one performance's published files against the library (REC-2, ARC-4; work
#: package 6.5). The resource is its library.
PERFORMANCES_CHECK = Action("performances.check", InLibrary)
#: Republish one performance, which restores its missing files and replaces the
#: changed ones the operator confirms (REC-3, ARC-4; work package 6.5).
PERFORMANCES_REPUBLISH = Action("performances.republish", InLibrary)
#: Download a performance's recording again, when its working copy is gone (REC-6).
PERFORMANCES_DOWNLOAD = Action("performances.download", InLibrary)
#: Delete one performance to its library's trash, after the page's confirmation
#: (REC-7; work package 6.6). The resource is its library.
PERFORMANCES_DELETE = Action("performances.delete", InLibrary)
#: Restore one performance from its library's trash, within the 30 days (REC-8;
#: work package 6.6). The resource is its library.
PERFORMANCES_RESTORE = Action("performances.restore", InLibrary)
#: Make one of a performance's tracklists the active one, as the operator's
#: choice, which queues a republish (SET-2, PD-6, PIPE-4; work package 5.2).
#: The resource is its library. Listing them is ``PERFORMANCES_READ``.
TRACKLISTS_ACTIVATE = Action("tracklists.activate", InLibrary)
#: Save an edit of one of a performance's tracklists from the chapter editor: a
#: new tracklist, made active, which queues a republish (SET-7, PIPE-4; work
#: package 5.7). The resource is its library. Its preview is ``PERFORMANCES_READ``.
TRACKLISTS_EDIT = Action("tracklists.edit", InLibrary)

#: Recognise a pasted URL: which source claims it, offline (``POST
#: /api/v1/ingest/recognise``, work package 4.7, ING-2). Touches no library.
INGEST_RECOGNISE = Action("ingest.recognise", Instance)
#: Fetch and read the preview of what a URL would add to a library, before
#: anything is queued (ING-3, ING-4). The resource is the library.
INGEST_PREVIEW = Action("ingest.preview", InLibrary)
#: Confirm a preview: add its recordings to the library and queue their jobs
#: (ING-12, PIPE-3). The resource is the library.
INGEST_ADD = Action("ingest.add", InLibrary)

#: List the subscriptions of every library (``GET /api/v1/subscriptions``, work
#: package 6.4, SUB-5). Instance-wide in Phase 1, like the job list; Phase 2
#: filters the list by membership.
SUBSCRIPTIONS_LIST = Action("subscriptions.list", Instance)
#: Read one subscription, with its schedule and its last run (SUB-5).
SUBSCRIPTIONS_READ = Action("subscriptions.read", InLibrary)
#: Subscribe a library to a playlist or a channel that a preview recognised
#: (ING-4, SUB-1, SUB-2, SUB-7). The resource is the library.
SUBSCRIPTIONS_CREATE = Action("subscriptions.create", InLibrary)
#: Pause or resume a subscription's schedule (SUB-4).
SUBSCRIPTIONS_UPDATE = Action("subscriptions.update", InLibrary)
#: Run a subscription now (SUB-4).
SUBSCRIPTIONS_RUN = Action("subscriptions.run", InLibrary)
#: Delete a subscription; its performances are kept (SUB-4).
SUBSCRIPTIONS_DELETE = Action("subscriptions.delete", InLibrary)
#: Check a schedule and give its next three run times (SUB-1). Touches nothing.
SUBSCRIPTIONS_CHECK_SCHEDULE = Action("subscriptions.check_schedule", Instance)

#: Queue a fake job (``POST /api/v1/development/fake-jobs``), which exists only
#: while the ``development.fake_jobs`` setting is on (``boardtape.jobs.fake``).
DEVELOPMENT_FAKE_JOBS = Action("development.fake_jobs", Instance)


def is_permitted(actor: Actor, action: Action, resource: Resource) -> bool:
    """Whether ``actor`` may perform ``action`` on ``resource``."""
    if not isinstance(resource, action.scope):
        scopes = action.scope if isinstance(action.scope, tuple) else (action.scope,)
        names = " or ".join(scope.__name__ for scope in scopes)
        raise TypeError(f"{action} applies to {names}, not {type(resource).__name__}")
    # Phase 1 (ADR-0003): an instance administrator passes every check. Phase 2
    # looks up the actor's library_members role here for an InLibrary resource.
    return actor.is_admin


def authorize(actor: Actor, action: Action, resource: Resource) -> None:
    """Raise ``Forbidden`` (403) unless ``actor`` may perform ``action`` on ``resource``.

    Routes call it through ``boardtape.api.deps.require``, which also finds
    the actor; a route may call it again in its body for a further resource.
    """
    if not is_permitted(actor, action, resource):
        raise Forbidden()
