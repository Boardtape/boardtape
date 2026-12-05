# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Boardtape plugin SDK: protocols, models and pure helpers.

The SDK is 0.x and unstable until Boardtape 1.0. Plugins should pin a compatible
range and declare it through their requires_sdk attribute.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("boardtape-sdk")
except PackageNotFoundError:  # pragma: no cover - running from a source tree
    __version__ = "0.0.0"

__all__ = ["__version__"]
