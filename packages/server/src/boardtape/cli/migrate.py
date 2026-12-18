# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``boardtape migrate``: upgrade, downgrade or check the database schema."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Annotated, Any

import typer
from typer.core import TyperCommand

from .common import check_sqlite_dir, database_failure, fail, load_settings, migration_logs

if TYPE_CHECKING:
    from ..config import Settings

_RELATIVE_REVISION = re.compile(r"-\d+")


class MigrateCommand(TyperCommand):
    """Lets relative revisions like ``-1`` through as REVISION.

    Click would read ``-1`` as an (unknown) option. Moving such tokens behind
    ``--`` keeps them positional while every real typo (``--chek``, ``-h``) is
    still a usage error. Safe because no ``migrate`` option takes a value.
    """

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        if "--" not in args:
            relative = [a for a in args if _RELATIVE_REVISION.fullmatch(a)]
            if relative:
                args = [a for a in args if a not in relative] + ["--", *relative]
        return super().parse_args(ctx, args)


def migrate(
    revision: Annotated[
        str | None,
        typer.Argument(
            help="Target revision. Upgrades default to 'head'; --down needs one "
            "explicitly (e.g. '-1'), and refuses one that would drop every table. "
            "Relative revisions such as '-1' need no '--'.",
            show_default=False,
        ),
    ] = None,
    down: Annotated[bool, typer.Option("--down", help="Downgrade to REVISION.")] = False,
    check: Annotated[
        bool, typer.Option("--check", help="Fail if models and migrations have drifted.")
    ] = False,
) -> None:
    """Apply database migrations."""
    if check and (down or revision is not None):
        raise typer.BadParameter("--check takes no REVISION and cannot be combined with --down")
    if down and revision is None:
        raise typer.BadParameter(
            "--down needs an explicit REVISION, e.g. '-1' (one step)",
            param_hint="REVISION",
        )

    from alembic.util import CommandError
    from sqlalchemy.exc import SQLAlchemyError

    from ..db import migrate as m
    from ..db.engine import display_url

    settings = load_settings()
    where = display_url(settings.database_url)
    check_sqlite_dir(settings)
    try:
        with migration_logs():
            _migrate(settings, where, revision, down=down, check=check)
    except m.ResetRefusedError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    except SQLAlchemyError as exc:
        database_failure(where, exc)
    except (CommandError, m.MigrationError) as exc:
        fail(str(exc))
    except OSError as exc:
        database_failure(where, exc)


def _migrate(
    settings: Settings, where: str, revision: str | None, *, down: bool, check: bool
) -> None:
    from ..db import migrate as m

    if check:
        m.check(settings)
        typer.echo(f"Database models match the migrations ({where}).")
    elif down:
        assert revision is not None
        now = m.downgrade(revision, settings)
        typer.echo(f"Downgraded {where} to revision {now}.")
    else:
        now = m.upgrade(revision or "head", settings)
        typer.echo(f"Upgraded {where} to revision {now}.")
