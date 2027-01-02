# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""API v1 routers (OpenAPI 3.1, additive-only within v1)."""

from fastapi import APIRouter

from . import (
    audit,
    auth,
    bookmarklet,
    development,
    events,
    ingest,
    ingest_imports,
    ingest_tracklists,
    jobs,
    libraries,
    music_assistant,
    performances,
    plugins,
    reconcile,
    settings,
    setup,
    subscriptions,
    system,
    tracklists,
    trash,
    trial_audio,
    youtube,
)

router = APIRouter()
router.include_router(system.router)
router.include_router(setup.router)
router.include_router(events.router)
router.include_router(auth.router)
router.include_router(audit.router)
router.include_router(jobs.router)
router.include_router(plugins.router)
router.include_router(music_assistant.router)
router.include_router(youtube.router)
router.include_router(settings.router)
router.include_router(bookmarklet.router)
router.include_router(libraries.router)
router.include_router(performances.router)
router.include_router(reconcile.performances_router)
router.include_router(reconcile.libraries_router)
router.include_router(trash.router)
router.include_router(tracklists.router)
router.include_router(ingest.router)
router.include_router(ingest_tracklists.router)
router.include_router(ingest_imports.router)
router.include_router(subscriptions.router)
router.include_router(development.router)
router.include_router(trial_audio.router)

__all__ = ["router"]
