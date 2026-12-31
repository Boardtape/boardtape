# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Signing in and out, the password, sessions and API keys (AUTH-1, AUTH-3, AUTH-5, AUTH-7).

- ``POST /api/v1/auth/sign-in``: a username and a password. ``204`` with the
  session cookie, or ``401 auth.sign_in_refused``, the same for an unknown
  username and a wrong password (AUTH-1). Throttled (AUTH-3: ``429
  auth.too_many_attempts`` with ``Retry-After``). Public (AUTH-6).
- ``GET /api/v1/auth/session``: who the request is signed in as, and how.
- ``POST /api/v1/auth/sign-out``: ends the current session. ``204``.
- ``POST /api/v1/auth/password``: the current password and a new one. Ends
  every other session (AUTH-5): through Home Assistant, where there is no
  current one, every session. ``204``.
- ``POST /api/v1/auth/first-password``: a username and a password, for a user
  Home Assistant's sign-in made, who has neither, to sign in with on HA-10's
  own port (ADR-0023 decision 26). Needs no current password; AUTH-2's rule
  applies. ``204``.
- ``POST /api/v1/auth/reset-password``: a new password, through Home Assistant
  only, for a user who lost theirs (HA-10, ADR-0032). Needs no current one, and
  ends every session of the user's; their API keys keep working. ``204``.
- ``POST /api/v1/auth/end-other-sessions``: ends every session but the
  current one; ``200`` with how many ended (AUTH-5).
- ``GET``, ``POST /api/v1/auth/keys`` and ``DELETE /api/v1/auth/keys/{key_id}``:
  list, create and revoke your API keys. A new key is in the answer that
  creates it, and nowhere else, ever (AUTH-7).

Which credential may do what (AUTH-7, ADR-0023 decisions 16 and 17):

- An API key never works here: ``403 auth.session_required``. A key that
  leaks can then neither sign its owner out, change the password, nor make
  itself a new key or revoke the owner's others.
- Through Home Assistant's Ingress there is no Boardtape session: signing in
  and out and ending sessions answer ``409 auth.through_home_assistant``.
  Reading the session, the password (first, changed or reset) and managing keys
  work.
- Only through Ingress is a password reset (ADR-0032): a Boardtape session and
  an API key are each refused, ``403 auth.home_assistant_required``.

Everything here that changes something writes an audit entry (AUTH-8): a
sign-in and a failed one, a sign-out, a password change or reset, ending sessions, and
a key's creation and revocation. None holds a secret (SEC-7).
"""

# No ``from __future__ import annotations``: FastAPI reads the ``require()``
# dependencies in the signatures below.

import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from ...auth import audit
from ...auth.authorize import (
    ACCOUNT_CHANGE_PASSWORD,
    ACCOUNT_END_OTHER_SESSIONS,
    ACCOUNT_FIRST_PASSWORD,
    ACCOUNT_READ,
    ACCOUNT_RESET_PASSWORD,
    ACCOUNT_SIGN_OUT,
    API_KEYS_CREATE,
    API_KEYS_READ,
    API_KEYS_REVOKE,
    Actor,
    Via,
)
from ...auth.keys import create_key, revoke_key
from ...auth.passwords import PasswordRejected, hash_password, verify_password
from ...auth.sessions import (
    clear_session_cookie,
    create_session,
    end_session,
    end_sessions,
    resolve_session,
    session_tokens,
    set_session_cookie,
)
from ...auth.throttle import sign_in_throttle
from ...db.models import ApiKey, User
from ..deps import DbSession, require
from ..errors import (
    CurrentPasswordIncorrect,
    FieldError,
    HomeAssistantRequired,
    NoPassword,
    NotFound,
    PasswordAlreadySet,
    SessionRequired,
    SignInRefused,
    ThroughHomeAssistant,
    UsernameTaken,
    ValidationFailed,
)
from ..ingress import ingress_of
from ..openapi import HOME_ASSISTANT_ONLY, PUBLIC, SESSION_ONLY
from ..paging import Page, PageQuery, Sort, fetch_page

router = APIRouter(prefix="/auth", tags=["auth"])

#: ``api_keys.name`` holds at most this many characters.
MAX_KEY_NAME_LENGTH = 255


class SignIn(BaseModel):
    """The sign-in form."""

    username: str = Field(description="Leading and trailing spaces are removed.")
    password: str


class SessionInfo(BaseModel):
    """Who the request is signed in as."""

    user_id: int
    username: str | None = Field(
        description="The username; null for a user Home Assistant's sign-in created."
    )
    display_name: str | None = Field(
        description="The name Home Assistant gave the user; null for any other user."
    )
    via: str = Field(
        description="How the request is signed in: `session` (Boardtape's own sign-in) or "
        "`home_assistant`. New values may be added."
    )
    has_password: bool = Field(
        description="Whether the user has a Boardtape password. A user Home Assistant's sign-in "
        "made has none until one is set (`POST /api/v1/auth/first-password`)."
    )


class ChangePassword(BaseModel):
    """The change-password form."""

    current_password: str
    new_password: str = Field(
        description="Checked against the password rule; the form confirms it before sending."
    )


#: ``users.username`` holds at most this many characters.
MAX_USERNAME_LENGTH = 255


class FirstPassword(BaseModel):
    """The first username and password of a user Home Assistant's sign-in made."""

    username: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_USERNAME_LENGTH)
    ] = Field(description="What to sign in with. Leading and trailing spaces are removed.")
    new_password: str = Field(
        description="Checked against the password rule; the form confirms it before sending."
    )


