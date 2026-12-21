# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Shared bits for first-party plugins.

:class:`BuiltinPlugin` implements the SDK lifecycle (``cls(config, context)``,
``health``, ``aclose``), and declares that the plugin contacts no host
(``hosts``, ADR-0028) until it says otherwise. :class:`Phase1Plugin` marks plugins whose behaviour
lands in Phase 1: their methods raise ``NotImplementedError``.

A ``Phase1Plugin`` is never registered as an entry point, so the plugin list
never shows a plugin that does nothing (CFG-4). A first-party plugin gets its
entry point in ``packages/server/pyproject.toml`` in the work package that makes
it work, and stops subclassing ``Phase1Plugin`` there; a test fails otherwise.
"""

from __future__ import annotations

from importlib.metadata import version
from typing import ClassVar, NoReturn

from pydantic import BaseModel, ConfigDict

from boardtape_sdk import HealthStatus, PluginContext, PluginHealth

SDK_RANGE = ">=0.1.0.dev0,<0.2"


class NoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BuiltinPlugin:
    id: ClassVar[str]
    version: ClassVar[str] = version("boardtape")  # first-party plugins ship with the server
    requires_sdk: ClassVar[str] = SDK_RANGE
    capabilities: ClassVar[frozenset[str]] = frozenset()
    config_model: ClassVar[type[BaseModel]] = NoConfig
    #: What the plugin contacts (ADR-0028): nothing, unless a plugin says otherwise.
    hosts: frozenset[str] = frozenset()

    def __init__(self, config: BaseModel, context: PluginContext) -> None:
        self.config = config
        self.context = context

    async def health(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.OK)

    async def aclose(self) -> None:
        return None


class Phase1Plugin(BuiltinPlugin):
    """Not registered: the behaviour lands in Phase 1."""

    async def health(self) -> PluginHealth:
        return PluginHealth(
            status=HealthStatus.WARN, message=f"{self.id}: not implemented yet (Phase 1)"
        )

    def _todo(self) -> NoReturn:
        raise NotImplementedError(f"plugin {self.id!r} is planned for Phase 1")
