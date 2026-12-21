# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The setup wizard's first library (work package 4.9; SETUP-5, LIB-1, LIB-3).

Creating the administrator closes the setup routes for good (SETUP-5), so the
wizard's second step makes the first library with the session that setup
signed the administrator in with, through the routes every client uses: a
local storage instance (``POST /api/v1/plugins/instances``), then the library
on it (``POST /api/v1/libraries``), which writes the driver's marker. These
tests take that path on a real app, with the plugins discovery found and the
real local storage driver, against temporary folders:

- the wizard's own order of calls, as the UI makes them;
- a folder that holds another library is refused with the driver's code and
  hint, saves no library, and a retry on the same instance with another folder
  succeeds, as the wizard retries (there is no adopt step in v0.1);
- skipping the step leaves no library and no storage instance behind;
- inside Home Assistant (app mode) there is no wizard (ADR-0023 decision 17),
  and the same two routes create a library for an administrator signed in
  through Home Assistant.

All names and paths are synthetic.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.ingress import SUPERVISOR_ADDRESS
from boardtape.builtin.storage_local import MARKER_NAME
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import AuditEntry, Library, PluginInstance

USERNAME = "synthetic-admin"
PASSWORD = "synthetic-password-0123"
SETUP = "/api/v1/setup"
INSTANCES = "/api/v1/plugins/instances"
LIBRARIES = "/api/v1/libraries"

#: What the Supervisor sends with an Ingress request (as in test_home_assistant_sign_in).
INGRESS_PREFIX = "/api/hassio_ingress/Synthetic_Token-0123456789"
INGRESS_HEADERS = {
    "X-Ingress-Path": INGRESS_PREFIX,
    "X-Remote-User-Id": "0123456789abcdef0123456789abcdef",
    "X-Remote-User-Name": "synthetic-admin",
    "X-Remote-User-Display-Name": "Synthetic Admin",
    "X-Remote-User-Groups": "system-admin",
    "X-Hass-Source": "core.ingress",
    "X-Forwarded-Prefix": INGRESS_PREFIX,
}


pytestmark = pytest.mark.usefixtures("not_set_up")


@pytest.fixture(autouse=True)
def no_bundled_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")


def make_app(tmp_path: Path, **kw: Any) -> FastAPI:
    data = tmp_path / "data"
    settings = Settings(
        data_dir=data,
        database=DatabaseSettings(url=f"sqlite+aiosqlite:///{data / 'boardtape.db'}"),
        **kw,
    )
    migrate.upgrade("head", settings)
    return create_app(settings)


