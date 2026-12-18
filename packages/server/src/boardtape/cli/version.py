# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``boardtape version``: the versions of Boardtape, its SDK and Python."""

from __future__ import annotations

import platform

import typer

from .. import __version__


def version() -> None:
    """Print version information."""
    from boardtape_sdk import __version__ as sdk_version

    typer.echo(f"boardtape {__version__}")
    typer.echo(f"boardtape-sdk {sdk_version}")
    typer.echo(f"python {platform.python_version()}")
