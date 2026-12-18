# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The plugin install directory and discovery at startup (ADR-0015, CFG-4).

Every plugin here is synthetic, written into a temporary data directory the way
``pip install --target <data_dir>/plugins`` would lay it out.
"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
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
from boardtape.plugins.install import add_install_directory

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
    return Settings(data_dir=data_dir, database=database)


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
