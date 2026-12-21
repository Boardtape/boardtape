# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The bookmarklet generator (work package 7.5; CFG-7, HA-12).

``clients/bookmarklet/test/addresses.json`` is the one list of accepted and
refused addresses: ``build.mjs``'s own tests read it too. The tests that need
the build script skip without Node; CI sets ``BOARDTAPE_REQUIRE_NODE``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape import bookmarklet
from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import Actor, Via
from boardtape.bookmarklet import AddressRefused, TemplateMissing, make_bookmarklet
from boardtape.config import Settings
from boardtape.db.engine import create_engine
from boardtape.db.models import Role

CLIENT = Path(__file__).parents[3] / "clients" / "bookmarklet"
ADDRESSES = json.loads((CLIENT / "test" / "addresses.json").read_text(encoding="utf-8"))
PLACEHOLDER = "%22__BOARDTAPE_BASE__%22"


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A template of nothing but the placeholder, for tests that need no real one."""
    template = tmp_path / "bookmarklet.txt"
    template.write_text(f"javascript:a({PLACEHOLDER})\n", encoding="ascii")
    monkeypatch.setattr(bookmarklet, "TEMPLATE", template)
    return template


@pytest.mark.parametrize("address", ADDRESSES["accepted"], ids=repr)
def test_the_shared_list_accepts(stub: Path, address: dict[str, Any]):
    assert make_bookmarklet(address["origin"], address["path"]).opens == address["opens"]


@pytest.mark.parametrize("address", ADDRESSES["refused"], ids=repr)
def test_the_shared_list_refuses(stub: Path, address: dict[str, Any]):
    with pytest.raises(AddressRefused):
        make_bookmarklet(address["origin"], address["path"])


# ---------------------------------------------------------------- against the build script


def node(*args: str) -> None:
    subprocess.run(
        ["node", *args], cwd=CLIENT, check=True, capture_output=True, text=True, timeout=60
    )


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Callable[[], Path]:
    """The template and, for every accepted address, the build script's own link."""
    if shutil.which("node") is None:
        if os.environ.get("BOARDTAPE_REQUIRE_NODE"):
            pytest.fail("node is not installed but BOARDTAPE_REQUIRE_NODE is set")
        pytest.skip("node is not installed")
    folder = tmp_path_factory.mktemp("bookmarklet")
    node("build.mjs", "--template", str(folder / "bookmarklet.txt"))
    script = """
      const [module, list, out] = process.argv.slice(1);
      const { build } = await import(module);
      const { readFileSync, writeFileSync } = await import("node:fs");
      const { accepted } = JSON.parse(readFileSync(list, "utf8"));
      writeFileSync(out, JSON.stringify(accepted.map((a) => build(a.origin, a.path ?? undefined))));
    """
    links = str(folder / "links.json")
    module = (CLIENT / "build.mjs").as_uri()
    node(
        "--input-type=module", "-e", script, module, str(CLIENT / "test" / "addresses.json"), links
    )
    return lambda: folder


def test_the_link_is_the_build_scripts_own(
    built: Callable[[], Path], monkeypatch: pytest.MonkeyPatch
):
    folder = built()
    monkeypatch.setattr(bookmarklet, "TEMPLATE", folder / "bookmarklet.txt")
    links = json.loads((folder / "links.json").read_text(encoding="utf-8"))
    assert len(links) == len(ADDRESSES["accepted"]) > 0
    for address, link in zip(ADDRESSES["accepted"], links, strict=True):
        assert make_bookmarklet(address["origin"], address["path"]).link == link, address


# ---------------------------------------------------------------- a package without it


@pytest.mark.parametrize("content", [None, "javascript:a()", f"{PLACEHOLDER}{PLACEHOLDER}"])
def test_a_package_built_without_it_says_so(stub: Path, content: str | None):
    if content is None:
        stub.unlink()
    else:
        stub.write_text(content, encoding="ascii")
    with pytest.raises(TemplateMissing):
        make_bookmarklet("https://bt.example")


# ---------------------------------------------------------------- the route


type Ask = Callable[..., Awaitable[httpx.Response]]


@pytest.fixture
async def ask(stub: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Ask]:
    """Asks for a bookmarklet as ``role``, or as nobody. The database is only ever opened."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'bookmarklet.db'}")

    async def request(role: str | None = Role.ADMIN, **params: str) -> httpx.Response:
        async def source(request: Request, db: AsyncSession) -> Actor | None:
            return (role and Actor(user_id=1, role=role, via=Via.SESSION, credential_id=1)) or None

        app = create_app(Settings())
        app.state.engine = engine
        app.state.actor_sources = (source,)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            return await client.get("/api/v1/bookmarklet", params=params)

    yield request
    await engine.dispose()


async def test_an_administrator_gets_the_link_and_what_it_opens(ask: Ask):
    r = await ask(origin="http://homeassistant.local:8123/", path="/boardtape")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "opens": "http://homeassistant.local:8123/boardtape/ingest/bookmarklet",
        "link": "javascript:a(%22http%3A%2F%2Fhomeassistant.local%3A8123%2Fboardtape%22)",
    }


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"origin": "https://bt.example/boardtape"}, "origin"),
        # HA-12: Home Assistant's Ingress address, whichever parameter holds it.
        ({"origin": "http://ha.example:8123/api/hassio_ingress/Synthetic_Token-0123"}, "origin"),
        (
            {"origin": "http://ha.example:8123", "path": "/api/hassio_ingress/Synthetic_Token-0"},
            "path",
        ),
        ({"origin": "https://bt.example", "path": ""}, "path"),
    ],
)
async def test_a_refused_address_names_its_parameter(ask: Ask, params: dict[str, str], field: str):
    r = await ask(**params)
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["code"] == "request.invalid"
    assert [(f["location"], f["field"], f["code"]) for f in body["fields"]] == [
        ("query", field, f"bookmarklet.{field}_invalid")
    ]


async def test_only_an_administrator_makes_one(ask: Ask):
    assert (await ask(None, origin="https://bt.example")).status_code == 401
    assert (await ask("viewer", origin="https://bt.example")).status_code == 403


async def test_a_package_without_it_answers_503(ask: Ask, stub: Path):
    stub.unlink()
    r = await ask(origin="https://bt.example")
    assert (r.status_code, r.json()["code"]) == (503, "bookmarklet.not_built")
