# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""*Update yt-dlp now* (SRC-8, ADR-0005, work package 7.4), against a local package index.

Every test serves synthetic wheels from ``package_index.PackageIndex`` on
127.0.0.1: nothing reaches the Python package index, YouTube or any other
host. The bundled yt-dlp is the one installed in the test environment; the
synthetic releases are far newer (2099) or far older (2001) than it.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from package_index import PackageIndex, plugin, solver, ytdlp
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.setup import create_administrator
from boardtape.builtin.source_youtube import YouTubeConfig, YouTubeSource, override, versions
from boardtape.builtin.source_youtube.runner import find_ytdlp
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, DevelopmentSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import AuditEntry
from boardtape_sdk import HealthStatus
from boardtape_sdk.testing import FakePluginContext

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a POSIX launcher")

NEWER, NEWEST, LATEST = "2099.1.1", "2099.2.1", "2099.3.1"
OLDER = "2001.1.1"


def _installed(package: str) -> str:
    found = versions.package_version(package)
    assert found is not None, f"{package} is installed with the server"
    return found


BUNDLED = _installed("yt-dlp")
BUNDLED_PLUGIN = _installed("bgutil-ytdlp-pot-provider")
PLUGIN_MAJOR = int(BUNDLED_PLUGIN.split(".")[0])
#: A release of the bundled plugin's major version, and one of the next major.
PLUGIN_SAME, PLUGIN_NEXT = f"{PLUGIN_MAJOR}.99.0", f"{PLUGIN_MAJOR + 1}.0.0"
NOW = dt.datetime(2026, 12, 21, 9, 30, tzinfo=dt.UTC)


@pytest.fixture(autouse=True)
def _no_tools_directory() -> Iterator[None]:
    """No test leaves its tools directory where a later one would look."""
    yield
    override.configure(None)


@pytest.fixture
def index() -> Iterator[PackageIndex]:
    found = PackageIndex()
    found.add("bgutil-ytdlp-pot-provider", PLUGIN_SAME, plugin())
    found.add("bgutil-ytdlp-pot-provider", PLUGIN_NEXT, plugin())
    found.start()
    yield found
    found.stop()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    found = tmp_path / "data" / override.TOOLS_DIR
    override.configure(found)
    return found


def updater(root: Path, index: PackageIndex) -> override.Updater:
    return override.Updater(root, index.url, clock=lambda: NOW)


def installed_versions(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir())


# ---- installing a newer one -------------------------------------------------------------


