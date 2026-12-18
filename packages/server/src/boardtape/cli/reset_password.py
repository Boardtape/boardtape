# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``boardtape reset-password``: a new password for an existing user (CLI-5, PD-8).

With one administrator and no email, this is the way back in after a
forgotten password. It needs no running server and no old password: access
to the data directory is the authority. Every session of the user ends, so a
browser left signed in elsewhere is signed out.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

import typer

from .common import (
    check_sqlite_dir,
    check_username,
    database_failure,
    fail,
    load_settings,
    password_refused,
    read_password,
    require_current_schema,
    run_in_session,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


def reset_password(
    username: Annotated[str, typer.Argument(help="The user whose password to set.")],
    password_stdin: Annotated[
        bool,
        typer.Option(
            "--password-stdin",
            help="Read the new password from the first line of standard input "
            "instead of asking for it twice.",
        ),
    ] = False,
) -> None:
    """Set a new password for a user and end all of their sessions."""
    import asyncio

    from sqlalchemy import select
    from sqlalchemy.exc import SQLAlchemyError

    from ..auth import audit
    from ..auth.passwords import PasswordRejected, hash_password
    from ..auth.sessions import end_sessions
    from ..db.engine import display_url
    from ..db.models import User

    name = check_username(username)
    settings = load_settings()
    where = display_url(settings.database_url)
    check_sqlite_dir(settings)
    require_current_schema(settings, where)

    async def find(db: AsyncSession) -> int | None:
        return await db.scalar(select(User.id).where(User.username == name))

    try:
        user_id = run_in_session(settings, find)
    except SQLAlchemyError as exc:
        database_failure(where, exc)
    if user_id is None:
        fail(f"no user named {name!r}")

    password = read_password(from_stdin=password_stdin)

    async def reset(db: AsyncSession) -> int | None:
        password_hash = await asyncio.to_thread(hash_password, password)
        user = await db.get(User, user_id)
        if user is None:  # removed since the lookup above
            return None
        user.password_hash = password_hash
        ended = await end_sessions(db, user.id)
        await audit.record(
            db,
            audit.CLI,
            audit.PASSWORD_RESET,
            audit.Target.user(user.id),
            details={"sessions_ended": ended},
        )  # CLI-5, AUTH-8: in the same transaction as the reset
        await db.commit()
        return ended

    try:
        ended = run_in_session(settings, reset)
    except PasswordRejected as exc:
        password_refused(exc)
    except SQLAlchemyError as exc:
        database_failure(where, exc)
    except OSError as exc:
        database_failure(where, exc)
    if ended is None:
        fail(f"no user named {name!r}")
    sessions = "1 session" if ended == 1 else f"{ended} sessions"
    typer.echo(f"Set a new password for {name!r} and ended {sessions}.")
