# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The worker's job context (ADR-0011, work package 3.2) and the job log writer.

The context is checked against the SDK's ``JobContext`` protocol and the
behaviour ``FakeJobContext`` models: a sync ``progress``, ``emit_warning`` with
a message, a read-only ``cancelled`` flag, and no secrets. All data is synthetic.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import AsyncIterator
from dataclasses import fields
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import Table, select
from sqlalchemy.ext.asyncio import AsyncEngine

from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import JobLog
from boardtape.jobs import DatabaseJobBackend, JobSpec, WorkerJobContext, write_job_log
from boardtape.jobs.context import MAX_LOG_MESSAGE, MAX_PENDING_LOG_ENTRIES, PROGRESS_KEYS
from boardtape_sdk import JobContext
from boardtape_sdk.testing import FakeJobContext

START = dt.datetime(2026, 3, 1, 12, 0, tzinfo=dt.UTC)


def make_context(tmp_path: Path, **overrides: object) -> WorkerJobContext:
    values: dict[str, object] = {
        "job_id": 7,
        "library_id": None,
        "attempt": 2,
        "workdir": tmp_path,
        "clock": lambda: START,
    }
    values.update(overrides)
    return WorkerJobContext(**values)  # type: ignore[arg-type]


def _as_protocol(context: WorkerJobContext) -> JobContext:
    """Pyright fails here if ``WorkerJobContext`` stops satisfying ``JobContext``."""
    return context


def test_it_is_a_job_context_with_the_fakes_surface(tmp_path: Path):
    context = make_context(tmp_path)
    assert isinstance(context, JobContext)
    assert context.job_id == "7"
    assert context.workdir == tmp_path
    fake_names = set(dir(FakeJobContext)) | {f.name for f in fields(FakeJobContext)}
    protocol_names = {"job_id", "workdir", "log", "progress", "emit_warning", "cancelled"}
    assert protocol_names <= fake_names
    assert protocol_names <= set(dir(context))
    assert not hasattr(context, "http"), "a plugin uses its instance's client (ADR-0028)"


def test_it_holds_no_secrets(tmp_path: Path):
    context = make_context(tmp_path)
    assert not hasattr(context, "secrets")
    assert all("secret" not in name.lower() for name in dir(context))


def test_cancelled_is_read_only_and_set_by_the_worker(tmp_path: Path):
    context = make_context(tmp_path)
    assert context.cancelled is False
    with pytest.raises(AttributeError):
        context.cancelled = True  # type: ignore[misc]
    context.request_cancel()
    assert context.cancelled is True


def test_progress_keeps_only_the_latest_report(tmp_path: Path):
    context = make_context(tmp_path)
    assert context.take_progress() is None
    for done in range(10_000):
        context.progress(done / 10_000, stage="download", done=done, total=10_000)
    report = context.take_progress()
    assert report is not None
    assert report == {
        "fraction": 0.9999,
        "stage": "download",
        "message": None,
        "done": 9_999,
        "total": 10_000,
    }
    assert tuple(report) == PROGRESS_KEYS
    assert context.take_progress() is None  # unchanged since


def test_each_report_replaces_the_last_whole(tmp_path: Path):
    context = make_context(tmp_path)
    context.progress(0.5, stage="download", message="half")
    context.progress(stage="remux")
    assert context.take_progress() == {
        "fraction": None,
        "stage": "remux",
        "message": None,
        "done": None,
        "total": None,
    }


@pytest.mark.parametrize(("given", "kept"), [(-0.5, 0.0), (1.7, 1.0), (float("nan"), None)])
def test_an_out_of_range_fraction_is_clamped_not_raised(tmp_path: Path, given, kept):
    context = make_context(tmp_path)
    context.progress(given)
    report = context.take_progress()
    assert report is not None
    assert report["fraction"] == kept


def test_warnings_and_log_records_become_entries(tmp_path: Path):
    context = make_context(tmp_path, library_id=3)
    context.log.debug("not kept")
    context.log.info("downloading %s", "item-1")
    context.emit_warning("synthetic.slow", "The source is slow.", hint="Wait.")
    context.log.error("broken")
    entries = context.take_log()
    assert [(e.level, e.message, e.code, e.hint) for e in entries] == [
        ("info", "downloading item-1", None, None),
        ("warning", "The source is slow.", "synthetic.slow", "Wait."),
        ("error", "broken", None, None),
    ]
    assert {(e.job_id, e.library_id, e.attempt, e.logged_at) for e in entries} == {(7, 3, 2, START)}
    assert context.take_log() == []


def test_a_jobs_log_lines_also_reach_the_server_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    context = make_context(tmp_path)
    with caplog.at_level(logging.INFO, logger="boardtape.jobs.job"):
        context.log.info("synthetic line")
    assert [r.name for r in caplog.records] == ["boardtape.jobs.job.7"]


def test_a_chatty_job_is_capped_and_told_how_much_was_dropped(tmp_path: Path):
    context = make_context(tmp_path)
    for n in range(MAX_PENDING_LOG_ENTRIES + 25):
        context.log.info("line %d", n)
    entries = context.take_log()
    assert len(entries) == MAX_PENDING_LOG_ENTRIES + 1
    assert entries[-1].code == "job.log_lines_dropped"
    assert entries[-1].message.startswith("25 log lines were left out")
    context.log.info("after")
    assert [e.message for e in context.take_log()] == ["after"]


def test_long_messages_are_clipped(tmp_path: Path):
    context = make_context(tmp_path)
    context.emit_warning(
        "synthetic.long", "x" * (MAX_LOG_MESSAGE * 2), hint="y" * MAX_LOG_MESSAGE * 2
    )
    (entry,) = context.take_log()
    assert len(entry.message) == MAX_LOG_MESSAGE
    assert entry.hint is not None and len(entry.hint) == MAX_LOG_MESSAGE


@pytest.fixture
async def sqlite_engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'log.db'}")
    try:
        await migrate.upgrade_async(engine)
        yield engine
    finally:
        await engine.dispose()


async def test_write_job_log_stores_each_entry(sqlite_engine: AsyncEngine, tmp_path: Path):
    backend = DatabaseJobBackend(sqlite_engine, clock=lambda: START)
    job = (await backend.enqueue(JobSpec(kind="synthetic"))).job
    context = make_context(tmp_path, job_id=job.id)
    context.log.info("one")
    context.emit_warning("synthetic.two", "two", hint="hint two")
    await write_job_log(sqlite_engine, context.take_log())
    await write_job_log(sqlite_engine, [])  # nothing to write is fine
    table = cast(Table, JobLog.__table__)
    async with sqlite_engine.connect() as conn:
        rows = (
            await conn.execute(
                select(
                    table.c.job_id,
                    table.c.attempt,
                    table.c.level,
                    table.c.message,
                    table.c.code,
                    table.c.hint,
                    table.c.logged_at,
                ).order_by(table.c.id)
            )
        ).all()
    assert [tuple(row) for row in rows] == [
        (job.id, 2, "info", "one", None, None, START),
        (job.id, 2, "warning", "two", "synthetic.two", "hint two", START),
    ]
