# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The plugin install directory, and discovery at startup (ADR-0015).

The image's root filesystem is read-only, so third-party plugins are installed
in ``plugins`` under the data directory: ``/data/plugins`` in the image, where
``data_dir`` is ``/data``. For example::

    pip install --target /data/plugins boardtape-plugin-example

At startup, :func:`load_plugins` puts that directory on ``sys.path`` and then
discovers every plugin through its entry points; :mod:`.registry` quarantines
any that fails, so a broken plugin never stops the server.

The directory is appended to ``sys.path``, never prepended: the standard
library and the packages installed with Boardtape always win over a module of
the same name in it. It is added as a plain path entry, not with
``site.addsitedir``, so its ``.pth`` files are never read and nothing in it
runs before discovery imports a plugin's own module. A missing directory is not
added and not created.

Before the directory is added, :func:`warn_if_others_can_write` checks who can
write it (ADR-0024). Anyone who can write the install directory, or the data
directory above it, can run code as Boardtape at its next start, so the server
logs one warning when ``data_dir``, the install directory or an entry at its top
level is owned by someone other than the server's user or root, or can be
written by others. Plugins still load: the check changes nothing but the log.
It does not run on Windows, where mode bits do not say who can write.
"""

from __future__ import annotations

import importlib
import logging
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from .registry import GROUPS, LoadedPlugin, QuarantinedPlugin, discover

#: The install directory's name under ``data_dir``.
INSTALL_DIRNAME = "plugins"

#: The user id that may own a checked path besides the server's own.
ROOT_UID = 0

log = logging.getLogger(__name__)


def install_directory(data_dir: Path) -> Path:
    """Where third-party plugins are installed: ``plugins`` under ``data_dir``, made absolute."""
    return Path(os.path.abspath(data_dir / INSTALL_DIRNAME))


def add_install_directory(directory: Path) -> bool:
    """Append ``directory`` to ``sys.path`` if it is a directory and not there yet.

    Returns whether it is on ``sys.path`` afterwards.
    """
    if not directory.is_dir():
        return False
    entry = str(directory)
    if entry not in sys.path:
        sys.path.append(entry)
        # A finder cached for this path before it existed would hide it.
        importlib.invalidate_caches()
    return True


@dataclass(frozen=True)
class OpenPath:
    """A path that someone other than the server's user or root can write."""

    path: Path
    owner: int
    mode: int
    """The permission bits, as :func:`stat.S_IMODE` gives them."""

    @property
    def others_can_write(self) -> bool:
        return bool(self.mode & stat.S_IWOTH)


def _owner_and_mode(path: Path) -> tuple[int, int]:
    """The owner and mode of ``path``, following symbolic links as an import would."""
    result = os.stat(path)
    return result.st_uid, result.st_mode


def open_paths(data_dir: Path, directory: Path, server_uid: int) -> list[OpenPath]:
    """The paths ADR-0024 checks that fail, in the order they are checked.

    Checks ``data_dir``, then ``directory``, then each entry at its top level by
    name. Nothing below the top level is read. A path fails if its owner is
    neither ``server_uid`` nor root, or if others can write it, with or without
    the sticky bit; group write does not count. A path that cannot be read,
    such as a broken symbolic link, is skipped: there is nothing there to load.
    """
    try:
        entries = sorted(directory.iterdir(), key=lambda entry: entry.name)
    except OSError:
        entries = []
    found: list[OpenPath] = []
    for path in (Path(os.path.abspath(data_dir)), directory, *entries):
        try:
            owner, mode = _owner_and_mode(path)
        except OSError:
            continue
        if owner not in (server_uid, ROOT_UID) or mode & stat.S_IWOTH:
            found.append(OpenPath(path, owner, stat.S_IMODE(mode)))
    return found


def warn_if_others_can_write(data_dir: Path, directory: Path) -> list[OpenPath]:
    """Log one warning if others can write the install directory (ADR-0024).

    Runs only if ``directory`` exists, and never on Windows. Returns the paths
    that failed; plugins load whatever it finds.
    """
    if os.name == "nt" or not directory.is_dir():
        return []
    server_uid = os.geteuid()
    found = open_paths(data_dir, directory, server_uid)
    if found:
        first = found[0]
        why = "others can write it" if first.others_can_write else "another user owns it"
        log.warning(
            "Others can write the plugin install directory: %s is owned by uid %d "
            "with mode %04o (%s), and %d other path(s) fail the same check. Anyone "
            "who can write these paths can run code as Boardtape. To fix it, run "
            "chmod o-w on them, and chown them to the server's user (uid %d) or "
            "root. Plugins still load.",
            first.path,
            first.owner,
            first.mode,
            why,
            len(found) - 1,
            server_uid,
        )
    return found


def load_plugins(
    data_dir: Path, groups: tuple[str, ...] = GROUPS
) -> list[LoadedPlugin | QuarantinedPlugin]:
    """Check the install directory, put it on ``sys.path``, then discover every plugin."""
    directory = install_directory(data_dir)
    warn_if_others_can_write(data_dir, directory)
    add_install_directory(directory)
    return discover(groups)
