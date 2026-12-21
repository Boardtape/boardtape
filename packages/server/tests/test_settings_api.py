# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The boot-time settings in effect and where each came from (work package 7.1; CFG-2, SEC-7).

All data is synthetic, and every password is made for the run, so that a test
can search a whole answer for it.
"""

from __future__ import annotations

import json
import secrets as std_secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import Request
from pydantic import BaseModel, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import Actor, Via
from boardtape.config import Settings
from boardtape.config.effective import EffectiveSetting, effective_settings, without_credentials
from boardtape.config.settings import _setting_names
from boardtape.db.engine import create_engine
from boardtape.db.models import Role

HIDDEN = "[redacted]"


def synthetic(label: str) -> str:
    return f"synthetic-{label}-{std_secrets.token_urlsafe(12)}"


type WriteConfig = Callable[[str], Path]


@pytest.fixture(autouse=True)
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WriteConfig:
    """Writes config.yaml, which is empty until then; no other source gives anything."""

    def write(text: str) -> Path:
        path = tmp_path / "config.yaml"
        path.write_text(text, encoding="utf-8")
        monkeypatch.setenv("BOARDTAPE_CONFIG", str(path))
        return path

    write("")
    return write


@pytest.fixture
def secrets_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "secrets"
    directory.mkdir()
    monkeypatch.setenv("BOARDTAPE_SECRETS_DIR", str(directory))
    return directory


def by_name(settings: Settings) -> dict[str, EffectiveSetting]:
    found = effective_settings(settings)
    names = {s.name: s for s in found}
    assert len(names) == len(found)  # each is there once
    return names


def origin(setting: EffectiveSetting) -> tuple[str, str | None]:
    return setting.origin, setting.origin_name


# ---------------------------------------------------------------- which, and from where


def test_every_setting_is_listed_once_and_none_by_hand():
    found = by_name(Settings())
    leaves = {n.replace("__", ".") for n in _setting_names()}
    leaves -= {name.partition(".")[0] for name in leaves if "." in name}
    assert set(found) == leaves
    assert all(origin(s) == ("default", None) for s in found.values())


def test_each_setting_says_where_its_value_came_from(
    config: WriteConfig, secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    file = config("server:\n  port: 9000\n  host: 0.0.0.0\ntools:\n  ffmpeg: /synthetic/ffmpeg\n")
    (secrets_dir / "SERVER__Host").write_text("127.0.0.1\n", encoding="utf-8")
    monkeypatch.setenv("BOARDTAPE__SERVER__PORT", "9100")
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", "")  # empty: unset
    found = by_name(Settings())
    port, host, ffmpeg = (found[n] for n in ("server.port", "server.host", "tools.ffmpeg"))
    assert (port.value, *origin(port)) == (9100, "environment", "BOARDTAPE__SERVER__PORT")
    assert (host.value, *origin(host)) == (
        "127.0.0.1",
        "secret_file",
        str(secrets_dir / "SERVER__Host"),
    )
    assert (ffmpeg.value, *origin(ffmpeg)) == ("/synthetic/ffmpeg", "config_file", str(file))
    assert origin(found["tools.ffprobe"]) == ("default", None)
    assert found["server.base_url"].is_set is False
    assert port.environment_variable == "BOARDTAPE__SERVER__PORT"


def test_a_section_given_whole_names_what_gave_it(
    secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("BOARDTAPE__SERVER", json.dumps({"port": 9100}))
    (secrets_dir / "tools").write_text(json.dumps({"ffmpeg": "/synthetic"}), encoding="utf-8")
    found = by_name(Settings())
    assert origin(found["server.port"]) == ("environment", "BOARDTAPE__SERVER")
    assert origin(found["server.host"]) == ("default", None)
    assert origin(found["tools.ffmpeg"]) == ("secret_file", str(secrets_dir / "tools"))


def test_the_origin_is_the_one_at_startup(config: WriteConfig, monkeypatch: pytest.MonkeyPatch):
    config("server:\n  port: 9000\n")
    settings = Settings()
    config("")
    monkeypatch.setenv("BOARDTAPE__SERVER__PORT", "9100")
    port = by_name(settings)["server.port"]
    assert (port.value, port.origin) == (9000, "config_file")


def test_an_option_of_serve_wins(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE__SERVER__PORT", "9100")
    found = {s.name: s for s in effective_settings(Settings(), {"server.port": 0})}
    assert (found["server.port"].value, *origin(found["server.port"])) == (
        0,
        "command_line",
        "--port",
    )
    assert found["server.host"].origin == "default"


def test_a_value_derived_from_another_setting_is_a_default(tmp_path: Path):
    found = by_name(Settings(data_dir=tmp_path))
    assert origin(found["data_dir"]) == ("override", None)
    assert found["work_dir"].value == str(tmp_path / "work")
    assert origin(found["work_dir"]) == ("default", None)
    assert origin(found["database.url"]) == ("default", None)


# ---------------------------------------------------------------- settings nobody has heard of


class Deeper(BaseModel):
    level: int = 1


class Novel(BaseModel):
    flavour: str = "plain"
    token_holder: SecretStr | None = None
    spares: list[SecretStr] = []
    smtp_password: str = ""  # declared as plain text by mistake
    links: list[str] = []
    labels: dict[str, str] = {}
    deeper: Deeper = Deeper()


class NovelSettings(Settings):
    novel: Novel = Novel()


def novel(**values: Any) -> tuple[dict[str, EffectiveSetting], str]:
    found = by_name(NovelSettings(novel=Novel(**values)))
    return found, repr(list(found.values()))


def test_a_setting_nobody_has_heard_of_is_listed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE__NOVEL__FLAVOUR", "synthetic")
    monkeypatch.setenv("BOARDTAPE__NOVEL__DEEPER__LEVEL", "3")
    found = by_name(NovelSettings())
    assert found["novel.flavour"].value == "synthetic"
    assert origin(found["novel.flavour"]) == ("environment", "BOARDTAPE__NOVEL__FLAVOUR")
    assert found["novel.deeper.level"].value == 3
    assert origin(found["novel.deeper.level"])[1] == "BOARDTAPE__NOVEL__DEEPER__LEVEL"


def test_a_secret_setting_says_only_whether_it_is_set():
    value = synthetic("secret")
    found, everything = novel(token_holder=value, spares=[value], smtp_password=value)
    for name in ("novel.token_holder", "novel.spares", "novel.smtp_password"):
        setting = found[name]
        assert (setting.secret, setting.is_set, setting.value) == (True, True, None)
    assert value not in everything
    unset, _ = novel()
    for name in ("novel.token_holder", "novel.spares", "novel.smtp_password"):
        assert (unset[name].secret, unset[name].is_set) == (True, False)


def test_a_password_inside_a_value_is_replaced_at_any_depth():
    value = synthetic("secret")
    found, everything = novel(
        links=[f"https://someone:{value}@synthetic.example.test/a"],
        labels={"api_key": value, "plain": "shown", "link": f"https://{value}@synthetic.test"},
    )
    assert value not in everything
    assert found["novel.links"].value == [f"https://{HIDDEN}@synthetic.example.test/a"]
    assert found["novel.labels"].value["plain"] == "shown"


def test_no_setting_today_is_hidden_by_its_name_alone():
    """The name rule errs on the side of hiding: a new setting it catches wrongly shows up here."""
    assert [s.name for s in effective_settings(Settings()) if s.secret] == []


# ---------------------------------------------------------------- database.url


@pytest.mark.parametrize(
    ("form", "shown"),
    [
        ("postgresql+psycopg://bt:{}@db:5432/bt", f"postgresql+psycopg://{HIDDEN}@db:5432/bt"),
        ("postgresql+psycopg://{}@db/bt", f"postgresql+psycopg://{HIDDEN}@db/bt"),
        ("postgresql+psycopg://db/bt?password={}", f"postgresql+psycopg://db/bt?{HIDDEN}"),
        # The name itself percent-encoded, which SQLAlchemy decodes.
        ("postgresql+psycopg://db/bt?p%61ssword={}", f"postgresql+psycopg://db/bt?{HIDDEN}"),
        # Characters a password should have had encoded.
        ("postgresql+psycopg://bt:a/{}@db/bt", f"postgresql+psycopg://{HIDDEN}@db/bt"),
        ("postgresql+psycopg://bt:a@{}@db/bt", f"postgresql+psycopg://{HIDDEN}@db/bt"),
        ("postgresql+psycopg://bt:a?{}@db/bt", f"postgresql+psycopg://{HIDDEN}"),
        ("postgresql+psycopg://bt:{}#b@db/bt", f"postgresql+psycopg://{HIDDEN}"),
        ("postgresql+psycopg://bt:b@db/bt?password=a@{}", f"postgresql+psycopg://{HIDDEN}"),
    ],
)
def test_a_password_in_the_database_url_is_never_shown(
    monkeypatch: pytest.MonkeyPatch, form: str, shown: str
):
    value = synthetic("password")
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", form.format(value))
    settings = Settings()
    setting = by_name(settings)["database.url"]
    assert setting.value == shown
    assert (setting.is_set, setting.origin) == (True, "environment")
    assert value not in repr(effective_settings(settings))
    assert value not in repr(settings._given)


@pytest.mark.parametrize(
    "text",
    ["data/boardtape.db", "sqlite+aiosqlite:////data/boardtape.db", "https://bt.example.test/x"],
)
def test_text_without_a_credential_is_shown_as_it_is(text: str):
    assert without_credentials(text) == text


# ---------------------------------------------------------------- the route


type Ask = Callable[..., Awaitable[httpx.Response]]


@pytest.fixture
async def ask(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Ask]:
    """Asks for the settings as ``role``, or as nobody. The database is only ever opened."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'settings.db'}")

    async def request(role: str | None, method: str = "GET") -> httpx.Response:
        async def source(request: Request, db: AsyncSession) -> Actor | None:
            return (role and Actor(user_id=1, role=role, via=Via.SESSION, credential_id=1)) or None

        app = create_app(Settings())
        app.state.engine = engine
        app.state.actor_sources = (source,)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            return await client.request(method, "/api/v1/settings")

    yield request
    await engine.dispose()


async def test_an_administrator_reads_the_settings(ask: Ask, monkeypatch: pytest.MonkeyPatch):
    password = synthetic("password")
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", f"postgresql+psycopg://bt:{password}@db/bt")
    r = await ask(Role.ADMIN)
    assert r.status_code == 200, r.text
    assert password not in r.text
    items = {i["name"]: i for i in r.json()["items"]}
    assert items["database.url"] == {
        "name": "database.url",
        "environment_variable": "BOARDTAPE__DATABASE__URL",
        "value": f"postgresql+psycopg://{HIDDEN}@db/bt",
        "secret": False,
        "is_set": True,
        "origin": "environment",
        "origin_name": "BOARDTAPE__DATABASE__URL",
    }
    assert items["server.allowed_hosts"]["value"] == []
    # Another work package's setting, which nothing here names outside this test.
    assert (items["log.format"]["value"], items["log.format"]["origin"]) == ("text", "default")


async def test_only_an_administrator_reads_them_and_nobody_changes_them(ask: Ask):
    assert (await ask(None)).status_code == 401
    assert (await ask("viewer")).status_code == 403
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert (await ask(Role.ADMIN, method)).status_code == 405
