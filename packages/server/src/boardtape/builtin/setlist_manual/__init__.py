# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Manual setlists: CUE, JSON and CSV files.

Phase 1: a stub, not registered as an entry point until it works. ``accepts`` returns
False and ``import_`` raises ``NotImplementedError``.
"""

from __future__ import annotations

from typing import ClassVar

from boardtape_sdk import ImportPayload, JobContext, SetlistCandidate, SetlistCapability

from .._skeleton import Phase1Plugin


class ManualImporter(Phase1Plugin):
    id: ClassVar[str] = "manual"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {SetlistCapability.IMPORT, SetlistCapability.TIMED, SetlistCapability.UNTIMED}
    )

    def accepts(self, payload: ImportPayload) -> bool:
        return False

    async def import_(self, payload: ImportPayload, ctx: JobContext) -> list[SetlistCandidate]:
        self._todo()