class ResetPassword(BaseModel):
    """The reset form, inside Home Assistant."""

    new_password: str = Field(
        description="Checked against the password rule; the form confirms it before sending."
    )


class EndedSessions(BaseModel):
    """How many sessions ended."""

    ended: int


class NewApiKey(BaseModel):
    """What to call a new key."""

    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_KEY_NAME_LENGTH)
    ] = Field(description="What the key is for. Leading and trailing spaces are removed.")


class ApiKeyInfo(BaseModel):
    """An API key, without the key."""

    id: int
    name: str
    created_at: dt.datetime
    last_used_at: dt.datetime | None = Field(
        description="When it last authenticated a request, to the minute; null if never."
    )

    @classmethod
    def of(cls, row: ApiKey) -> "ApiKeyInfo":
        return cls(
            id=row.id, name=row.name, created_at=row.created_at, last_used_at=row.last_used_at
        )


class CreatedApiKey(ApiKeyInfo):
    """A new API key, with the key itself: the only time it is shown."""

    key: str = Field(
        description="Send it as `Authorization: Bearer <key>`. Shown only here, once: Boardtape "
        "keeps only its hash."
    )


def _client_address(request: Request) -> str | None:
    return request.client.host if request.client else None


def _not_a_key(actor: Actor) -> Actor:
    """``actor`` unless it came with an API key (AUTH-7)."""
    if actor.via == Via.API_KEY:
        raise SessionRequired()
    return actor


def _current_session(actor: Actor) -> int:
    """The id of the Boardtape session ``actor`` is signed in with."""
    _not_a_key(actor)
    if actor.via != Via.SESSION or actor.credential_id is None:
        raise ThroughHomeAssistant()
    return actor.credential_id


def _password_refused(err: PasswordRejected, field: str) -> ValidationFailed:
    """A ``422`` naming ``field``, under the password rule's own code (AUTH-2)."""
    error = FieldError(location="body", field=field, message=err.message, code=err.code)
    return ValidationFailed(err.message, hint=err.hint, code=err.code, fields=[error])


# ---- Signing in and out -------------------------------------------------------------


@router.post("/sign-in", status_code=204, operation_id="auth_sign_in", openapi_extra=PUBLIC)
async def sign_in(form: SignIn, request: Request, response: Response, db: DbSession) -> None:
    """Sign in with a username and password, and start a session (AUTH-1, AUTH-3, AUTH-4)."""
    if ingress_of(request.scope) is not None:
        raise ThroughHomeAssistant()
    username = form.username.strip()
    attempt = sign_in_throttle(request.app).begin(username, _client_address(request))
    user = await db.scalar(select(User).where(User.username == username)) if username else None
    password_hash = user.password_hash if user is not None else None
    verification = await run_in_threadpool(verify_password, form.password, password_hash)
    if user is None or not verification.ok:
        if user is None:
            reason = "unknown_user"  # the username itself is not kept: it may be a password
        elif user.password_hash is None:
            reason = "no_password"
        else:
            reason = "wrong_password"
        target = audit.Target.user(user.id) if user is not None else None
        await audit.record(
            db, audit.ANONYMOUS, audit.SIGN_IN_FAILED, target, details={"reason": reason}
        )
        await db.commit()
        raise SignInRefused()
    attempt.succeeded()
    if verification.new_hash is not None:
        user.password_hash = verification.new_hash
    previous = await resolve_session(db, session_tokens(request))
    if previous is not None:  # this browser's old session, replaced by the new one
        await end_session(db, previous.session.id)
    token, session = await create_session(db, user.id)
    signed_in = Actor.of(user, Via.SESSION, session.id)
    await audit.record(db, signed_in, audit.SIGN_IN, audit.Target.user(user.id))
    await db.commit()
    set_session_cookie(response, request, token, session.expires_at)


