# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Shared fixtures. All data is synthetic; no real artists, sets or video IDs."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from boardtape.auth import setup as setup_module
from boardtape.config import settings as settings_module
from boardtape.media import probe as probe_module
from boardtape.media.probe import ProbeResult

#: Plain helper modules here, such as ``pipeline_harness``, are imported by name:
#: with ``--import-mode=importlib`` pytest puts no test folder on ``sys.path``.
if str(Path(__file__).parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).parent))

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))

#: The PostgreSQL database the tests may change freely. Test modules read it on import.
TEST_DATABASE_ENV = "BOARDTAPE_TEST_DATABASE_URL"


def _use_own_test_database() -> None:
    """In a parallel run (``pytest -n``), give this worker its own PostgreSQL database.

    The tests reset the database they are given, so two workers cannot share
    one. Each makes a fresh ``<database>_<worker>``, such as ``boardtape_gw0``,
    on the same server, and points the variable at it. This runs when pytest
    loads this file, which is before it imports any test module. SQLite tests
    need nothing: each has its own file.
    """
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    url = os.environ.get(TEST_DATABASE_ENV, "")
    if not worker or not url.startswith("postgresql"):
        return
    from sqlalchemy import create_engine, make_url, text

    shared = make_url(url)
    own = shared.set(database=f"{shared.database}_{worker}")
    engine = create_engine(shared, isolation_level="AUTOCOMMIT")
    name = engine.dialect.identifier_preparer.quote_identifier(str(own.database))
    try:
        with engine.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            conn.execute(text(f"CREATE DATABASE {name}"))
    finally:
        engine.dispose()
    os.environ[TEST_DATABASE_ENV] = own.render_as_string(hide_password=False)


_use_own_test_database()


@pytest.fixture(autouse=True)
def isolated_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    """Keep every test away from the developer's config, env and database.

    Without this, ``Settings(data_dir=tmp)`` would still pick up
    ``BOARDTAPE__DATABASE__URL`` or ``./config.yaml`` (the repo root when pytest
    runs there), and migration tests would downgrade a real database.

    ``BOARDTAPE_CONFIG`` points at an empty file and ``BOARDTAPE_SECRETS_DIR``
    at an empty directory rather than missing ones: both must exist when named
    explicitly. They live in their own directory so tests that list
    ``tmp_path`` don't see them.
    """
    for name in list(os.environ):
        if name.startswith("BOARDTAPE__"):
            monkeypatch.delenv(name)
    isolated = tmp_path_factory.mktemp("isolated-settings")
    config = isolated / "config.yaml"
    config.write_text("", encoding="utf-8")
    secrets = isolated / "secrets"
    secrets.mkdir()
    monkeypatch.setenv(settings_module.CONFIG_ENV, str(config))
    monkeypatch.setenv(settings_module.SECRETS_ENV, str(secrets))
    settings_module.get_settings.cache_clear()
    yield
    settings_module.get_settings.cache_clear()


#: The real check, which ``not_set_up`` puts back.
REAL_ADMIN_EXISTS = setup_module.admin_exists


@pytest.fixture(autouse=True)
def instance_is_set_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test's instance has an administrator already, unless it asks for ``not_set_up``.

    Until one exists, every route but health, static assets and setup answers
    a redirect or a ``503`` (SETUP-1), and ``serve`` prints a setup token
    (SETUP-2). Tests of anything else would otherwise each need an
    administrator in their database first.
    """

    async def yes(engine: object) -> bool:
        del engine
        return True

    monkeypatch.setattr(setup_module, "admin_exists", yes)


@pytest.fixture
def not_set_up(instance_is_set_up: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The instance is set up only when its database has an administrator (the real check)."""
    del instance_is_set_up
    monkeypatch.setattr(setup_module, "admin_exists", REAL_ADMIN_EXISTS)


#: Read by typer (at import) or rich, they turn on ANSI styling even when output
#: is captured: GitHub Actions sets GITHUB_ACTIONS, so help and usage errors would
#: come out as "\x1b[1m--check\x1b[0m" there and only there.
COLOR_ENV = ("FORCE_COLOR", "PY_COLORS", "TTY_COMPATIBLE", "GITHUB_ACTIONS")