async def test_a_newer_yt_dlp_is_installed_tested_and_used(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    index.add("yt-dlp", OLDER, ytdlp(OLDER))
    done = await updater(root, index).update()
    assert (done.outcome, done.newest, done.bundled, done.used) == (
        "installed",
        NEWER,
        BUNDLED,
        NEWER,
    )
    assert done.replaced is None
    assert done.installed is not None
    # Its plugin is the newest of the bundled major, never the next major.
    assert done.installed.packages == {
        "yt-dlp": NEWER,
        "bgutil-ytdlp-pot-provider": PLUGIN_SAME,
    }
    assert installed_versions(root) == [NEWER, "active.json"]
    assert json.loads((root / "active.json").read_text()) == {"version": NEWER}
    assert sorted(index.files_asked()) == [
        f"bgutil_ytdlp_pot_provider-{PLUGIN_SAME}-py3-none-any.whl",
        f"yt_dlp-{NEWER}-py3-none-any.whl",
    ]

    # Every download from now on runs it.
    launcher = root / NEWER / "yt-dlp"
    assert find_ytdlp() == launcher
    source = YouTubeSource(YouTubeConfig(), FakePluginContext())
    assert source.ytdlp == launcher
    # It runs the code it was installed with, with only its own plugin directory.
    ran = await asyncio.to_thread(
        subprocess.run,
        [launcher, "--ignore-config", "-x"],
        capture_output=True,
        text=True,
        cwd=root,
    )
    said = json.loads(ran.stdout)
    assert said["argv"] == [
        "--no-plugin-dirs",
        "--plugin-dirs",
        str(root / NEWER / "plugins"),
        "--ignore-config",
        "-x",
    ]
    assert Path(said["file"]).is_relative_to(root / NEWER / "lib")

    # CFG-8: the rows say which one and why, and what it runs with.
    rows = {c.id: c for c in await versions.check_versions(launcher)}
    assert rows["yt-dlp"].status == HealthStatus.OK and rows["yt-dlp"].version == NEWER
    assert rows["yt-dlp"].message == (
        "Installed by Update yt-dlp now on 2026-12-21 09:30 UTC, and used because it is "
        f"newer than the yt-dlp installed with Boardtape ({BUNDLED})."
    )
    assert rows["pot-plugin"].version == PLUGIN_SAME
    assert rows["challenge-solver"].version == versions.package_version("yt-dlp-ejs")


async def test_a_launcher_runs_from_a_path_with_spaces(tmp_path: Path, index: PackageIndex):
    root = tmp_path / "Application Support" / "data" / override.TOOLS_DIR
    override.configure(root)
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    await updater(root, index).update()
    ran = await asyncio.to_thread(
        subprocess.run, [root / NEWER / "yt-dlp", "--version"], capture_output=True, text=True
    )
    assert ran.stdout.strip() == NEWER


async def test_the_challenge_solver_it_pins_is_installed_beside_it(root: Path, index: PackageIndex):
    solver_version = "99.0.1"
    index.add("yt-dlp", NEWER, ytdlp(NEWER), [f'yt-dlp-ejs=={solver_version}; extra == "default"'])
    index.add("yt-dlp-ejs", solver_version, solver())
    index.add("yt-dlp-ejs", "99.0.2", solver())
    done = await updater(root, index).update()
    assert done.installed is not None
    assert done.installed.packages["yt-dlp-ejs"] == solver_version
    rows = {c.id: c for c in await versions.check_versions(done.installed.executable)}
    assert rows["challenge-solver"].version == solver_version


async def test_a_requirement_the_server_meets_needs_nothing_more(root: Path, index: PackageIndex):
    index.add(
        "yt-dlp",
        NEWER,
        ytdlp(NEWER),
        ['packaging>=1; extra == "default"', 'unknown-thing>=1; extra == "curl-cffi"'],
    )
    done = await updater(root, index).update()
    assert done.installed is not None and set(done.installed.packages) == {
        "yt-dlp",
        "bgutil-ytdlp-pot-provider",
    }


async def test_a_requirement_the_server_does_not_meet_stops_it(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER), ['packaging>=9999; extra == "default"'])
    with pytest.raises(override.UpdateError) as refused:
        await updater(root, index).update()
    assert refused.value.code == "yt_dlp.needs_newer_boardtape"
    assert "packaging>=9999" in refused.value.message
    assert installed_versions(root) == []
    assert find_ytdlp() != root / NEWER / "yt-dlp"


# ---- the self-test ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("files", "why"),
    [
        (ytdlp(NEWER, says="2099.9.9"), "did not say its version 2099.1.1 (it said '2099.9.9')"),
        (ytdlp(NEWER, exit_code=2), "did not say its version"),
        ({"yt_dlp/__init__.py": "raise ImportError('synthetic')\n"}, "did not say its version"),
    ],
)
async def test_a_yt_dlp_that_fails_its_self_test_is_not_used(
    root: Path, index: PackageIndex, files: dict[str, str], why: str
):
    index.add("yt-dlp", NEWER, files)
    with pytest.raises(override.UpdateError) as refused:
        await updater(root, index).update()
    assert refused.value.code == "yt_dlp.self_test_failed"
    assert why in refused.value.message
    assert installed_versions(root) == [], "nothing of it is kept"
    assert override.active(root) is None
    assert find_ytdlp() != root / NEWER / "yt-dlp"


async def test_a_plugin_that_does_not_import_fails_the_self_test(root: Path, index: PackageIndex):
    index.projects.pop("bgutil-ytdlp-pot-provider")
    index.add("bgutil-ytdlp-pot-provider", PLUGIN_SAME, plugin(http_module=False))
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    with pytest.raises(override.UpdateError) as refused:
        await updater(root, index).update()
    assert refused.value.code == "yt_dlp.self_test_failed"
    assert "PO-token plugin did not import" in refused.value.message


