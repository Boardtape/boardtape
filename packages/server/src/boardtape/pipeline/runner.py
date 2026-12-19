# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The pipeline as the server runs it: one object, its job handlers, and ``add_item``.

``create_app``'s lifespan makes one ``Pipeline`` after the job backend, on
``app.state.pipeline``, and the worker runs its ``handlers()``. A route that
adds a recording calls ``add_item``.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine

from boardtape_sdk import SourceMetadata, SourceRef

from ..config.settings import ToolsSettings
from ..jobs.backend import JobBackend
from ..jobs.worker import JobHandler
from ..plugins.instances import PluginInstances
from .core import DOWNLOAD, INGEST, PLAN, PROBE, PUBLISH, RENDER, Services, pipeline_step
from .ingest import Added, add_item, run_ingest
from .limits import SourceLimiter
from .media import run_download, run_probe
from .plan import run_plan
from .publish import run_publish
from .render import run_render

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
        tools: ToolsSettings,
        limiter: SourceLimiter | None = None,
    ) -> None:
        self.services = Services(
            engine=engine,
            backend=backend,
            instances=instances,
            work_dir=work_dir,
            tools=tools,
            limiter=limiter or SourceLimiter(),
        )

    def handlers(self) -> dict[str, JobHandler]:
        """Each pipeline job kind, with the handler the worker runs for it."""
        steps = {
            INGEST: run_ingest,
            DOWNLOAD: run_download,
            PROBE: run_probe,
            PLAN: run_plan,
            RENDER: run_render,
            PUBLISH: run_publish,
        }
        return {kind: pipeline_step(kind, self.services, run) for kind, run in steps.items()}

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
