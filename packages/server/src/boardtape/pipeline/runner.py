# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The pipeline as the server runs it: one object, its job handlers, and ``add_item``.

``create_app``'s lifespan makes one ``Pipeline`` after the job backend, on
``app.state.pipeline``, and the worker runs its ``handlers()``: the steps of
the chain, the ingest preview (``boardtape.pipeline.preview``), the
tracklist import (``boardtape.pipeline.tracklists``), the republish that
follows a running chain (``boardtape.pipeline.republish``), the notify job
(``boardtape.pipeline.notify``), a subscription's discovery job
(``boardtape.pipeline.subscriptions``), which adds its new items with
``add_item``, the job that moves a library's files after a layout change
(``boardtape.pipeline.relayout``), the jobs that move a deleted
performance's files to the trash, restore them and purge it
(``boardtape.pipeline.trash``), the import of a file from an import
root (``boardtape.pipeline.import_dir``), which ``import_files`` queues,
and the check that compares a library's files with what was published
(``boardtape.pipeline.reconcile``). A route that adds a recording calls
``add_item``; one that changes what a
performance publishes calls ``republish`` once its change is committed.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from boardtape_sdk import JobContext, SourceMetadata, SourceRef

from ..config.settings import ToolsSettings
from ..jobs.backend import JobBackend, JobRecord
from ..jobs.worker import JobHandler
from ..plugins.instances import PluginInstances
from .core import (
    DOWNLOAD,
    IMPORT_FILE,
    INGEST,
    PLAN,
    PROBE,
    PUBLISH,
    RENDER,
    Services,
    pipeline_step,
)
from .import_dir import ImportResult, Report, queue_import, run_import_file, scan
from .ingest import Added, add_item, run_ingest
from .limits import SourceLimiter
from .media import run_download, run_probe
from .notify import DEFAULT_DEBOUNCE, NOTIFY, run_notify
from .plan import run_plan
from .preview import PREVIEW, run_preview
from .publish import run_publish
from .reconcile import CHECK, run_check
from .relayout import RELAYOUT, run_relayout
from .render import run_render
from .republish import REPUBLISH, request_republish, run_republish
from .subscriptions import DISCOVER, run_discover
from .tracklists import IMPORT, run_import
from .trash import PURGE, RESTORE, TRASH, run_purge, run_restore, run_trash

__all__ = ["Pipeline"]


class Pipeline:
    """The pipeline's jobs, over one engine, job backend and set of plugin instances."""

    def __init__(
        self,
        engine: AsyncEngine,
        backend: JobBackend,
        instances: PluginInstances,
        *,
        work_dir: Path,
        data_dir: Path,
        tools: ToolsSettings,
        limiter: SourceLimiter | None = None,
        notify_debounce: dt.timedelta = DEFAULT_DEBOUNCE,
        import_roots: Sequence[Path] = (),
    ) -> None:
        self.services = Services(
            engine=engine,
            backend=backend,
            instances=instances,
            work_dir=work_dir,
            data_dir=data_dir,
            tools=tools,
            limiter=limiter or SourceLimiter(),
            notify_debounce=notify_debounce,
            import_roots=tuple(import_roots),
        )

    def handlers(self) -> dict[str, JobHandler]:
        """Each job kind the pipeline runs, with the handler the worker runs for it."""
        steps = {
            INGEST: run_ingest,
            DOWNLOAD: run_download,
            PROBE: run_probe,
            PLAN: run_plan,
            RENDER: run_render,
            PUBLISH: run_publish,
            IMPORT_FILE: run_import_file,
        }
        handlers = {kind: pipeline_step(kind, self.services, run) for kind, run in steps.items()}
        handlers[PREVIEW] = self._preview
        handlers[IMPORT] = self._import
        handlers[REPUBLISH] = self._republish
        handlers[NOTIFY] = self._notify
        handlers[DISCOVER] = self._discover
        handlers[RELAYOUT] = self._relayout
        handlers[TRASH] = self._trash
        handlers[RESTORE] = self._restore
        handlers[PURGE] = self._purge
        handlers[CHECK] = self._check
        return handlers

    async def _trash(self, job: JobRecord, context: JobContext) -> dict[str, Any]:
        return await run_trash(self.services, job, context)

    async def _restore(self, job: JobRecord, context: JobContext) -> dict[str, Any]:
        return await run_restore(self.services, job, context)

    async def _purge(self, job: JobRecord, context: JobContext) -> dict[str, Any]:
        return await run_purge(self.services, job, context)

    async def _check(self, job: JobRecord, context: JobContext) -> dict[str, Any]:
        return await run_check(self.services, job, context)

    async def _relayout(self, job: JobRecord, context: JobContext) -> dict[str, Any]:
        return await run_relayout(self.services, job, context)

    async def _discover(self, job: JobRecord, context: JobContext) -> dict[str, Any]:
        return await run_discover(self.services, self.add_item, job, context)

    async def _notify(self, job: JobRecord, context: JobContext) -> dict[str, Any]:
        return await run_notify(self.services.engine, self.services.instances, job, context)

    async def _preview(self, job: JobRecord, context: JobContext) -> dict[str, Any]:
        return await run_preview(self.services, job, context)

    async def _import(self, job: JobRecord, context: JobContext) -> dict[str, Any]:
        return await run_import(self.services, job, context)

    async def _republish(self, job: JobRecord, context: JobContext) -> Mapping[str, Any] | None:
        return await run_republish(self.services, job, context)

    async def republish(
        self, performance_id: int, *, created_by: int | None = None
    ) -> JobRecord | None:
        """``boardtape.pipeline.republish.request_republish`` with this pipeline's backend."""
        return await request_republish(
            self.services.backend,
            self.services.engine,
            performance_id=performance_id,
            work_dir=self.services.work_dir,
            created_by=created_by,
        )

    async def scan_files(self, library_id: int, root: Path, directory: str = ".") -> Report:
        """``boardtape.pipeline.import_dir.scan``: the dry run of a local import (IMP-2)."""
        return await scan(self.services.engine, library_id, root, directory)

    async def import_files(
        self, library_id: int, root: Path, directory: str = ".", *, created_by: int | None = None
    ) -> ImportResult:
        """``boardtape.pipeline.import_dir.queue_import`` with this pipeline's backend (IMP-3)."""
        return await queue_import(
            self.services.engine,
            self.services.backend,
            library_id,
            root,
            directory,
            created_by=created_by,
        )

    async def add_item(
        self,
        *,
        library_id: int,
        source_instance_id: int,
        ref: SourceRef,
        metadata: SourceMetadata | None = None,
        created_by: int | None = None,
    ) -> Added:
        """``boardtape.pipeline.ingest.add_item`` with this pipeline's engine and backend."""
        return await add_item(
            self.services.engine,
            self.services.backend,
            library_id=library_id,
            source_instance_id=source_instance_id,
            ref=ref,
            metadata=metadata,
            created_by=created_by,
        )