async def test_a_failed_self_test_keeps_the_one_in_use(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    await updater(root, index).update()
    index.add("yt-dlp", NEWEST, ytdlp(NEWEST, exit_code=1))
    with pytest.raises(override.UpdateError):
        await updater(root, index).update()
    assert installed_versions(root) == [NEWER, "active.json"]
    assert find_ytdlp() == root / NEWER / "yt-dlp"


# ---- not newer, already current ---------------------------------------------------------


async def test_nothing_newer_than_the_bundled_one_installs_nothing(root: Path, index: PackageIndex):
    index.add("yt-dlp", OLDER, ytdlp(OLDER))
    index.add("yt-dlp", BUNDLED, ytdlp(BUNDLED))
    done = await updater(root, index).update()
    assert (done.outcome, done.newest, done.used) == ("not_newer", BUNDLED, BUNDLED)
    assert index.files_asked() == [], "no wheel is downloaded"
    assert installed_versions(root) == []
    assert find_ytdlp() != root / BUNDLED / "yt-dlp"


async def test_prereleases_and_yanked_releases_are_not_offered(root: Path, index: PackageIndex):
    index.add("yt-dlp", "2099.1.1.dev0", ytdlp("2099.1.1.dev0"))
    index.add("yt-dlp", "2099.1.2rc1", ytdlp("2099.1.2rc1"))
    index.add("yt-dlp", NEWEST, ytdlp(NEWEST), yanked=True)
    index.add("yt-dlp", LATEST, ytdlp(LATEST), tag="cp312-cp312-manylinux_2_28_x86_64")
    index.add("yt-dlp", OLDER, ytdlp(OLDER))
    done = await updater(root, index).update()
    assert (done.outcome, done.newest) == ("not_newer", OLDER)


async def test_the_newest_already_in_use_is_current(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    await updater(root, index).update()
    asked = len(index.files_asked())
    done = await updater(root, index).update()
    assert (done.outcome, done.used) == ("current", NEWER)
    assert len(index.files_asked()) == asked


async def test_one_previous_generation_is_kept(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    await updater(root, index).update()
    index.add("yt-dlp", NEWEST, ytdlp(NEWEST))
    done = await updater(root, index).update()
    assert (done.used, done.replaced) == (NEWEST, NEWER)
    assert installed_versions(root) == [NEWER, NEWEST, "active.json"]
    index.add("yt-dlp", LATEST, ytdlp(LATEST))
    await updater(root, index).update()
    assert installed_versions(root) == [NEWEST, LATEST, "active.json"]
    assert find_ytdlp() == root / LATEST / "yt-dlp"


async def test_one_update_runs_at_a_time(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    tools = updater(root, index)
    first, second = await asyncio.gather(tools.update(), tools.update(), return_exceptions=True)
    assert isinstance(first, override.Outcome) and first.outcome == "installed"
    assert isinstance(second, override.UpdateError) and second.code == "yt_dlp.update_running"


# ---- superseded by a newer image --------------------------------------------------------


async def test_a_newer_image_supersedes_it(
    root: Path, index: PackageIndex, monkeypatch: pytest.MonkeyPatch
):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    await updater(root, index).update()
    index.add("yt-dlp", NEWEST, ytdlp(NEWEST))
    await updater(root, index).update()
    assert find_ytdlp() == root / NEWEST / "yt-dlp"

    # The next image bundles a yt-dlp as new as the one in use.
    monkeypatch.setattr(override, "bundled_version", lambda: NEWEST)
    assert override.effective() is None, "not used, even before startup deactivates it"
    assert find_ytdlp() != root / NEWEST / "yt-dlp"
    gone = await override.supersede()
    assert gone is not None and gone.version == NEWEST
    assert installed_versions(root) == [], "deactivated, and every generation deleted"
    assert await override.supersede() is None


async def test_a_newer_one_still_in_use_is_not_superseded(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    await updater(root, index).update()
    assert await override.supersede() is None
    assert find_ytdlp() == root / NEWER / "yt-dlp"


async def test_a_damaged_installation_is_not_used(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    await updater(root, index).update()
    (root / NEWER / "installed.json").write_text("{}")
    assert override.effective() is None
    (root / NEWER / "installed.json").unlink()
    (root / "active.json").write_text(json.dumps({"version": "../../elsewhere"}))
    assert override.active() is None


# ---- what the index may give ------------------------------------------------------------


async def test_a_wheel_that_does_not_match_its_hash_is_refused(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER), sha256="0" * 64)
    with pytest.raises(override.UpdateError) as refused:
        await updater(root, index).update()
    assert (refused.value.code, refused.value.status) == ("yt_dlp.hash_mismatch", 502)
    assert installed_versions(root) == []


async def test_a_redirect_is_never_followed(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    index.redirects.add(f"/files/yt_dlp-{NEWER}-py3-none-any.whl")
    with pytest.raises(override.UpdateError) as refused:
        await updater(root, index).update()
    assert refused.value.code == "yt_dlp.index_unavailable"
    assert "redirected" in refused.value.message
    assert not any("elsewhere" in r for r in index.requests)


async def test_plain_http_is_refused_off_the_index_host(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    index.file_base = "http://elsewhere.invalid/files/"
    with pytest.raises(override.UpdateError) as refused:
        await updater(root, index).update()
    assert "is not an HTTPS address" in refused.value.message


async def test_an_index_that_does_not_answer_is_retryable(root: Path):
    tools = override.Updater(root, "http://127.0.0.1:9/simple/")
    with pytest.raises(override.UpdateError) as refused:
        await tools.update()
    assert (refused.value.code, refused.value.status, refused.value.retryable) == (
        "yt_dlp.index_unavailable",
        502,
        True,
    )
    assert refused.value.hint == (
        "Check that this server can reach pypi.org over HTTPS, then try again."
    )


async def test_a_wheel_with_a_path_outside_it_is_refused(root: Path, index: PackageIndex):
    index.add("yt-dlp", NEWER, {**ytdlp(NEWER), "../escaped.py": "# synthetic\n"})
    with pytest.raises(override.UpdateError) as refused:
        await updater(root, index).update()
    assert refused.value.code == "yt_dlp.bad_wheel"
    assert not (root.parent / "escaped.py").exists()


def test_the_package_index_setting_is_an_http_url():
    assert DevelopmentSettings().package_index is None
    assert DevelopmentSettings(package_index="http://127.0.0.1:1/simple").package_index == (
        "http://127.0.0.1:1/simple/"
    )
    for wrong in ("ftp://127.0.0.1/", "127.0.0.1/simple", "https://u:p@example.invalid/"):
        with pytest.raises(ValidationError):
            DevelopmentSettings(package_index=wrong)


# ---- the route, its audit entries, and startup ------------------------------------------

USERNAME, ADMIN_PASSWORD = "synthetic-admin", "synthetic-password-0123"
UPDATE = "/api/v1/plugins/youtube/yt-dlp/update"


async def _administrator(url: str) -> None:
    engine = create_engine(url)
    async with engine.connect() as conn:
        await immediate(conn)
        async with AsyncSession(bind=conn) as db:
            await create_administrator(db, USERNAME, ADMIN_PASSWORD)
            await db.commit()
        await conn.commit()
    await engine.dispose()


async def _audit(url: str) -> list[AuditEntry]:
    engine = create_engine(url)
    async with AsyncSession(engine) as db:
        found = list(await db.scalars(select(AuditEntry).order_by(AuditEntry.id)))
    await engine.dispose()
    return found


@pytest.fixture
def server(tmp_path: Path, index: PackageIndex, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """``start()``: a signed-in client of an instance whose package index is ``index``."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    data = tmp_path / "data"
    data.mkdir()
    url = f"sqlite+aiosqlite:///{data / 'boardtape.db'}"
    boot = Settings(
        data_dir=data,
        database=DatabaseSettings(url=url),
        development=DevelopmentSettings(package_index=index.url),
    )
    migrate.upgrade("head", boot)
    asyncio.run(_administrator(url))
    clients: list[TestClient] = []

    def start(*, sign_in: bool = True) -> TestClient:
        client = TestClient(create_app(boot), base_url="http://localhost")
        client.__enter__()
        clients.append(client)
        if sign_in:
            body = {"username": USERNAME, "password": ADMIN_PASSWORD}
            assert client.post("/api/v1/auth/sign-in", json=body).status_code == 204
        return client

    def stop(client: TestClient) -> None:
        clients.remove(client)
        client.__exit__(None, None, None)

    start.stop = stop  # type: ignore[attr-defined]
    start.url = url  # type: ignore[attr-defined]
    start.root = data / override.TOOLS_DIR  # type: ignore[attr-defined]
    yield start
    for client in clients:
        client.__exit__(None, None, None)


def test_update_now_through_the_api_is_audited(server: Any, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    c = server()
    answer = c.post(UPDATE)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {
        "outcome": "installed",
        "newest": NEWER,
        "bundled": BUNDLED,
        "used": NEWER,
        "replaced": None,
        "message": f"yt-dlp {NEWER} is installed, and the next download uses it.",
    }
    again = c.post(UPDATE).json()
    assert (again["outcome"], again["message"]) == (
        "current",
        f"yt-dlp {NEWER} is the newest, and it is already in use.",
    )

    # What the YouTube section shows: the new one, and why.
    (default,) = c.get("/api/v1/plugins/instances", params={"kind": "source"}).json()["items"]
    rows = c.get(f"/api/v1/plugins/instances/{default['id']}/downloader").json()["items"]
    (row,) = [r for r in rows if r["id"] == "yt-dlp"]
    assert row["version"] == NEWER and "Update yt-dlp now" in row["message"]

    entries = [e for e in asyncio.run(_audit(server.url)) if e.action == "plugins.update_yt_dlp"]
    assert [e.details["outcome"] for e in entries] == ["installed", "current"]
    assert entries[0].actor_kind == "user" and entries[0].target_type == "tool"
    assert entries[0].details == {
        "outcome": "installed",
        "newest": NEWER,
        "bundled_version": BUNDLED,
        "used": NEWER,
        "replaced": None,
    }


def test_a_refused_update_answers_with_its_reason_and_is_audited(server: Any, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER, exit_code=3))
    c = server()
    answer = c.post(UPDATE)
    assert answer.status_code == 409
    body = answer.json()
    assert body["code"] == "yt_dlp.self_test_failed" and body["hint"]
    (entry,) = [e for e in asyncio.run(_audit(server.url)) if e.action == "plugins.update_yt_dlp"]
    assert entry.details == {"outcome": "refused", "code": "yt_dlp.self_test_failed"}


def test_update_now_needs_an_administrator(server: Any, index: PackageIndex):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    c = server(sign_in=False)
    assert c.post(UPDATE).status_code == 401
    assert index.requests == [], "nothing is asked of the index"


def test_startup_supersedes_it_and_audits_that(
    server: Any, index: PackageIndex, monkeypatch: pytest.MonkeyPatch
):
    index.add("yt-dlp", NEWER, ytdlp(NEWER))
    c = server()
    assert c.post(UPDATE).json()["outcome"] == "installed"
    server.stop(c)

    monkeypatch.setattr(override, "bundled_version", lambda: NEWER)  # the next image's
    server()
    assert installed_versions(server.root) == []
    (entry,) = [
        e for e in asyncio.run(_audit(server.url)) if e.action == "plugins.yt_dlp_superseded"
    ]
    assert entry.actor_kind == "system"
    assert entry.details == {"version": NEWER, "bundled_version": NEWER}


def test_startup_contacts_no_index(server: Any, index: PackageIndex):
    server()
    assert index.requests == []


@pytest.mark.parametrize("text", ["/opt/venv/bin/python", "/odd path/it's/python3"])
def test_the_launcher_names_its_python_for_sh_and_for_python(text: str):
    import ast

    quoted = override._quoted(text)  # pyright: ignore[reportPrivateUsage]
    assert ast.literal_eval(quoted) == text
    said = subprocess.run(["/bin/sh", "-c", f"printf %s {quoted}"], capture_output=True, text=True)
    assert said.stdout == text
