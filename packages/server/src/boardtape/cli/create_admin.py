# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``boardtape create-admin``: create the first administrator and close setup (CLI-4).

The other way to finish setup, besides the wizard: for an instance reached
only from another host, or a script. Access to the data directory is the
authority. An administrator made while ``serve`` runs closes setup there on
its next request.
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


def create_admin(
    username: Annotated[str, typer.Argument(help="The administrator's username.")],
    password_stdin: Annotated[
        bool,
        typer.Option(
            "--password-stdin",
            help="Read the password from the first line of standard input "
            "instead of asking for it twice.",
        ),
    ] = False,
) -> None:
    """Create the first administrator, which closes setup."""
    from sqlalchemy.exc import IntegrityError, SQLAlchemyError

    from ..auth.passwords import PasswordRejected
    from ..auth.setup import admin_exists_at, create_administrator
    from ..db.engine import display_url

    name = check_username(username)
    settings = load_settings()
    where = display_url(settings.database_url)
    check_sqlite_dir(settings)
    require_current_schema(settings, where)

    try:
        if admin_exists_at(settings):
            fail(
                "an administrator already exists; to set a new password for one, "
                "run `boardtape reset-password USERNAME`"
            )
    except SQLAlchemyError as exc:
        database_failure(where, exc)

    password = read_password(from_stdin=password_stdin)

    async def create(db: AsyncSession) -> None:
        await create_administrator(db, name, password)
        await db.commit()

    try:
        run_in_session(settings, create)
    except PasswordRejected as exc:
        password_refused(exc)
    except IntegrityError:
        fail(f"a user named {name!r} already exists; choose another username")
    except SQLAlchemyError as exc:
        database_failure(where, exc)
    except OSError as exc:
        database_failure(where, exc)
    typer.echo(f"Created the administrator {name!r}. Setup is closed; sign in as {name!r}.")