@pytest.fixture(autouse=True)
def plain_cli_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI output in tests is plain text, whatever the CI environment says."""
    for name in COLOR_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    try:
        from typer import rich_utils
    except ImportError:  # typer without rich: never styled
        return
    # Computed from GITHUB_ACTIONS/FORCE_COLOR/PY_COLORS when typer was imported.
    monkeypatch.setattr(rich_utils, "FORCE_TERMINAL", False)


#: ``UPDATE_GOLDEN=1`` rewrites the golden files, but only in a run that names
#: test_render.py (as CONTRIBUTING documents). Anywhere else, a stray variable
#: would turn every golden comparison into a write followed by a self-comparison.
UPDATE_GOLDEN_ENV = "UPDATE_GOLDEN"
GOLDEN_TEST_FILE = "test_render.py"
_UPDATE_GOLDEN = pytest.StashKey[bool]()


def _names_golden_tests(args: list[str]) -> bool:
    return any(Path(arg.split("::", 1)[0]).name == GOLDEN_TEST_FILE for arg in args)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "ffmpeg: needs ffmpeg and ffprobe on PATH")
    # Removed from the environment either way, so no test can read it directly.
    requested = bool(os.environ.pop(UPDATE_GOLDEN_ENV, ""))
    config.stash[_UPDATE_GOLDEN] = requested and _names_golden_tests(config.args)
    if requested and not config.stash[_UPDATE_GOLDEN]:
        config.issue_config_time_warning(
            pytest.PytestConfigWarning(
                f"{UPDATE_GOLDEN_ENV} ignored: name {GOLDEN_TEST_FILE} to regenerate goldens"
            ),
            stacklevel=2,
        )


@pytest.fixture
def update_golden(request: pytest.FixtureRequest) -> bool:
    """True when this run was asked to rewrite the golden files (see UPDATE_GOLDEN_ENV)."""
    return request.config.stash[_UPDATE_GOLDEN]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if HAS_FFMPEG:
        return
    skip = pytest.mark.skip(reason="ffmpeg/ffprobe not installed")
    for item in items:
        if "ffmpeg" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def probe_stub(monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """Pretend every audio file has a given duration (keyed by source id or '*').

    Patches ``boardtape.media.probe.probe``; code under test must call it through
    the module (``probe_module.probe(...)``) for the stub to apply.
    """
    durations: dict[str, float] = {}

    def fake_probe(path: Path, **_kw) -> ProbeResult:
        for key, value in durations.items():
            if key != "*" and f"[{key}]" in path.name:
                return ProbeResult(duration=value, chapters=())
        if "*" in durations:
            return ProbeResult(duration=durations["*"], chapters=())
        raise AssertionError(f"probe_stub has no duration for {path.name}")

    monkeypatch.setattr(probe_module, "probe", fake_probe)
    return durations


@pytest.fixture(scope="session")
def tiny_m4a(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A real 6 s AAC .m4a with yt-dlp-like tags and embedded cover art."""
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg/ffprobe not installed")
    from mutagen.mp4 import MP4, MP4Cover

    d = tmp_path_factory.mktemp("media")
    audio = d / "tiny.m4a"
    cover = d / "cover.jpg"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
         "sine=frequency=440:duration=6", "-c:a", "aac", "-b:a", "64k", str(audio)],
        check=True,
    )  # fmt: skip
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
         "color=c=blue:s=32x32:d=1", "-frames:v", "1", str(cover)],
        check=True,
    )  # fmt: skip
    mp4 = MP4(audio)
    if mp4.tags is None:
        mp4.add_tags()
    assert mp4.tags is not None
    mp4.tags["\xa9nam"] = ["Synthetic Upload Title"]
    mp4.tags["\xa9ART"] = ["Synthetic Channel - Topic"]
    mp4.tags["covr"] = [MP4Cover(cover.read_bytes(), imageformat=MP4Cover.FORMAT_JPEG)]
    mp4.save()
    return audio
