# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The ``boardtape`` command (lean in Phase 1: local admin and bootstrap only).

One module per command, registered here in the order ``--help`` lists them;
what more than one command needs is in ``common``.
"""

from __future__ import annotations

import typer

from . import create_admin, doctor, import_dir, migrate, reset_password, serve, version

# For tests, which read these and replace ``run_server`` here: ``serve`` calls it
# through this package.
from .serve import (
    GRACEFUL_SHUTDOWN_TIMEOUT,
    KEEP_ALIVE_TIMEOUT,
    LIMIT_CONCURRENCY,
    MAX_HEADER_BYTES,
    http_protocol,
    run_server,
    server_class,
    server_options,
)

__all__ = [
    "GRACEFUL_SHUTDOWN_TIMEOUT",
    "KEEP_ALIVE_TIMEOUT",
    "LIMIT_CONCURRENCY",
    "MAX_HEADER_BYTES",
    "app",
    "http_protocol",
    "run_server",
    "server_class",
    "server_options",
]

app = typer.Typer(
    name="boardtape",
    help="Boardtape: an open-source archiver for live performances.",
    no_args_is_help=True,
    add_completion=False,
)

app.command()(serve.serve)
app.command(cls=migrate.MigrateCommand)(migrate.migrate)
app.command()(version.version)
app.command("create-admin")(create_admin.create_admin)
app.command("reset-password")(reset_password.reset_password)
app.command("import-dir")(import_dir.import_dir)
app.command()(doctor.doctor)