@router.get("/session", operation_id="auth_session", openapi_extra=SESSION_ONLY)
async def get_session(actor: Annotated[Actor, require(ACCOUNT_READ)], db: DbSession) -> SessionInfo:
    """Who the request is signed in as: ``401`` when it is not signed in."""
    _not_a_key(actor)
    user = await db.get(User, actor.user_id)
    if user is None:  # deleted since the actor was found
        raise NotFound()
    return SessionInfo(
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        via=str(actor.via),
        has_password=user.password_hash is not None,
    )


@router.post("/sign-out", status_code=204, operation_id="auth_sign_out", openapi_extra=SESSION_ONLY)
async def sign_out(
    actor: Annotated[Actor, require(ACCOUNT_SIGN_OUT)],
    request: Request,
    response: Response,
    db: DbSession,
) -> None:
    """End the current session, and drop its cookie."""
    session_id = _current_session(actor)
    await end_session(db, session_id)
    await audit.record(db, actor, ACCOUNT_SIGN_OUT, audit.Target.user(actor.user_id))
    await db.commit()
    clear_session_cookie(response, request)


# ---- The password and sessions --------------------------------------------------------


@router.post(
    "/password", status_code=204, operation_id="auth_change_password", openapi_extra=SESSION_ONLY
)
async def change_password(
    form: ChangePassword,
    actor: Annotated[Actor, require(ACCOUNT_CHANGE_PASSWORD)],
    request: Request,
    db: DbSession,
) -> None:
    """Change your password, giving the current one. Ends every other session (AUTH-5).

    Through Home Assistant, which needs no Boardtape session, every session
    ends: they are all on HA-10's own port (ADR-0023 decision 26). A user with
    no password sets a first one instead (``409 auth.no_password``).

    Wrong current passwords count towards the sign-in throttle (AUTH-3), as
    sign-in failures for the same username.
    """
    _not_a_key(actor)
    session_id = None if actor.via == Via.HOME_ASSISTANT else _current_session(actor)
    user = await db.get(User, actor.user_id)
    if user is None:
        raise NotFound()
    if user.password_hash is None:
        raise NoPassword()
    attempt = sign_in_throttle(request.app).begin(user.username or "", _client_address(request))
    verification = await run_in_threadpool(
        verify_password, form.current_password, user.password_hash
    )
    if not verification.ok:
        field = FieldError(
            location="body",
            field="current_password",
            message=CurrentPasswordIncorrect.default_message,
            code=CurrentPasswordIncorrect.code,
        )
        raise CurrentPasswordIncorrect(fields=[field])
    attempt.succeeded()
    try:
        user.password_hash = await run_in_threadpool(hash_password, form.new_password)
    except PasswordRejected as err:
        raise _password_refused(err, "new_password") from None
    ended = await end_sessions(db, user.id, except_id=session_id)
    await audit.record(
        db,
        actor,
        ACCOUNT_CHANGE_PASSWORD,
        audit.Target.user(user.id),
        details={"sessions_ended": ended},
    )
    await db.commit()


@router.post(
    "/first-password",
    status_code=204,
    operation_id="auth_first_password",
    openapi_extra=HOME_ASSISTANT_ONLY,
)
async def first_password(
    form: FirstPassword,
    actor: Annotated[Actor, require(ACCOUNT_FIRST_PASSWORD)],
    db: DbSession,
) -> None:
    """Set a first username and password, to sign in on HA-10's own port (ADR-0023 decision 26).

    For a user Home Assistant's sign-in made, who has no password: it needs no
    current one, and AUTH-2's rule applies. ``409 auth.password_already_set``
    for a user who has one, who changes it instead; ``422 auth.username_taken``
    for another user's username.
    """
    _not_a_key(actor)
    user = await db.get(User, actor.user_id)
    if user is None:
        raise NotFound()
    if user.password_hash is not None:
        raise PasswordAlreadySet()
    taken = await db.scalar(
        select(User.id).where(User.username == form.username, User.id != user.id)
    )
    if taken is not None:
        raise _username_taken()
    try:
        password_hash = await run_in_threadpool(hash_password, form.new_password)
    except PasswordRejected as err:
        raise _password_refused(err, "new_password") from None
    user.username = form.username
    user.password_hash = password_hash
    await audit.record(db, actor, ACCOUNT_FIRST_PASSWORD, audit.Target.user(user.id))
    try:
        await db.commit()
    except IntegrityError:  # the same username, taken since the check above
        await db.rollback()
        raise _username_taken() from None


