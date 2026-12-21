# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""Test helpers for plugin authors (install ``boardtape-sdk[testing]``).

Fakes of the core's services (:class:`FakePluginContext`, :class:`FakeJobContext`)
and a fake plugin of each kind, none of which uses the network:

- :class:`FakeSource`, a stand-in source with synthetic recordings, whose
  downloads are :func:`synthetic_m4a` files;
- :class:`FakeSetlists`, a setlist provider that imports plain text and
  searches its configured setlists;
- :class:`InMemoryStorage`, a storage driver kept in a dict, and the
  :class:`InMemoryRoot` it keeps it in;
- :class:`FakePlayer`, a player that records what it is told.

Each passes its contract suite in :mod:`boardtape_sdk.testing.contracts`. This
module needs no pytest; the contract suites do.
"""

from .fake_player import FakePlayer, FakePlayerConfig
from .fake_setlists import FakeSetlists, FakeSetlistsConfig
from .fake_source import FAKE_HOST, FakeRecording, FakeSource, FakeSourceConfig
from .fakes import (
    FakeJobContext,
    FakePluginContext,
    FakeSecrets,
    InMemoryRoot,
    InMemoryStorage,
    ProgressEvent,
    WarningEvent,
    offline_client,
)
from .media import synthetic_m4a

__all__ = [
    "FAKE_HOST",
    "FakeJobContext",
    "FakePlayer",
    "FakePlayerConfig",
    "FakePluginContext",
    "FakeRecording",
    "FakeSecrets",
    "FakeSetlists",
    "FakeSetlistsConfig",
    "FakeSource",
    "FakeSourceConfig",
    "InMemoryRoot",
    "InMemoryStorage",
    "ProgressEvent",
    "WarningEvent",
    "offline_client",
    "synthetic_m4a",
]
