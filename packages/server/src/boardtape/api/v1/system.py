# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""System endpoints: liveness now; readiness and diagnostics in Phase 1."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ... import __version__

router = APIRouter(prefix="/system", tags=["system"])


class Health(BaseModel):
    #: A plain string, not an enum, so new values don't break generated clients.
    status: str = Field(
        description='"ok" when the process is serving requests. More values (such as '
        '"degraded") may be added within v1; clients should treat unknown values as '
        "not ok."
    )
    version: str


@router.get("/health", operation_id="system_health")
async def health() -> Health:
    """Liveness: the process is up and serving requests."""
    return Health(status="ok", version=__version__)
