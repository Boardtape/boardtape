# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The plugin install directory and discovery at startup (ADR-0015, ADR-0024, CFG-4).

Every plugin here is synthetic, written into a temporary data directory the way
``pip install --target <data_dir>/plugins`` would lay it out.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from at_head import at_head
from fastapi.testclient import TestClient

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.plugins import (
    LoadedPlugin,
    QuarantinedPlugin,
    discover,
    install_directory,
    load_plugins,
)
from boardtape.plugins import install as install_module
from boardtape.plugins.install import (
    OpenPath,
    add_install_directory,
    open_paths,
    warn_if_others_can_write,
)

ECHO_MODULE = "boardtape_synthetic_echo"
BROKEN_MODULE = "boardtape_synthetic_broken"

#: A player plugin that passes every registry check.
ECHO_SOURCE = """
from pydantic import BaseModel


class Config(BaseModel):
    pass


class EchoPlayer:
    id = "synthetic_echo"
    version = "0.1.0"
    requires_sdk = ">=0.1.0.dev0"
    capabilities = frozenset()
    config_model = Config

    def __init__(self, config, context):
        self.config = config

    async def health(self):
        return None

    async def aclose(self):
        return None

    def wants(self):
        return None

    async def notify(self, changes, ctx):
        return None
"""

BROKEN_SOURCE = 'raise RuntimeError("synthetic import failure")\n'


def install(
    plugins: Path,
    dist: str,
    module: str,
    source: str,
    entry_points: str,
) -> None:
    """Lay out one distribution as ``pip install --target`` does."""
    plugins.mkdir(parents=True, exist_ok=True)
    (plugins / f"{module}.py").write_text(source, encoding="utf-8")
    info = plugins / f"{dist.replace('-', '_')}-0.1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {dist}\nVersion: 0.1.0\n", encoding="utf-8"
    )
    (info / "entry_points.txt").write_text(entry_points, encoding="utf-8")


def install_echo(plugins: Path) -> None:
    install(
        plugins,
        "synthetic-echo",
        ECHO_MODULE,
        ECHO_SOURCE,
        f"[boardtape.players]\nsynthetic_echo = {ECHO_MODULE}:EchoPlayer\n",
    )


def install_broken(plugins: Path) -> None:
    install(
        plugins,
        "synthetic-broken",
        BROKEN_MODULE,
        BROKEN_SOURCE,
        f"[boardtape.players]\nsynthetic_broken = {BROKEN_MODULE}:Broken\n",
    )


@pytest.fixture(autouse=True)
def restore_import_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test gets its own sys.path, and its synthetic modules are forgotten."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    yield
    for name in (ECHO_MODULE, BROKEN_MODULE):
        sys.modules.pop(name, None)
    importlib.invalidate_caches()


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "data"


def make_settings(data_dir: Path) -> Settings:
    database = DatabaseSettings(url=f"sqlite+aiosqlite:///{data_dir / 'boardtape.db'}")
    settings = Settings(data_dir=data_dir, database=database)
    at_head(settings)
    return settings


def by_name(
    results: list[LoadedPlugin | QuarantinedPlugin],
) -> dict[str, LoadedPlugin | QuarantinedPlugin]:
    return {result.name: result for result in results}


def test_the_install_directory_is_plugins_under_the_data_directory(tmp_path: Path):
    assert install_directory(Path("/data")) == Path("/data/plugins")
    relative = install_directory(Path("data"))
    assert relative.is_absolute() and relative == Path(os.getcwd(), "data", "plugins")


def test_the_directory_is_appended_once(data_dir: Path):
    plugins = install_directory(data_dir)
    plugins.mkdir(parents=True)
    before = list(sys.path)
    assert add_install_directory(plugins)
    assert add_install_directory(plugins)
    assert sys.path == [*before, str(plugins)]


def test_a_missing_directory_is_neither_added_nor_created(data_dir: Path):
    plugins = install_directory(data_dir)
    before = list(sys.path)
    assert not add_install_directory(plugins)
    assert sys.path == before and not plugins.exists()


def test_pth_files_in_the_directory_are_not_run(data_dir: Path):
    plugins = install_directory(data_dir)
    plugins.mkdir(parents=True)
    marker = data_dir / "pth-ran"
    (plugins / "synthetic.pth").write_text(
        f"import pathlib; pathlib.Path({str(marker)!r}).touch()\n", encoding="utf-8"
    )
    load_plugins(data_dir)
    assert not marker.exists()


def test_a_plugin_in_the_directory_is_discovered(data_dir: Path):
    plugins = install_directory(data_dir)
    install_echo(plugins)
    assert "synthetic_echo" not in by_name(discover())
    echo = by_name(load_plugins(data_dir))["synthetic_echo"]
    assert isinstance(echo, LoadedPlugin)
    assert echo.group == "boardtape.players" and echo.distribution == "synthetic-echo"
    assert not echo.first_party


