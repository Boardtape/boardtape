# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What a YouTube download runs with, for the operator (CFG-8, ADR-0005's diagnostics).

Each part is a :class:`Component`: its version, whether it is all right, and
what to do if it is not. A part that is missing says which one it is
(CFG-11). ``yt-dlp`` and Deno are asked for their version, in the environment a
download gives them; the challenge solver and the PO-token plugin are Python
packages, read from the environment they are installed in.

Nothing here contacts the network. The sidecar is in ``sidecar.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import os
import re
import shutil
import signal
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING

from boardtape_sdk import HealthStatus

from .argv import subprocess_env

if TYPE_CHECKING:
    from .override import Installed

__all__ = [
    "PLUGIN_PACKAGE",
    "SOLVER_PACKAGE",
    "Component",
    "check_versions",
    "package_version",
    "runs_with",
    "with_server",
    "worst",
]

SOLVER_PACKAGE = "yt-dlp-ejs"
PLUGIN_PACKAGE = "bgutil-ytdlp-pot-provider"

#: Seconds a program has to print its version. yt-dlp's first start is slow.
VERSION_TIMEOUT = 20.0
_VERSION = re.compile(r"[0-9][0-9A-Za-z.+!_-]{0,63}")
_REINSTALL = "Boardtape's image has it; on a bare-metal install, install Boardtape again."


@dataclass(frozen=True)
class Component:
    """One part of what a download runs with."""

    id: str
    name: str
    #: ``boardtape_sdk.HealthStatus``: ok, warn or fail.
    status: str
    #: None when it is missing, or cannot be told.
    version: str | None = None
    #: What was found, for people: for yt-dlp, also why this one is used.
    message: str | None = None
    hint: str | None = None


_ORDER = (HealthStatus.OK, HealthStatus.WARN, HealthStatus.FAIL)


def worst(components: Sequence[Component]) -> str:
    """The worst status among ``components``; ok for none."""
    return max((c.status for c in components), key=_ORDER.index, default=HealthStatus.OK)


def with_server(executable: Path) -> bool:
    """Whether ``executable`` is in the server's own Python environment."""
    return executable.parent == Path(sys.executable).parent


def package_version(package: str) -> str | None:
    """The version of ``package`` in the server's own Python environment."""
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


async def _printed_version(args: Sequence[str], env: dict[str, str], cwd: str) -> str | None:
    """The first version number a program prints on stdout; None if it fails or is too slow."""
    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
    except OSError:
        return None
    try:
        async with asyncio.timeout(VERSION_TIMEOUT):
            stdout, _ = await process.communicate()
    except TimeoutError:
        return None
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
    if process.returncode != 0:
        return None
    match = _VERSION.search(stdout.decode("utf-8", "replace"))
    return match.group(0) if match else None


async def _ytdlp(executable: Path | None, env: dict[str, str], cwd: str) -> Component:
    if executable is None:
        return Component(
            "yt-dlp",
            "yt-dlp",
            HealthStatus.FAIL,
            message="yt-dlp is not installed.",
            hint="Boardtape's image bundles yt-dlp; on a bare-metal install, install it.",
        )
    version = await _printed_version([str(executable), "--ignore-config", "--version"], env, cwd)
    if version is None:
        return Component(
            "yt-dlp",
            "yt-dlp",
            HealthStatus.FAIL,
            message=f"yt-dlp did not say its version when it was run: {executable}",
            hint=_REINSTALL,
        )
    installed = _installed(executable)
    if installed is not None:
        bundled = package_version("yt-dlp")
        when = installed.installed_at.astimezone(dt.UTC).strftime("%Y-%m-%d %H:%M UTC")
        why = (
            f"Installed by Update yt-dlp now on {when}, and used because it is newer than "
            f"the yt-dlp installed with Boardtape ({bundled or 'none'})."
        )
    elif with_server(executable):
        why = "The one installed with Boardtape, which is used before any other."
    else:
        why = (
            "Boardtape's own installation has none, so this is the first one on the "
            f"server's PATH: {executable}"
        )
    return Component("yt-dlp", "yt-dlp", HealthStatus.OK, version, why)


async def _deno(env: dict[str, str], cwd: str) -> Component:
    found = shutil.which("deno", path=env["PATH"])
    if found is None:
        return Component(
            "deno",
            "Deno",
            HealthStatus.WARN,
            message="Deno is not installed, so yt-dlp cannot answer YouTube's challenges and "
            "may find fewer formats, or none.",
            hint="Boardtape's image bundles Deno; on a bare-metal install, install it and put it "
            "on the server's PATH.",
        )
    version = await _printed_version([found, "--version"], env, cwd)
    if version is None:
        return Component(
            "deno",
            "Deno",
            HealthStatus.WARN,
            message=f"Deno did not say its version when it was run: {found}",
            hint="Install Deno again.",
        )
    return Component("deno", "Deno", HealthStatus.OK, version)


def _installed(executable: Path | None) -> Installed | None:
    from .override import installed_for  # it imports this module

    return installed_for(executable)


def runs_with(package: str, executable: Path | None) -> str | None:
    """The version of ``package`` that ``executable`` runs with, if it is known.

    An update's yt-dlp runs with its own PO-token plugin, and with its own
    yt-dlp-ejs when it needed another; the rest is the server's.
    """
    installed = _installed(executable)
    if installed is not None:
        return installed.packages.get(package) or package_version(package)
    if executable is None or with_server(executable):
        return package_version(package)
    return None


def _package(id_: str, name: str, package: str, executable: Path | None, without: str) -> Component:
    if executable is not None and _installed(executable) is not None:
        version = runs_with(package, executable)
        if version is not None:
            return Component(id_, name, HealthStatus.OK, version)
    if executable is not None and not with_server(executable):
        return Component(
            id_,
            name,
            HealthStatus.WARN,
            message=f"yt-dlp is not the one installed with Boardtape, so the version of {package} "
            "that it uses is not known.",
            hint=_REINSTALL,
        )
    version = package_version(package)
    if version is None:
        return Component(
            id_,
            name,
            HealthStatus.WARN,
            message=f"{package} is not installed, so {without}.",
            hint=_REINSTALL,
        )
    return Component(id_, name, HealthStatus.OK, version)


async def check_versions(executable: Path | None) -> list[Component]:
    """yt-dlp, Deno, the challenge solver and the PO-token plugin, as a download uses them."""
    with tempfile.TemporaryDirectory(prefix="boardtape-versions-") as cwd:
        env = subprocess_env(Path(cwd), os.environ)
        ytdlp, deno = await asyncio.gather(_ytdlp(executable, env, cwd), _deno(env, cwd))
    return [
        ytdlp,
        deno,
        _package(
            "challenge-solver",
            "Challenge solver",
            SOLVER_PACKAGE,
            executable,
            "yt-dlp cannot answer YouTube's challenges and may find fewer formats, or none",
        ),
        _package(
            "pot-plugin",
            "PO-token plugin",
            PLUGIN_PACKAGE,
            executable,
            "yt-dlp cannot ask the PO-token sidecar for a token",
        ),
    ]
