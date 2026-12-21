# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""Contract suites that third-party plugins inherit to prove protocol conformance.

One suite per protocol: :class:`SourcePluginContract`,
:class:`SetlistImporterContract`, :class:`SetlistSearcherContract`,
:class:`StorageDriverContract` and :class:`PlayerAdapterContract`. Each module's
docstring says which hooks to override and what the suite checks. The fakes in
:mod:`boardtape_sdk.testing` pass their own suites.

Usage::

    class TestMyStorage(StorageDriverContract):
        async def make_driver(self, tmp_path: Path, context: PluginContext) -> MyStorage:
            config = MyStorage.config_model(root=tmp_path / "lib")
            driver = MyStorage(config, context)
            await driver.connect()  # any async setup the driver needs
            return driver

The suite owns the driver's lifecycle: its ``driver`` fixture awaits
``make_driver()`` before each test and calls ``aclose()`` exactly once after it,
as the core does. It builds the driver with the ``PluginContext`` it passes, a
:class:`~boardtape_sdk.testing.FakePluginContext` from the
``make_plugin_context(tmp_path)`` hook, which a plugin that needs a mock HTTP
transport overrides. Once the plugin is built, the suite tells that context the
plugin's ``hosts``, so that its ``http`` refuses any other host as the core's
does (ADR-0028), and fails the test if a request went to a host it does not
declare. Don't close the driver in ``make_driver`` and don't override the
``driver`` fixture (defining one raises ``TypeError``). The other suites work
the same way: ``make_source`` and the ``source`` fixture, ``make_provider`` and
``provider``, ``make_player`` and ``player``.
"""

from .player import PlayerAdapterContract
from .setlist import SetlistImporterContract, SetlistSearcherContract
from .source import SourcePluginContract
from .storage import StorageDriverContract

__all__ = [
    "PlayerAdapterContract",
    "SetlistImporterContract",
    "SetlistSearcherContract",
    "SourcePluginContract",
    "StorageDriverContract",
]
