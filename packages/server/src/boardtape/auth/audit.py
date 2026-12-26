# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The audit log writer (AUTH-8): who did what to what, and when.

``record(db, actor, action, target, details=...)`` adds one ``audit_log`` row
to the caller's unit of work and does not commit, so the entry is written in
the same transaction as the change it records, or not at all. A route that
records something it refuses (a failed sign-in) commits the entry itself
before it answers.

**Who acted** is an ``Actor`` (a signed-in user, through a session, an API key
or Home Assistant's sign-in) or one of the ``AuditActor`` constants for
actions no signed-in user took: ``CLI`` (access to the data directory, such as
``boardtape create-admin`` and ``reset-password``), ``SETUP`` (the setup
wizard, with the setup token), ``SYSTEM`` (Boardtape itself) and
``ANONYMOUS`` (nobody signed in: a failed sign-in). An actor that used an API
key is recorded with the key's id as well as its user.

**What was done** is an ``Action`` from ``auth.authorize``, whose name the
entry records, or a name of the same ``<area>.<verb>`` form for an action no
route checks (``account.sign_in``). The names this module defines are below;
each work package that audits something adds its own.

**What it was done to** is a ``Target``: a type and an id, and the library it
belongs to, if any.

**No entry holds a secret** (AUTH-8, SEC-7): not a password, a token, a key or
a cookie, nor anything derived from one. ``details`` is for what a person
reading the log needs, such as a key's name or why a sign-in failed. As a
guard, ``record`` refuses a ``details`` key that names a secret
(``SECRET_WORDS``), at any depth. It cannot tell a secret by its value, so the
caller never passes one: a username that did not match any user is not
recorded either, since it is often a password typed in the wrong field.

**Entries are kept for good.** Nothing prunes the audit log in v0.1, and
other code relies on that: the default-instance step
(``boardtape.plugins.defaults``) reads its ``plugin_instances.create_default``,
``plugin_instances.default_not_created`` and ``plugin_instances.create``
entries to know that a source's default has been dealt with: it has had an
instance, or another instance held its name. So a deleted default is never
created again (SRC-9, CFG-12), and none appears after a name clash. A change
that removes entries, such as retention or pruning, must first move that
record somewhere that is kept, or the server would create a default that an
operator deleted, or one they never had.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import AuditEntry, utcnow
from .authorize import Action, Actor, Via

__all__ = [
    "ADMIN_CREATE",
    "ANONYMOUS",
    "CLI",
    "PASSWORD_RESET",
    "SECRET_WORDS",
    "SETUP",
    "SIGN_IN",
    "SIGN_IN_FAILED",
    "SYSTEM",
    "YT_DLP_SUPERSEDED",
    "ActorKind",
    "AuditActor",
    "Target",
    "record",
]


class ActorKind(StrEnum):
    """``audit_log.actor_kind``: who acted."""

    USER = "user"  # actor_user_id, and actor_api_key_id when through a key
    CLI = "cli"  # access to the data directory (CLI-1, CLI-5)
    SETUP = "setup"  # the setup wizard, with the setup token (SETUP-1)
    SYSTEM = "system"  # Boardtape itself, such as a scheduled run
    ANONYMOUS = "anonymous"  # nobody signed in: a failed sign-in


@dataclass(frozen=True, slots=True)
class AuditActor:
    """Who an entry says acted, in the columns of ``audit_log``."""

    kind: str
    user_id: int | None = None
    api_key_id: int | None = None

    @classmethod
    def of(cls, actor: Actor) -> AuditActor:
        """A signed-in user; with the key's id when they used an API key."""
        key = actor.credential_id if actor.via == Via.API_KEY else None
        return cls(ActorKind.USER, actor.user_id, key)


#: ``boardtape create-admin``, ``reset-password`` and other commands run on the data directory.
CLI: Final = AuditActor(ActorKind.CLI)
#: The setup wizard, which the setup token authorizes.
SETUP: Final = AuditActor(ActorKind.SETUP)
#: Boardtape itself.
SYSTEM: Final = AuditActor(ActorKind.SYSTEM)
#: Nobody signed in.
ANONYMOUS: Final = AuditActor(ActorKind.ANONYMOUS)


@dataclass(frozen=True, slots=True)
class Target:
    """What an action was done to: a kind of thing, its id, and its library if it has one."""

    type: str
    id: str | int
    library_id: int | None = None

    @classmethod
    def user(cls, user_id: int) -> Target:
        return cls("user", user_id)

    @classmethod
    def api_key(cls, key_id: int) -> Target:
        return cls("api_key", key_id)


# Audited actions that no route's ``Action`` names. An action a route checks is
# recorded under its ``Action`` name: work package 2.4 records signing out
# (``account.sign_out``), changing the password (``account.change_password``),
# ending other sessions (``account.end_other_sessions``), and creating and
# revoking API keys (``api_keys.create``, ``api_keys.revoke``) that way, and
# work package 7.18 a first password set inside Home Assistant
# (``account.first_password``). A password reset through Home Assistant
# (ADR-0032) is ``account.reset_password``, as from the command line below.

#: A sign-in with a username and password (and setup's own, which signs the new administrator in).
SIGN_IN: Final = "account.sign_in"
#: A sign-in refused for a wrong username or password. Not one the throttle refused unchecked.
SIGN_IN_FAILED: Final = "account.sign_in_failed"
#: A password reset from the command line (CLI-5, work package 2.5). One through
#: Home Assistant has the same action, with the user as its actor (ADR-0032).
PASSWORD_RESET: Final = "account.reset_password"
#: An administrator was created: by the setup wizard, ``boardtape create-admin``, or a Home
#: Assistant administrator's first visit through Ingress (``details["via"]`` is ``home_assistant``).
ADMIN_CREATE: Final = "users.create_admin"

#: The yt-dlp that *Update yt-dlp now* installed stopped being used at startup,
#: because the image's own is as new or newer, and was deleted (SRC-8, ADR-0005).
#: Updating it is recorded as ``plugins.update_yt_dlp``.
YT_DLP_SUPERSEDED: Final = "plugins.yt_dlp_superseded"

#: ``record`` refuses a ``details`` key that contains any of these (case-insensitive).
SECRET_WORDS: Final = ("password", "secret", "token", "cookie", "hash", "credential")


def _check_details(value: Any, path: str = "details") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{path}: audit details keys are strings")
            if any(word in key.lower() for word in SECRET_WORDS):
                raise ValueError(f"{path}.{key}: an audit entry never holds a secret (SEC-7)")
            _check_details(item, f"{path}.{key}")
    elif isinstance(value, list | tuple):
        for index, item in enumerate(value):
            _check_details(item, f"{path}[{index}]")
    elif value is not None and not isinstance(value, str | int | float | bool):
        raise TypeError(f"{path}: {type(value).__name__} is not JSON")


async def record(
    db: AsyncSession,
    actor: Actor | AuditActor,
    action: Action | str,
    target: Target | None = None,
    *,
    details: Mapping[str, Any] | None = None,
    now: dt.datetime | None = None,
) -> AuditEntry:
    """Add an audit entry to ``db``'s unit of work, and return it. The caller commits.

    ``details`` is JSON: strings, numbers, booleans, null, lists and objects.
    Raises ``ValueError`` for a ``details`` key that names a secret.
    """
    by = AuditActor.of(actor) if isinstance(actor, Actor) else actor
    found = dict(details or {})
    _check_details(found)
    entry = AuditEntry(
        occurred_at=now or utcnow(),
        actor_kind=str(by.kind),
        actor_user_id=by.user_id,
        actor_api_key_id=by.api_key_id,
        action=action.name if isinstance(action, Action) else action,
        target_type=target.type if target else None,
        target_id=str(target.id) if target else None,
        library_id=target.library_id if target else None,
        details=found,
    )
    db.add(entry)
    await db.flush()
    return entry