def test_the_app_starts_and_lists_a_plugin_whose_import_raises(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The issue's check: CFG-4's "failed to load", and the server still starts."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    plugins = install_directory(data_dir)
    install_broken(plugins)
    install_echo(plugins)
    app = create_app(make_settings(data_dir))
    assert app.state.plugins == []  # nothing is imported before startup
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/api/v1/system/health").status_code == 200
        found = by_name(app.state.plugins)
    broken = found["synthetic_broken"]
    assert isinstance(broken, QuarantinedPlugin)
    assert broken.group == "boardtape.players"
    assert broken.error == "RuntimeError: synthetic import failure"
    assert broken.version == "0.1.0"  # its distribution's: the class was never made
    assert isinstance(found["synthetic_echo"], LoadedPlugin)
    tracklists = found["1001tracklists"]
    assert isinstance(tracklists, LoadedPlugin) and tracklists.first_party


def test_unreadable_metadata_quarantines_only_its_distribution(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """One entry_points.txt that isn't UTF-8 would make entry_points() raise for all."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    plugins = install_directory(data_dir)
    install_echo(plugins)
    info = plugins / "synthetic_garbled-0.1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: synthetic-garbled\nVersion: 0.1.0\n", encoding="utf-8"
    )
    (info / "entry_points.txt").write_bytes(b"[boardtape.players]\nx = m:\xff\n")
    app = create_app(make_settings(data_dir))
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/api/v1/system/health").status_code == 200
        found = by_name(app.state.plugins)
    garbled = found[info.name]
    assert isinstance(garbled, QuarantinedPlugin)
    assert garbled.group == "" and garbled.value == str(info)
    assert garbled.error.startswith("UnicodeDecodeError: ")
    assert isinstance(found["synthetic_echo"], LoadedPlugin)
    assert isinstance(found["1001tracklists"], LoadedPlugin)


def test_unreadable_name_metadata_quarantines_the_plugin(data_dir: Path):
    plugins = install_directory(data_dir)
    install_echo(plugins)
    (plugins / "synthetic_echo-0.1.0.dist-info" / "METADATA").write_bytes(b"Name: \xff\n")
    echo = by_name(load_plugins(data_dir))["synthetic_echo"]
    assert isinstance(echo, QuarantinedPlugin)
    assert echo.error.startswith("UnicodeDecodeError: ")


def test_a_copy_already_installed_with_boardtape_wins(data_dir: Path):
    """As with entry_points(), the first distribution of a name on sys.path counts."""
    plugins = install_directory(data_dir)
    plugins.mkdir(parents=True)
    info = plugins / "boardtape-0.0.1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: boardtape\nVersion: 0.0.1\n", encoding="utf-8"
    )
    (info / "entry_points.txt").write_text(
        f"[boardtape.players]\nsynthetic_echo = {ECHO_MODULE}:EchoPlayer\n", encoding="utf-8"
    )
    garbled = plugins / "synthetic_garbled-0.1.0.dist-info"
    garbled.mkdir()
    (garbled / "entry_points.txt").write_bytes(b"\xff")
    found = by_name(load_plugins(data_dir))
    assert "synthetic_echo" not in found  # the shadow copy's entry points are not read
    assert isinstance(found["1001tracklists"], LoadedPlugin)


# Who can write the install directory (ADR-0024).

requires_posix = pytest.mark.skipif(os.name == "nt", reason="mode bits mean nothing on Windows")

#: A user id that is neither the test's nor root's.
OTHER_UID = 54321


def install_both(data_dir: Path) -> Path:
    """Install the echo and broken plugins, with modes that pass the check."""
    plugins = install_directory(data_dir)
    install_echo(plugins)
    install_broken(plugins)
    data_dir.chmod(0o755)
    plugins.chmod(0o755)
    for entry in plugins.iterdir():
        entry.chmod(0o755 if entry.is_dir() else 0o644)
    return plugins


def warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.name == install_module.__name__ and record.levelno >= logging.WARNING
    ]


def owned_by_another_user(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    """Report ``target`` as owned by another user: a test cannot chown it."""
    real = install_module._owner_and_mode  # pyright: ignore[reportPrivateUsage]

    def owner_and_mode(path: Path) -> tuple[int, int]:
        owner, mode = real(path)
        return (OTHER_UID if path == target else owner), mode

    monkeypatch.setattr(install_module, "_owner_and_mode", owner_and_mode)


def assert_every_plugin_loads(results: list[LoadedPlugin | QuarantinedPlugin]) -> None:
    """The check changes nothing but the log: plugins load, and fail, as before."""
    found = by_name(results)
    assert isinstance(found["synthetic_echo"], LoadedPlugin)
    assert isinstance(found["synthetic_broken"], QuarantinedPlugin)
    assert isinstance(found["1001tracklists"], LoadedPlugin)


def checked_path(data_dir: Path, which: str) -> Path:
    plugins = install_directory(data_dir)
    return {
        "data_dir": Path(os.path.abspath(data_dir)),
        "install directory": plugins,
        "top-level entry": plugins / f"{ECHO_MODULE}.py",
        "top-level directory": plugins / "synthetic_echo-0.1.0.dist-info",
    }[which]


WHICH = ["data_dir", "install directory", "top-level entry", "top-level directory"]


@requires_posix
def test_a_directory_that_passes_logs_nothing(data_dir: Path, caplog: pytest.LogCaptureFixture):
    install_both(data_dir)
    caplog.set_level(logging.DEBUG)
    assert_every_plugin_loads(load_plugins(data_dir))
    assert warnings(caplog) == []


@requires_posix
def test_group_write_does_not_count(data_dir: Path, caplog: pytest.LogCaptureFixture):
    plugins = install_both(data_dir)
    data_dir.chmod(0o775)
    plugins.chmod(0o2775)
    (plugins / f"{ECHO_MODULE}.py").chmod(0o664)
    assert_every_plugin_loads(load_plugins(data_dir))
    assert warnings(caplog) == []


@requires_posix
def test_root_counts_as_the_servers_own(data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    plugins = install_both(data_dir)
    real = install_module._owner_and_mode  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(install_module, "_owner_and_mode", lambda path: (0, real(path)[1]))
    assert open_paths(data_dir, plugins, os.geteuid()) == []


@requires_posix
@pytest.mark.parametrize("which", WHICH)
def test_a_path_others_can_write_warns_and_plugins_still_load(
    data_dir: Path, caplog: pytest.LogCaptureFixture, which: str
):
    plugins = install_both(data_dir)
    target = checked_path(data_dir, which)
    target.chmod(0o777 if target.is_dir() else 0o666)
    results = load_plugins(data_dir)
    assert_every_plugin_loads(results)
    assert str(plugins) in sys.path
    [record] = warnings(caplog)
    assert record.levelno == logging.WARNING
    message = record.getMessage()
    assert f"{target} is owned by uid {os.geteuid()} with mode " in message
    assert "(others can write it), and 0 other path(s) fail" in message
    assert "run code as Boardtape" in message
    assert "chmod o-w" in message and "chown" in message


@requires_posix
@pytest.mark.parametrize("which", WHICH)
def test_a_path_another_user_owns_warns_and_plugins_still_load(
    data_dir: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, which: str
):
    plugins = install_both(data_dir)
    target = checked_path(data_dir, which)
    owned_by_another_user(monkeypatch, target)
    results = load_plugins(data_dir)
    assert_every_plugin_loads(results)
    assert str(plugins) in sys.path
    [record] = warnings(caplog)
    message = record.getMessage()
    mode = 0o755 if target.is_dir() else 0o644
    assert f"{target} is owned by uid {OTHER_UID} with mode {mode:04o}" in message
    assert "(another user owns it), and 0 other path(s) fail" in message


@requires_posix
def test_the_sticky_bit_is_no_excuse(data_dir: Path):
    plugins = install_both(data_dir)
    plugins.chmod(0o1777)
    assert open_paths(data_dir, plugins, os.geteuid()) == [OpenPath(plugins, os.geteuid(), 0o1777)]


@requires_posix
def test_one_warning_names_the_first_and_counts_the_rest(
    data_dir: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    plugins = install_both(data_dir)
    (plugins / f"{ECHO_MODULE}.py").chmod(0o666)
    (plugins / f"{BROKEN_MODULE}.py").chmod(0o666)
    owned_by_another_user(monkeypatch, plugins)
    assert_every_plugin_loads(load_plugins(data_dir))
    [record] = warnings(caplog)
    message = record.getMessage()
    assert f"{plugins} is owned by uid {OTHER_UID} with mode 0755" in message
    assert "and 2 other path(s) fail" in message


@requires_posix
def test_symbolic_links_are_followed(data_dir: Path, tmp_path: Path):
    plugins = install_both(data_dir)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    elsewhere.chmod(0o777)
    link = plugins / "synthetic_linked"
    link.symlink_to(elsewhere, target_is_directory=True)
    (plugins / "synthetic_dangling").symlink_to(tmp_path / "missing")
    assert open_paths(data_dir, plugins, os.geteuid()) == [OpenPath(link, os.geteuid(), 0o777)]


@requires_posix
def test_nothing_below_the_top_level_is_read(data_dir: Path, caplog: pytest.LogCaptureFixture):
    plugins = install_both(data_dir)
    (plugins / "synthetic_echo-0.1.0.dist-info" / "METADATA").chmod(0o666)
    load_plugins(data_dir)
    assert warnings(caplog) == []


def test_a_missing_directory_is_not_checked(data_dir: Path, caplog: pytest.LogCaptureFixture):
    data_dir.mkdir()
    data_dir.chmod(0o777)
    assert warn_if_others_can_write(data_dir, install_directory(data_dir)) == []
    assert warnings(caplog) == []


def test_there_is_no_check_on_windows(
    data_dir: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    plugins = install_directory(data_dir)
    plugins.mkdir(parents=True)
    data_dir.chmod(0o777)
    with monkeypatch.context() as patch:
        patch.setattr(os, "name", "nt")
        assert warn_if_others_can_write(data_dir, plugins) == []
    assert warnings(caplog) == []
