# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``at_head(settings)``: a test app's database at head, as ``boardtape serve`` leaves it.

``serve`` migrates the database before the app starts (``cli.serve``), and the
app's startup steps rely on that: since work package 4.11 one of them writes
the default source instance (``plugins.defaults``). A test that starts an app
on a database of its own migrates it first with this. It works from a
synchronous test and from an async one, where the migration, which runs its
own event loop, goes to a thread.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor

from boardtape.config import Settings
from boardtape.db import migrate

__all__ = ["at_head"]


def at_head(settings: Settings) -> Settings:
    """``settings``, once its database is migrated to head."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        migrate.upgrade("head", settings)
    else:
        with ThreadPoolExecutor(1) as pool:
            pool.submit(migrate.upgrade, "head", settings).result()
    return settings
