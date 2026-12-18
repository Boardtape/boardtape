# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Plugin discovery through entry points, with quarantine for broken plugins."""

from .install import install_directory, load_plugins
from .registry import GROUPS, LoadedPlugin, QuarantinedPlugin, discover

__all__ = [
    "GROUPS",
    "LoadedPlugin",
    "QuarantinedPlugin",
    "discover",
    "install_directory",
    "load_plugins",
]
