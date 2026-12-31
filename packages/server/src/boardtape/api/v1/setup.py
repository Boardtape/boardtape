# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The setup routes: create the first administrator with the setup token (SETUP-1 to SETUP-5).

Both routes are public (AUTH-6 allows setup), and both answer ``404`` once an
administrator exists and always in app mode (ADR-0023 decision 17), as if
they did not exist. Before that they answer only a loopback ``Host`` or
``server.base_url``'s host (``403 setup.host_not_allowed``, SETUP-3).

- ``GET /api/v1/setup``: setup is open here. The body has the password rule
  the form shows before submission (AUTH-2).
- ``POST /api/v1/setup``: the token, a username and a password. A missing,
  wrong or used token is ``403 setup.token_refused``, the same for all three
  (SETUP-4), and counts towards the five that end the token. A password
  outside AUTH-2's rule is ``422`` naming the field, and keeps the token. On
  success the administrator exists, setup is closed for good, and the
  response signs the new administrator in with a session cookie, so the
  wizard can go on to the first library (SETUP-5): ``201`` with the user.
  The audit log records both: the administrator's creation by setup, and
  their sign-in.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from ...auth import audit
from ...auth.authorize import Actor, Via
from ...auth.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    PASSWORD_RULE,
    PasswordRejected,
)
from ...auth.sessions import create_session, set_session_cookie
from ...auth.setup import SetupState, create_administrator, setup_host_allowed
from ...config import Settings
from ..deps import DbSession
from ..errors import (
    FieldError,
    NotFound,
    SetupHostNotAllowed,
    SetupTokenRefused,
    ValidationFailed,
)
from ..openapi import PUBLIC

router = APIRouter(prefix="/setup", tags=["setup"])

#: ``users.username`` holds at most this many characters.
MAX_USERNAME_LENGTH = 255


class SetupStatus(BaseModel):
    """Setup is open to this request: show the form."""

    password_rule: str = Field(description="The password rule, for the form to show (AUTH-2).")
    min_password_length: int
    max_password_length: int


class CreateAdmin(BaseModel):
    """The setup form."""

    token: str = Field(
        default="",
        description="The setup token from the log of `boardtape serve`. Missing, wrong and "
        "used tokens are refused alike.",
    )
    username: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_USERNAME_LENGTH)
    ] = Field(description="Leading and trailing spaces are removed.")
    password: str = Field(
        description="Checked against the password rule; the form confirms it before sending."
    )


class Administrator(BaseModel):
    """The administrator setup created, now signed in."""

    id: int
    username: str
    role: str


def _password_refused(err: PasswordRejected) -> ValidationFailed:
    """A ``422`` naming the password, under the rule's own code (AUTH-2)."""
    field = FieldError(location="body", field="password", message=err.message, code=err.code)
    return ValidationFailed(err.message, hint=err.hint, code=err.code, fields=[field])


async def _open_setup(request: Request) -> SetupState:
    """The setup state if setup is open to this request; ``404`` or ``403`` if not."""
    settings: Settings = request.app.state.settings
    setup: SetupState = request.app.state.setup
    if settings.home_assistant.enabled or await setup.is_complete(request.app.state.engine):
        raise NotFound()
    if not setup_host_allowed(request.headers.get("host"), settings.server.base_url):
        raise SetupHostNotAllowed()
    return setup


@router.get("", operation_id="setup_status", openapi_extra=PUBLIC)
async def setup_status(request: Request) -> SetupStatus:
    """Whether setup is open to this request, and what the form must say."""
    await _open_setup(request)
    return SetupStatus(
        password_rule=PASSWORD_RULE,
        min_password_length=MIN_PASSWORD_LENGTH,
        max_password_length=MAX_PASSWORD_LENGTH,
    )


@router.post("", status_code=201, operation_id="setup_create_admin", openapi_extra=PUBLIC)
async def setup_create_admin(
    form: CreateAdmin, request: Request, response: Response, db: DbSession
) -> Administrator:
    """Create the first administrator and sign them in. Closes setup for good."""
    setup = await _open_setup(request)
    async with setup.lock:  # one at a time: a token is used once
        if await setup.is_complete(request.app.state.engine):
            raise NotFound()
        if not setup.check_token(form.token):
            raise SetupTokenRefused()
        try:
            user = await create_administrator(db, form.username, form.password, by=audit.SETUP)
        except PasswordRejected as err:
            raise _password_refused(err) from None
        token, session = await create_session(db, user.id)
        signed_in = Actor.of(user, Via.SESSION, session.id)
        await audit.record(db, signed_in, audit.SIGN_IN, audit.Target.user(user.id))
        await db.commit()
        setup.mark_complete()
    set_session_cookie(response, request, token, session.expires_at)
    return Administrator(id=user.id, username=user.username or "", role=user.role)
