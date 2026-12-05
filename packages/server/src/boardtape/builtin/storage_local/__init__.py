# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Local filesystem storage, planned for Phase 1.

Phase 1 will add layout templates and same-filesystem staging; until then every
storage method raises ``NotImplementedError`` (the plugin is registered so its
entry point resolves, and ``health()`` reports it as not implemented yet).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import ClassVar

from boardtape_sdk.models import ObjectMeta, StoredObject

from .._skeleton import Phase1Plugin


class LocalStorage(Phase1Plugin):
    id: ClassVar[str] = "local"
    capabilities: ClassVar[frozenset[str]] = frozenset({"local_path", "atomic_rename"})

    async def put(self, key: str, src: Path, meta: ObjectMeta) -> StoredObject:
        self._todo()

    async def get(self, key: str, dest: Path) -> None:
        self._todo()

    async def stat(self, key: str) -> StoredObject | None:
        self._todo()

    async def move(self, src_key: str, dst_key: str) -> StoredObject:
        self._todo()

    async def delete(self, key: str) -> None:
        self._todo()

    async def iter_objects(self, prefix: str) -> AsyncIterator[StoredObject]:
        self._todo()
        yield  # pragma: no cover - makes this an async generator

    def local_path(self, key: str) -> Path | None:
        self._todo()

    async def presign_get(self, key: str, ttl: timedelta) -> str | None:
        return None
