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
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

from .registry import GROUPS, LoadedPlugin, QuarantinedPlugin, discover

#: The install directory's name under ``data_dir``.
INSTALL_DIRNAME = "plugins"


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


def load_plugins(
    data_dir: Path, groups: tuple[str, ...] = GROUPS
) -> list[LoadedPlugin | QuarantinedPlugin]:
    """Put the install directory on ``sys.path``, then discover every plugin."""
    add_install_directory(install_directory(data_dir))
    return discover(groups)
