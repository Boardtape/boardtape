# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""API v1 routers (OpenAPI 3.1, additive-only within v1)."""

from fastapi import APIRouter

from . import system

router = APIRouter()
router.include_router(system.router)

__all__ = ["router"]
