# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Layered configuration, lowest priority first.

Boot-time: defaults < config.yaml < Docker secrets < ``BOARDTAPE__`` environment
(see ``settings``). From Phase 1, day-to-day settings (subscriptions, plugins,
templates) will live in the database instead.
"""

from .settings import Settings, get_settings

__all__ = ["Settings", "get_settings"]