@router.post(
    "/reset-password",
    status_code=204,
    operation_id="auth_reset_password",
    openapi_extra=HOME_ASSISTANT_ONLY,
)
async def reset_password(
    form: ResetPassword,
    actor: Annotated[Actor, require(ACCOUNT_RESET_PASSWORD)],
    db: DbSession,
) -> None:
    """Reset your own lost password through Home Assistant, without the current one (HA-10).

    Home Assistant's sign-in is the authority (ADR-0032): a Boardtape session
    and an API key are each refused with ``403 auth.home_assistant_required``.
    AUTH-2's rule applies. Every session of yours ends, since they are all on
    HA-10's own port; your API keys keep working. A user with no password sets
    a first one instead (``409 auth.no_password``).
    """
    if actor.via != Via.HOME_ASSISTANT:
        raise HomeAssistantRequired()
    user = await db.get(User, actor.user_id)
    if user is None:
        raise NotFound()
    if user.password_hash is None:
        raise NoPassword()
    try:
        user.password_hash = await run_in_threadpool(hash_password, form.new_password)
    except PasswordRejected as err:
        raise _password_refused(err, "new_password") from None
    ended = await end_sessions(db, user.id)
    await audit.record(
        db,
        actor,
        ACCOUNT_RESET_PASSWORD,
        audit.Target.user(user.id),
        details={"sessions_ended": ended},
    )
    await db.commit()


def _username_taken() -> UsernameTaken:
    field = FieldError(
        location="body",
        field="username",
        message=UsernameTaken.default_message,
        code=UsernameTaken.code,
    )
    return UsernameTaken(fields=[field])


@router.post(
    "/end-other-sessions", operation_id="auth_end_other_sessions", openapi_extra=SESSION_ONLY
)
async def end_other_sessions(
    actor: Annotated[Actor, require(ACCOUNT_END_OTHER_SESSIONS)], db: DbSession
) -> EndedSessions:
    """End every session of yours but this one: other browsers are signed out (AUTH-5)."""
    session_id = _current_session(actor)
    ended = await end_sessions(db, actor.user_id, except_id=session_id)
    await audit.record(
        db,
        actor,
        ACCOUNT_END_OTHER_SESSIONS,
        audit.Target.user(actor.user_id),
        details={"sessions_ended": ended},
    )
    await db.commit()
    return EndedSessions(ended=ended)


# ---- API keys ---------------------------------------------------------------------


@router.get("/keys", operation_id="auth_list_keys", openapi_extra=SESSION_ONLY)
async def list_keys(
    actor: Annotated[Actor, require(API_KEYS_READ)], page: PageQuery, db: DbSession
) -> Page[ApiKeyInfo]:
    """Your API keys that are not revoked, newest first. Never the keys themselves."""
    _not_a_key(actor)
    statement = select(ApiKey).where(ApiKey.user_id == actor.user_id, ApiKey.revoked_at.is_(None))
    rows, cursor = await fetch_page(db, statement, [Sort(ApiKey.id, descending=True)], page)
    return Page(items=[ApiKeyInfo.of(row) for row in rows], next_cursor=cursor)


@router.post("/keys", status_code=201, operation_id="auth_create_key", openapi_extra=SESSION_ONLY)
async def create_api_key(
    form: NewApiKey, actor: Annotated[Actor, require(API_KEYS_CREATE)], db: DbSession
) -> CreatedApiKey:
    """Create an API key that acts as you. The answer holds the key, once (AUTH-7)."""
    _not_a_key(actor)
    key, row = await create_key(db, actor.user_id, form.name)
    await audit.record(
        db, actor, API_KEYS_CREATE, audit.Target.api_key(row.id), details={"name": row.name}
    )
    await db.commit()
    return CreatedApiKey(**ApiKeyInfo.of(row).model_dump(), key=key)


@router.delete(
    "/keys/{key_id}", status_code=204, operation_id="auth_revoke_key", openapi_extra=SESSION_ONLY
)
async def revoke_api_key(
    key_id: int, actor: Annotated[Actor, require(API_KEYS_REVOKE)], db: DbSession
) -> None:
    """Revoke one of your API keys: it stops working at once. ``404`` if you have no such key."""
    _not_a_key(actor)
    row = await revoke_key(db, actor.user_id, key_id)
    if row is None:
        raise NotFound()
    await audit.record(
        db, actor, API_KEYS_REVOKE, audit.Target.api_key(row.id), details={"name": row.name}
    )
    await db.commit()
