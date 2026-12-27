# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Boardtape: an open-source archiver for live performances."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("boardtape")
except PackageNotFoundError:  # pragma: no cover - running from a source tree
    __version__ = "0.0.0"

__all__ = ["__version__"]