def folder(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


def rows(app: FastAPI, model: type[Any]) -> list[Any]:
    async def load() -> list[Any]:
        engine = create_engine(app.state.settings.database_url)
        try:
            async with engine.connect() as connection:
                return list((await connection.execute(select(model).order_by(model.id))).all())
        finally:
            await engine.dispose()

    return asyncio.run(load())


def storage_instances(app: FastAPI) -> list[Any]:
    """The storage instances: the step's, not the default source instance (SRC-9)."""
    return [row for row in rows(app, PluginInstance) if row.kind == "storage"]


def set_up(client: TestClient, app: FastAPI) -> None:
    """The wizard's first step: the administrator, and the session setup signs them in with."""
    token = app.state.setup.issue_token()
    r = client.post(SETUP, json={"token": token, "username": USERNAME, "password": PASSWORD})
    assert r.status_code == 201, r.text


def local_storage(name: str, root: Path) -> dict[str, Any]:
    return {"kind": "storage", "plugin": "local", "name": name, "config": {"root": str(root)}}


# ---- standalone --------------------------------------------------------------------


def test_the_wizard_creates_the_first_library_with_the_setup_session(tmp_path: Path):
    app = make_app(tmp_path)
    root = folder(tmp_path, "library")
    with TestClient(app, base_url="http://localhost") as client:
        set_up(client, app)
        # Setup is closed: the second step cannot be a setup route (SETUP-5).
        assert client.get(SETUP).status_code == 404

        # The step first asks whether a library exists: none does yet.
        assert client.get(LIBRARIES, params={"limit": 1}).json()["items"] == []
        storage = client.post(INSTANCES, json=local_storage("Synthetic Library", root))
        assert storage.status_code == 201, storage.text
        assert storage.json()["state"] == "ready"
        made = client.post(
            LIBRARIES,
            json={"name": "Synthetic Library", "storage_instance_id": storage.json()["id"]},
        )
        assert made.status_code == 201, made.text
        assert client.get(LIBRARIES).json()["items"] == [made.json()]

    library = made.json()
    assert library["storage"] == {
        "id": storage.json()["id"],
        "plugin": "local",
        "name": "Synthetic Library",
    }
    # The defaults the wizard does not ask about (LIB-1, LIB-2, PUB-6).
    assert library["genre"] == "DJ Set"
    assert library["path_layout"] == "{performer}/{date} {title}/{performer} - {title}.m4a"
    # The driver wrote its marker, naming the instance (LIB-3, PUB-8).
    marker = json.loads((root / MARKER_NAME).read_text())
    assert marker["instance"] == storage_instances(app)[0].uid
    # The audit log has the administrator's own entries, in order.
    actions = [row.action for row in rows(app, AuditEntry)]
    assert actions[-2:] == ["plugin_instances.create", "libraries.create"]


def test_a_folder_of_another_library_is_refused_and_the_retry_reuses_the_instance(
    tmp_path: Path,
):
    app = make_app(tmp_path)
    taken = folder(tmp_path, "taken")
    (taken / MARKER_NAME).write_text(json.dumps({"format": 1, "instance": "999"}) + "\n")
    free = folder(tmp_path, "free")
    with TestClient(app, base_url="http://localhost") as client:
        set_up(client, app)
        storage = client.post(INSTANCES, json=local_storage("Synthetic Library", taken)).json()
        body = {"name": "Synthetic Library", "storage_instance_id": storage["id"]}

        refused = client.post(LIBRARIES, json=body)
        assert refused.status_code == 409, refused.text
        error = refused.json()
        assert error["code"] == "storage.other_library"
        assert str(taken) in error["message"]
        assert error["hint"] and MARKER_NAME in error["hint"]
        assert client.get(LIBRARIES).json()["items"] == []

        # A folder that does not exist is refused too, and says so.
        missing = client.patch(
            f"{INSTANCES}/{storage['id']}", json={"config": {"root": str(tmp_path / "nowhere")}}
        )
        assert missing.status_code == 200, missing.text
        absent = client.post(LIBRARIES, json=body)
        assert (absent.status_code, absent.json()["code"]) == (409, "storage.not_a_library")

        # The wizard keeps the instance it made and points it at another folder.
        moved = client.patch(f"{INSTANCES}/{storage['id']}", json={"config": {"root": str(free)}})
        assert moved.status_code == 200, moved.text
        made = client.post(LIBRARIES, json=body)
        assert made.status_code == 201, made.text

    assert len(storage_instances(app)) == 1
    assert len(rows(app, Library)) == 1
    # The other library's marker is left as it was: no adopt step in v0.1.
    assert json.loads((taken / MARKER_NAME).read_text())["instance"] == "999"
    assert json.loads((free / MARKER_NAME).read_text())["instance"] == storage_instances(app)[0].uid


def test_skipping_the_step_leaves_nothing_behind(tmp_path: Path):
    app = make_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as client:
        set_up(client, app)
        assert client.get(LIBRARIES).json()["items"] == []
    assert storage_instances(app) == []
    assert rows(app, Library) == []
    # The one instance is the default source, which startup makes either way (SRC-9).
    assert [(r.kind, r.plugin) for r in rows(app, PluginInstance)] == [("source", "youtube")]


# ---- inside Home Assistant (HA-8, ADR-0023 decision 17) ---------------------------


def test_in_app_mode_there_is_no_wizard_and_the_same_routes_create_the_library(
    tmp_path: Path,
):
    app = make_app(tmp_path, home_assistant=HomeAssistantSettings(enabled=True))
    root = folder(tmp_path, "media")
    with TestClient(app, base_url="http://localhost", client=(SUPERVISOR_ADDRESS, 50000)) as client:
        client.headers.update(INGRESS_HEADERS)
        assert client.get(SETUP).status_code == 404
        storage = client.post(INSTANCES, json=local_storage("Synthetic Media", root))
        assert storage.status_code == 201, storage.text
        made = client.post(
            LIBRARIES, json={"name": "Synthetic Media", "storage_instance_id": storage.json()["id"]}
        )
        assert made.status_code == 201, made.text
        assert client.get(SETUP).status_code == 404

    assert json.loads((root / MARKER_NAME).read_text())["instance"] == storage_instances(app)[0].uid
