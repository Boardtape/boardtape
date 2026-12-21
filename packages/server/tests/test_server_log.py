# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The server's log (OPS-2): one line per event, as text or as JSON.

``parse`` reads a line back in either format and fails on anything that is not
one, so the tests of whole runs, a pipeline's and ``serve``'s, prove that
nothing else reaches standard output. That no secret does is tested in
``test_secrets_in_output.py``. All data is synthetic.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import warnings
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from pipeline_harness import (
    CLOSING,
    PLUGINS,
    WARM_UP,
    ThumbnailSource,
    World,
    make_instances,
    make_worker,
    make_world,
    wait_for,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typer.testing import CliRunner

from boardtape import cli
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import Job, PerformanceState
from boardtape.jobs.context import JOB_LOGGER, WorkerJobContext, job_of, logging_as_job
from boardtape.jobs.redact import RedactingFilter
from boardtape.logging import JsonFormatter, ServerLogHandler, TextFormatter, server_log
from boardtape.plugins.registry import LoadedPlugin
from boardtape_sdk import DownloadedMedia, JobContext, SourceItem

FORMATS = ["text", "json"]
LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
TEXT_LINE = re.compile(
    r"(?P<time>\S+) (?P<level>[A-Z]+) (?P<logger>[\w.\-]+)"
    r"(?: job=(?P<job_id>\d+))?: (?P<message>.*)"
)
JSON_FIELDS = {"time", "level", "logger", "job_id", "message", "exception", "stack"}

#: A title that tries to add a line, and fields, of its own.
FORGED = "2026-01-01T00:00:00.000Z CRITICAL boardtape job=999: forged"
HOSTILE_TITLE = f'Synthetic Set\n{FORGED}\r\n{{"job_id": 999}}\x1b[2K\u2028{FORGED}'


def parse(line: str, log_format: str) -> dict[str, Any]:
    """The fields of one line of the log; fails unless the whole line is one event."""
    if log_format == "json":
        event = json.loads(line)
        assert isinstance(event, dict)
        assert {"time", "level", "logger", "message"} <= event.keys() <= JSON_FIELDS, line
        assert all(type(v) is (int if k == "job_id" else str) for k, v in event.items()), line
    else:
        match = TEXT_LINE.fullmatch(line)
        assert match, f"not a line of the log: {line!r}"
        event = {k: v for k, v in match.groupdict().items() if v is not None}
        if "job_id" in event:
            event["job_id"] = int(event["job_id"])
    assert event["level"] in LEVELS, line
    assert dt.datetime.fromisoformat(event["time"]).utcoffset() == dt.timedelta(0), line
    return event


def parse_all(output: str, log_format: str) -> list[dict[str, Any]]:
    # splitlines() breaks at every character that any reader might take for a line's end.
    return [parse(line, log_format) for line in output.splitlines()]


@contextmanager
def logging_to(stream: io.TextIOBase) -> Iterator[ServerLogHandler]:
    """``server_log()`` with ``stream`` as standard output."""
    with contextlib.redirect_stdout(stream):  # the log keeps the stream it starts with
        log = server_log()
        server = log.__enter__()
    try:
        yield server
    finally:
        log.__exit__(None, None, None)


# ---------------------------------------------------------------- one event


def record(message: object, *args: object, **fields: Any) -> logging.LogRecord:
    made = logging.LogRecord(
        fields.pop("name", "boardtape.synthetic"),
        fields.pop("level", logging.INFO),
        __file__,
        1,
        message,
        args,
        fields.pop("exc_info", None),
        sinfo=fields.pop("stack", None),
    )
    made.created = 1767323045.678
    vars(made).update(fields)
    return made


def test_the_two_formats():
    event = record("Fetching %s.", "a synthetic set", job_id=7)
    assert TextFormatter().format(event) == (
        "2026-01-02T03:04:05.678Z INFO boardtape.synthetic job=7: Fetching a synthetic set."
    )
    assert json.loads(JsonFormatter().format(event)) == {
        "time": "2026-01-02T03:04:05.678Z",
        "level": "INFO",
        "logger": "boardtape.synthetic",
        "job_id": 7,
        "message": "Fetching a synthetic set.",
    }


@pytest.mark.parametrize("formatter", [TextFormatter(), JsonFormatter()], ids=FORMATS)
def test_a_value_from_outside_forges_neither_a_line_nor_a_field(formatter: logging.Formatter):
    log_format = "json" if isinstance(formatter, JsonFormatter) else "text"
    every_character = "".join(map(chr, range(0x2100))) + "\ud800"
    try:
        raise RuntimeError(HOSTILE_TITLE)
    except RuntimeError as exc:
        failure = (type(exc), exc, exc.__traceback__)
    for event in (
        record("Found %s", HOSTILE_TITLE),
        record("Found %s", every_character),
        record(HOSTILE_TITLE, exc_info=failure),
        record("Found it", stack=HOSTILE_TITLE),
        record("job=999: forged"),  # what a job's field looks like, in the message
        record("Found it", name=f"synthetic {HOSTILE_TITLE}: job=999"),
        record("Found it", job_id=HOSTILE_TITLE),
    ):
        line = formatter.format(event)
        assert len(line.splitlines()) == 1
        assert line.isprintable() or log_format == "text"  # text keeps spaces of all kinds
        assert "\x1b" not in line
        fields = parse(line, log_format)
        assert "job_id" not in fields
        assert fields["level"] == "INFO"


def test_json_keeps_a_message_as_it_was():
    line = JsonFormatter().format(record("Found %s", HOSTILE_TITLE))
    assert json.loads(line)["message"] == f"Found {HOSTILE_TITLE}"


def test_text_keeps_titles_in_any_script_readable():
    title = "Синтетика \u5408\u6210 S\u00fdnth\u00e9tique"
    assert TextFormatter().format(record(title)).endswith(f": {title}")


@pytest.mark.parametrize("formatter", [TextFormatter(), JsonFormatter()], ids=FORMATS)
def test_a_traceback_is_part_of_its_event(formatter: logging.Formatter):
    try:
        raise RuntimeError("synthetic failure")
    except RuntimeError as exc:
        event = record("It stopped", exc_info=(type(exc), exc, exc.__traceback__))
    line = formatter.format(event)
    assert "It stopped" in line and "Traceback" in line and "synthetic failure" in line
    # As a plugin's or a job's logger leaves it: text only.
    RedactingFilter().filter(event)
    assert event.exc_info is None
    assert formatter.format(event) == line


@pytest.mark.parametrize(
    ("levelno", "name"), [(5, "DEBUG"), (25, "INFO"), (35, "WARNING"), (60, "CRITICAL")]
)
def test_a_level_of_a_library_s_own_takes_a_known_name(levelno: int, name: str):
    line = TextFormatter().format(record("x", level=levelno))
    assert parse(line, "text")["level"] == name


def test_a_bad_format_string_is_still_an_event():
    line = TextFormatter().format(record("%d items", "many"))
    assert "'%d items'" in parse(line, "text")["message"]


def test_a_job_s_id_is_its_logger_s_or_the_context_s(tmp_path: Path):
    assert job_of(record("x")) is None
    with logging_as_job(3):
        assert job_of(record("x")) == 3
        assert job_of(record("x", job_id=4)) == 4
    assert job_of(record("x")) is None

    # A job's own logger carries it into a thread that no context follows.
    context = WorkerJobContext(
        job_id=12,
        library_id=None,
        attempt=1,
        workdir=tmp_path,
        http=None,  # type: ignore[arg-type]
        clock=lambda: dt.datetime.now(dt.UTC),
    )
    seen: list[int | None] = []
    handler = logging.Handler()
    handler.emit = lambda r: seen.append(job_of(r))  # type: ignore[method-assign]
    JOB_LOGGER.addHandler(handler)
    try:
        thread = threading.Thread(target=context.log.info, args=("from a thread",))
        thread.start()
        thread.join()
    finally:
        JOB_LOGGER.removeHandler(handler)
    assert seen == [12]


# ---------------------------------------------------------------- the handler


@pytest.mark.parametrize("log_format", FORMATS)
def test_events_before_the_format_is_known_are_held(log_format: Any):
    stdout = io.StringIO()
    log = logging.getLogger("boardtape.synthetic")
    with logging_to(stdout) as server:
        log.info("first")
        assert stdout.getvalue() == ""
        server.use(log_format)
        log.info("second")
    log.warning("after")
    messages = [event["message"] for event in parse_all(stdout.getvalue(), log_format)]
    assert messages == ["first", "second"]


def test_events_are_written_as_text_when_the_format_is_never_known():
    stdout = io.StringIO()
    with logging_to(stdout):
        logging.getLogger("boardtape.synthetic").warning("held")
    assert [event["message"] for event in parse_all(stdout.getvalue(), "text")] == ["held"]


def test_the_log_takes_in_warnings_and_leaves_nothing_behind():
    stdout = io.StringIO()
    root = logging.getLogger()
    names = ["", "boardtape", "uvicorn", "uvicorn.error", "uvicorn.access"]
    before = (list(root.handlers), [logging.getLogger(n).level for n in names])
    with logging_to(stdout) as server:
        server.use("text")
        with warnings.catch_warnings():
            warnings.simplefilter("always")
            warnings.warn("synthetic\nwarning", UserWarning, stacklevel=1)
        logging.getLogger("synthetic.library").info("a library's chatter is left out")
        logging.getLogger("synthetic.library").warning("a library's warning is not")
    after = (list(root.handlers), [logging.getLogger(n).level for n in names])
    assert after == before
    events = parse_all(stdout.getvalue(), "text")
    assert [event["logger"] for event in events] == ["py.warnings", "synthetic.library"]


def test_a_stream_that_is_not_utf_8_loses_no_line():
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(raw, encoding="ascii")
    with logging_to(stdout) as server:
        server.use("text")
        logging.getLogger("boardtape.synthetic").info("S\u00fdnthetic")
    assert raw.getvalue().endswith(b": S\\xfdnthetic\n")


def test_a_line_that_cannot_be_written_says_so_without_its_content(
    capsys: pytest.CaptureFixture[str],
):
    stdout = io.StringIO()

    class Unprintable:
        def __str__(self) -> str:
            raise ValueError("synthetic-content")

        __repr__ = __str__

    with logging_to(stdout) as server:
        server.use("text")
        server.handle(record(Unprintable()))
    assert stdout.getvalue() == ""
    assert capsys.readouterr().err == "error: a log line could not be written: ValueError\n"


# ---------------------------------------------------------------- the setting


def test_an_unknown_format_is_refused_at_start(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(cli, "run_server", lambda *_: pytest.fail("the server started"))
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BOARDTAPE__LOG__FORMAT", "synthetic-xml")
    result = CliRunner().invoke(cli.app, ["serve"])
    assert result.exit_code == 1
    assert result.output == (
        "error: invalid configuration: log.format: Input should be 'text' or 'json'\n"
    )


def test_the_format_can_come_from_config_yaml(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from boardtape.config import Settings

    assert Settings().log.format == "text"
    config = tmp_path / "config.yaml"
    config.write_text("log:\n  format: json\n", encoding="utf-8")
    monkeypatch.setenv("BOARDTAPE_CONFIG", str(config))
    assert Settings().log.format == "json"


# ---------------------------------------------------------------- a full pipeline run


class TalkativeSource(ThumbnailSource):
    """A source that logs in every way a plugin can, and fails unexpectedly on ``CLOSING``."""

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        ctx.log.info("job log: %s", HOSTILE_TITLE)
        self.context.log.info("instance log: %s", HOSTILE_TITLE)  # type: ignore[union-attr]
        logging.getLogger("synthetic_plugin").warning("module log: %s", HOSTILE_TITLE)
        if item.ref.id == CLOSING:
            raise RuntimeError(HOSTILE_TITLE)
        return await super().download(item, ctx)


@asynccontextmanager
async def talkative_world(tmp_path: Path) -> AsyncIterator[World]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'log.db'}", echo=True)
    plugins = [
        LoadedPlugin("boardtape.sources", "fake", TalkativeSource, "synthetic"),
        *(plugin for plugin in PLUGINS if plugin.group != "boardtape.sources"),
    ]
    async with httpx.AsyncClient() as http:
        instances = make_instances(http, plugins)
        try:
            await migrate.upgrade_async(engine)
            yield await make_world(engine, instances, tmp_path / "library", tmp_path / "work")
        finally:
            await instances.aclose()
            await engine.dispose()


@pytest.mark.ffmpeg
@pytest.mark.parametrize("log_format", FORMATS)
async def test_every_line_of_a_full_pipeline_run_parses(log_format: Any, tmp_path: Path):
    """One recording published and one whose job stops on an unexpected error, with SQL echoed."""
    stdout = io.StringIO()
    with logging_to(stdout) as server:
        server.use(log_format)
        async with talkative_world(tmp_path) as world:
            await world.add_player()
            worker = make_worker(world)
            await worker.start()
            try:
                published = await world.add(WARM_UP)
                failed = await world.add(CLOSING)
                await wait_for(world.engine, published, PerformanceState.PUBLISHED)
                await wait_for(world.engine, failed, PerformanceState.NEEDS_ATTENTION)
            finally:
                await worker.stop(dt.timedelta(seconds=2))
            async with AsyncSession(world.engine) as db:
                jobs = {
                    (job.performance_id, job.kind): job.id for job in await db.scalars(select(Job))
                }

    events = parse_all(stdout.getvalue(), log_format)
    downloads = {jobs[published, "pipeline.download"], jobs[failed, "pipeline.download"]}
    for start in ("job log", "instance log", "module log"):
        said = [event for event in events if event["message"].startswith(start)]
        assert {event["job_id"] for event in said} == downloads, start
    # Every step of the published one has lines of its own: at least its SQL.
    steps = {job_id for (performance_id, _), job_id in jobs.items() if performance_id == published}
    assert len(steps) >= 6
    assert steps <= {event.get("job_id") for event in events}
    # The worker's line about the failure, with the traceback, is one event of that job.
    (stopped,) = [event for event in events if "unexpected error" in event["message"]]
    assert stopped["level"] == "ERROR"
    assert stopped["job_id"] == jobs[failed, "pipeline.download"]
    assert "Traceback" in stopped.get("exception", stopped["message"])
    assert 999 not in {event.get("job_id") for event in events}


# ---------------------------------------------------------------- a real server


@pytest.fixture
def serve_env(tmp_path: Path) -> Iterator[dict[str, str]]:
    yield {
        **os.environ,
        "BOARDTAPE__DATA_DIR": str(tmp_path / "data"),
        "BOARDTAPE__SERVER__PORT": "0",
        "BOARDTAPE__DATABASE__ECHO": "true",
        "BOARDTAPE__DEVELOPMENT__FAKE_JOBS": "true",
        "BOARDTAPE__SYNTHETIC": "1",  # logged while the settings are read
    }


@pytest.mark.parametrize("log_format", FORMATS)
def test_every_line_serve_writes_to_standard_output_parses(
    log_format: str, tmp_path: Path, serve_env: dict[str, str]
):
    """``serve`` in a process of its own: start, requests, a job and stop, with SQL echoed."""
    out, err = tmp_path / "stdout", tmp_path / "stderr"
    with out.open("wb") as stdout, err.open("wb") as stderr:
        server = subprocess.Popen(
            [sys.executable, "-m", "boardtape", "serve"],
            env={**serve_env, "BOARDTAPE__LOG__FORMAT": log_format},
            stdout=stdout,
            stderr=stderr,
        )
        try:
            address = _wait_for(out, r"Uvicorn running on (http://127\.0\.0\.1:\d+)", server)
            token = _wait_for(err, r"(?m)^Boardtape setup token: (\S+)$", server)
            with httpx.Client(base_url=address) as client:
                client.get("/api/v1/libraries", headers={"Host": "synthetic.invalid"})
                account = {"username": "synthetic-admin", "password": "synthetic-password"}
                client.post("/api/v1/setup", json={**account, "token": token})
                client.post("/api/v1/auth/sign-in", json=account)
                queued = client.post(
                    "/api/v1/development/fake-jobs", json={"steps": 1, "step_seconds": 0}
                )
                assert queued.status_code == 201, queued.text
            job_id = queued.json()["id"]
            _wait_for(out, rf"(Fake job {job_id}, run 1: step 1 of 1)", server)
        except AssertionError as exc:
            exc.add_note(f"standard error:\n{err.read_text('utf-8')}")
            raise
        finally:
            server.send_signal(signal.SIGTERM)
            server.wait(timeout=30)

    events = parse_all(out.read_text("utf-8"), log_format)
    said = {(event["logger"], event["message"]) for event in events}
    assert (
        "boardtape.config.settings",
        "ignoring environment variable BOARDTAPE__SYNTHETIC: Boardtape has no such setting",
    ) in said
    assert ("uvicorn.error", "Application startup complete.") in said
    assert ("uvicorn.error", "Application shutdown complete.") in said
    loggers = {logger for logger, _ in said}
    assert {"uvicorn.access", "boardtape.api.guards", "sqlalchemy.engine.Engine"} <= loggers
    (step,) = [event for event in events if event["message"].startswith("Fake job")]
    assert step["job_id"] == job_id
    # What serve prints for a person stays as it was, on standard error.
    printed = err.read_text("utf-8").splitlines()
    assert [line.split()[0] for line in printed] == ["Upgraded", "Boardtape", "No"]


def _wait_for(path: Path, pattern: str, server: subprocess.Popen[bytes]) -> str:
    import time

    deadline = time.monotonic() + 60
    while True:
        text = path.read_text("utf-8")
        if match := re.search(pattern, text):
            return match[1]
        assert server.poll() is None and time.monotonic() < deadline, f"no {pattern!r} in:\n{text}"
        time.sleep(0.05)
