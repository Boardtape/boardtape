# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Contract suites that third-party plugins inherit to prove protocol conformance.

Usage::

    class TestMyStorage(StorageDriverContract):
        async def make_driver(self, tmp_path: Path) -> MyStorage:
            config = MyStorage.config_model(root=tmp_path / "lib")
            driver = MyStorage(config, FakePluginContext())
            await driver.connect()  # any async setup the driver needs
            return driver

The suite owns the driver's lifecycle: its ``driver`` fixture awaits
``make_driver()`` before each test and calls ``aclose()`` exactly once after it,
as the core does. Don't close the driver in ``make_driver`` and don't override
the ``driver`` fixture (defining one raises ``TypeError``).
"""

from .storage import StorageDriverContract

__all__ = ["StorageDriverContract"]
