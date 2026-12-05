# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What the core hands to plugins: once at construction, and per job."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol, runtime_checkable

import httpx


@runtime_checkable
class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...


@runtime_checkable
class PluginContext(Protocol):
    """Instance-wide services, handed to the plugin's constructor.

    Lives as long as the plugin instance, so it serves calls made outside a job
    too (a storage ``stat`` for streaming, a player's health check).
    """

    # Read-only properties, not attributes: a protocol attribute is invariant, so
    # an implementation with a narrower type (a FakeSecrets) wouldn't match it.
    @property
    def instance_id(self) -> str: ...
    @property
    def log(self) -> logging.Logger: ...
    @property
    def http(self) -> httpx.AsyncClient: ...
    @property
    def secrets(self) -> SecretStore: ...


@runtime_checkable
class JobContext(Protocol):
    """Per-job services. Plugins never touch the database or storage layout directly."""

    @property
    def job_id(self) -> str: ...
    @property
    def workdir(self) -> Path:
        """A private directory for this job's files (downloads land here)."""
        ...

    @property
    def log(self) -> logging.Logger: ...
    @property
    def http(self) -> httpx.AsyncClient: ...
    @property
    def secrets(self) -> SecretStore: ...

    async def progress(
        self, fraction: float | None = None, *, message: str = "", stage: str | None = None
    ) -> None: ...

    def emit_warning(self, code: str, hint: str) -> None: ...

    @property
    def cancelled(self) -> bool: ...

    def raise_if_cancelled(self) -> None: ...
