# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The YouTube source's cookies, proxy, versions and PO-token sidecar (7.3).

No test runs the real yt-dlp for a download, contacts YouTube, or needs a
sidecar: yt-dlp is the stand-in of ``test_youtube_runner.py``, and the sidecar
a small HTTP server of the test's own on this machine. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import sys
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pipeline_harness import PLUGINS, make_worker, make_world, wait_for_job
from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_youtube_runner import FAST, item, make_stand_in, make_youtube, runs, until

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.ingress import SUPERVISOR_ADDRESS
from boardtape.auth.setup import create_administrator
from boardtape.builtin.source_youtube import YouTubeConfig, YouTubeSource, versions
from boardtape.builtin.source_youtube import sidecar as sidecar_module
from boardtape.builtin.source_youtube.credentials import (
    COOKIE_NOTICE,
    check_proxy,
    cookie_values,
    proxy_url,
)
from boardtape.builtin.source_youtube.runner import REDACTED
from boardtape.builtin.source_youtube.sidecar import check_sidecar
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings, YouTubeSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import JobStatus, PluginInstance, PluginKind
from boardtape.pipeline.core import INGEST
from boardtape.plugins.instances import InstanceUnavailable, PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape.secrets import SecretsKey, set_secret
from boardtape_sdk import HealthStatus, SourceKind, SourceRef
from boardtape_sdk.testing import FakeJobContext, FakePluginContext

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")

COOKIE = "SyntheticSapisid0123456789"
COOKIES = f"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\t{COOKIE}\n"
PASSWORD = "synthetic p@ss/word"
ENCODED = "synthetic%20p%40ss%2Fword"
ROOT = Path(__file__).parents[3]


def refusal(**config: Any) -> dict[str, str]:
    """Why ``YouTubeConfig`` refuses ``config``, by the field it is refused at."""
    with pytest.raises(ValidationError) as info:
        YouTubeConfig.model_validate(config)
    assert COOKIE not in str(info.value) and PASSWORD not in str(info.value)
    return {".".join(map(str, e["loc"])): e["msg"] for e in info.value.errors()}


# ---- the notice (CFG-9) ----------------------------------------------------------


def test_the_notice_is_the_accepted_wording():
    found = (ROOT / "docs/prd/0001-phase1-v0.1.md").read_text(encoding="utf-8")
    (line,) = re.findall(r"^- \*\*CFG-9 \(Must\)\.\*\*.*$", found, re.MULTILINE)
    assert f'"{COOKIE_NOTICE}"' in line
    schema = YouTubeConfig.model_json_schema()["properties"]
    assert schema["cookies_notice_acknowledged"]["description"] == COOKIE_NOTICE
    names = list(schema)
    assert names.index("cookies_notice_acknowledged") < names.index("cookies")


def test_cookies_are_refused_until_the_notice_is_acknowledged():
    assert "accept the notice" in refusal(cookies=COOKIES)["cookies"]
    assert (
        "accept the notice"
        in refusal(cookies=COOKIES, cookies_notice_acknowledged=False)["cookies"]
    )
    config = YouTubeConfig(cookies=SecretStr(COOKIES), cookies_notice_acknowledged=True)
    assert COOKIE not in repr(config) and COOKIE not in repr(config.options())
    assert YouTubeConfig(cookies_notice_acknowledged=True).cookies is None


@pytest.mark.parametrize("header", ["Cookie", "cookie", "Authorization", "Proxy-Authorization"])
def test_a_header_is_no_way_round_the_notice(header: str):
    found = refusal(extra_args=["--add-headers", f"{header}:SAPISID={COOKIE}"])
    assert "it is a credential" in found["extra_args"]
    YouTubeConfig(extra_args=("--add-headers", "Accept-Language:en"))


def test_unusable_cookies_are_refused_when_they_are_saved():
    found = refusal(cookies=f"SAPISID={COOKIE}", cookies_notice_acknowledged=True)
    assert "line 1 is not a cookie" in found["cookies"]


# ---- extra_args (CFG-8) ----------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "option", "reason"),
    [
        (["--exec", "true"], "--exec", "run a program"),
        (["--cookies", "/x"], "--cookies", "a setting of their own"),
        (["--proxy", "http://proxy.invalid"], "--proxy", "a setting of its own"),
        (["-o", "/x"], "-o", "where files are written"),
        (["--no-check-certificates"], "--no-check-certificates", "weakens"),
        (["--extractor-args", "youtube:pot_trace=1"], "youtube:pot_trace", "PO tokens"),
    ],
)
def test_a_refused_option_is_named_with_the_reason(args: list[str], option: str, reason: str):
    message = refusal(extra_args=args)["extra_args"]
    assert option in message and reason in message


# ---- the proxy (SRC-5) -----------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["http://proxy.lan:3128", "https://proxy.lan", "socks5://10.0.0.2:1080", "http://[::1]:8080"],
)
def test_a_proxy_address_is_accepted(value: str):
    assert check_proxy(value) == value
    assert check_proxy(f" {value}/ ") == value


@pytest.mark.parametrize(
    "value",
    [
        "proxy.lan:3128",
        "ftp://proxy.lan",
        "socks4://proxy.lan",
        "http://",
        "http://proxy.lan:port",
        "http://proxy.lan:99999",
        "http://[::1",
        "http://proxy.lan/path",
        "http://proxy.lan?x=1",
        "http://proxy lan",
        "http://proxy.lan\\x",
    ],
)
def test_a_wrong_proxy_address_is_refused_beside_its_field(value: str):
    assert set(refusal(proxy=value)) == {"proxy"}


def test_a_proxys_credentials_are_settings_of_their_own():
    found = refusal(proxy=f"http://dj:{PASSWORD.replace(' ', '')}@proxy.lan:3128")
    assert "settings of their own" in found["proxy"] and "ss/word" not in found["proxy"]
    assert "needs a proxy address" in refusal(proxy_password=PASSWORD)[""]


def test_a_proxys_credentials_are_encoded_into_its_url():
    url = proxy_url("socks5://proxy.lan:1080", "dj@home", SecretStr(PASSWORD))
    assert url is not None
    assert url.get_secret_value() == f"socks5://dj%40home:{ENCODED}@proxy.lan:1080"
    assert proxy_url(None, None, None) is None


def test_short_cookie_values_are_not_searched_for():
    """A cookie such as ``PREF=en`` is no credential, and "en" is in most lines."""
    text = COOKIES + ".youtube.com\tTRUE\t/\tFALSE\t0\tPREF\ten\n"
    assert cookie_values(SecretStr(text)) == {COOKIE}


# ---- a run -----------------------------------------------------------------------


def test_the_proxy_password_says_that_the_sidecar_gets_it_too():
    """The bundled plugin sends it on, so the operator is told where they set it."""
    described = YouTubeConfig.model_json_schema()["properties"]["proxy_password"]["description"]
    assert "address, user name and password are also sent to the PO-token sidecar" in described
    assert "https" in described and "a network you trust" in described


def configured(bin_dir: Path) -> YouTubeSource:
    return make_youtube(
        bin_dir,
        cookies=SecretStr(COOKIES),
        cookies_notice_acknowledged=True,
        proxy="http://proxy.invalid:3128",
        proxy_username="dj",
        proxy_password=SecretStr(PASSWORD),
        verbose=True,
    )


async def test_no_credential_reaches_an_argument_or_the_job_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    """SRC-4 and SEC-7, with yt-dlp printing each of them as it can."""
    caplog.set_level(logging.DEBUG, logger="boardtape.test")
    workdir = tmp_path / "job"
    workdir.mkdir()
    source = configured(tmp_path / "bin")
    await source.download(item("BTsingle001"), FakeJobContext(workdir=workdir))

    (run,) = runs(tmp_path / "bin")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "Proxy map" in text and "skipping cookie file entry" in text
    assert REDACTED in text
    for secret in (COOKIE, PASSWORD, ENCODED):
        assert secret not in text
        assert secret not in " ".join(run["argv"])
    assert "--proxy" not in run["argv"] and "--cookies" in run["argv"]
    url = f"http://dj:{ENCODED}@proxy.invalid:3128"
    assert {run["env"][name] for name in ("http_proxy", "https_proxy", "all_proxy")} == {url}
    # What is left holds no cookie either.
    for path in workdir.rglob("*"):
        assert not path.is_file() or COOKIE.encode() not in path.read_bytes(), path


async def test_the_servers_own_proxy_is_not_passed_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("https_proxy", "http://proxy.invalid:9")
    workdir = tmp_path / "job"
    workdir.mkdir()
    source = make_youtube(tmp_path / "bin")
    await source.download(item("BTsingle001"), FakeJobContext(workdir=workdir))
    (run,) = runs(tmp_path / "bin")
    assert not [name for name in run["env"] if "proxy" in name.lower()]


# ---- the sidecar (CFG-8, CFG-11) -------------------------------------------------


@pytest.fixture
def sidecar() -> Iterator[Any]:
    """A stand-in sidecar: ``serve(body)`` starts it and gives its address."""
    servers: list[HTTPServer] = []

    def serve(body: bytes, status: int = 200) -> str:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(status if self.path == "/ping" else 404)
                self.send_header("Location", "http://elsewhere.invalid/ping")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return None

        server = HTTPServer(("127.0.0.1", 0), Handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}).start()
        return f"http://127.0.0.1:{server.server_port}"

    yield serve
    for server in servers:
        server.shutdown()
        server.server_close()


def ping(version: str) -> bytes:
    return json.dumps({"server_uptime": 1.5, "version": version}).encode()


@pytest.mark.parametrize(
    ("version", "status", "message"),
    [
        ("2.0.2", HealthStatus.OK, "It answers at"),
        ("2.1.0", HealthStatus.WARN, "is version 2.1.0, not the PO-token plugin's version 2.0.2"),
        ("2.0.1", HealthStatus.WARN, "is version 2.0.1, not"),
        ("1.9.0", HealthStatus.FAIL, "is version 1.9.0, which does not work with"),
        ("3.0.0", HealthStatus.FAIL, "is version 3.0.0, which does not work with"),
    ],
)
async def test_the_sidecars_version_is_compared_with_the_plugins(
    sidecar: Any, version: str, status: str, message: str
):
    async with httpx.AsyncClient() as http:
        found = await check_sidecar(http, sidecar(ping(version)) + "/", "2.0.2")
    assert (found.status, found.version) == (status, version)
    assert message in (found.message or "")
    assert (found.hint is None) == (status == HealthStatus.OK)


async def test_an_unavailable_sidecar_says_so_and_which_setting_to_change():
    """CFG-11: not a missing binary's message, nor something else's at the address."""
    async with httpx.AsyncClient() as http:
        found = await check_sidecar(http, "http://127.0.0.1:9", "2.0.2")
    assert (found.status, found.version) == (HealthStatus.WARN, None)
    assert "PO-token sidecar does not answer at http://127.0.0.1:9" in (found.message or "")
    assert "--profile youtube" in (found.hint or "")
    title = YouTubeConfig.model_fields["pot_base_url"].title
    assert title is not None and title in (found.hint or "")


@pytest.fixture
def in_the_app() -> Iterator[None]:
    """Boardtape runs as the Home Assistant app."""
    sidecar_module.configure(home_assistant=True)
    yield
    sidecar_module.configure(home_assistant=False)


@pytest.mark.usefixtures("in_the_app")
async def test_inside_home_assistant_the_hint_is_something_a_user_there_can_do(
    sidecar: Any, monkeypatch: pytest.MonkeyPatch
):
    """HA-2, #523: no Compose and no shell. The app's own sidecar is at the default address."""
    monkeypatch.setattr(sidecar_module, "DEFAULT_POT_BASE_URL", "http://127.0.0.1:9")
    async with httpx.AsyncClient() as http:
        own = await check_sidecar(http, "http://127.0.0.1:9/", "2.0.2")
        elsewhere = await check_sidecar(http, "http://127.0.0.1:19", "2.0.2")
        other = await check_sidecar(http, sidecar(b"<html>router</html>"), "2.0.2")
    assert own.status == elsewhere.status == HealthStatus.WARN
    assert own.hint == (
        "Restart the Boardtape app in Home Assistant. If the sidecar still does not answer, look "
        "at the app's Log tab."
    )
    title = YouTubeConfig.model_fields["pot_base_url"].title
    assert elsewhere.hint == other.hint
    assert (elsewhere.hint or "").startswith(f'Leave "{title}" empty')


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (b"<html>router</html>", 200),
        (b'{"uptime": 3}', 200),
        (b'{"version": "../../x"}', 200),
        (b'["2.0.2"]', 200),
        (ping("2.0.2"), 404),
        (ping("2.0.2"), 302),
        (ping("2.0.2") + b" " * 100_000, 200),
    ],
)
async def test_something_else_at_the_address_is_not_a_sidecar(
    sidecar: Any, body: bytes, status: int
):
    async with httpx.AsyncClient() as http:
        found = await check_sidecar(http, sidecar(body, status), "2.0.2")
    assert found.status == HealthStatus.FAIL and found.version is None
    assert "is not the PO-token sidecar" in (found.message or "")


# ---- versions --------------------------------------------------------------------


@pytest.fixture
def deno(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in Deno, alone on the server's PATH."""
    path = tmp_path / "deno-bin" / "deno"
    path.parent.mkdir()
    path.write_text('#!/bin/sh\necho "deno 2.9.8 (stable, release, synthetic)"\necho "v8 1.2"\n')
    path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{path.parent}:/usr/bin:/bin")
    return path


async def test_the_versions_and_why_this_yt_dlp(
    tmp_path: Path, deno: Path, monkeypatch: pytest.MonkeyPatch
):
    executable = make_stand_in(tmp_path / "bin")
    elsewhere = {c.id: c for c in await versions.check_versions(executable)}
    assert elsewhere["yt-dlp"].version == "2026.01.02"
    assert "first one on the server's PATH" in (elsewhere["yt-dlp"].message or "")
    assert elsewhere["deno"].version == "2.9.8"
    assert elsewhere["pot-plugin"].status == HealthStatus.WARN  # whose is not known
    assert runs(tmp_path / "bin") == []

    monkeypatch.setattr(versions, "with_server", lambda _path: True)
    ours = {c.id: c for c in await versions.check_versions(executable)}
    assert "installed with Boardtape" in (ours["yt-dlp"].message or "")
    assert ours["challenge-solver"].version == versions.package_version("yt-dlp-ejs")
    assert ours["pot-plugin"].version == versions.package_version("bgutil-ytdlp-pot-provider")
    assert versions.worst(list(ours.values())) == HealthStatus.OK


async def test_each_missing_part_has_a_message_of_its_own(monkeypatch: pytest.MonkeyPatch):
    """CFG-11: a missing binary, and not an unavailable sidecar."""
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setattr(versions, "package_version", lambda _package: None)
    found = await versions.check_versions(None)
    assert [c.status for c in found] == ["fail", "warn", "warn", "warn"]
    assert all(c.version is None and c.hint for c in found)
    messages = [c.message or "" for c in found]
    assert len(set(messages)) == 4
    assert "yt-dlp is not installed" in messages[0] and "Deno is not installed" in messages[1]


async def test_a_yt_dlp_that_does_not_run_fails(tmp_path: Path, deno: Path):
    broken = tmp_path / "yt-dlp"
    broken.write_text("#!/bin/sh\nexit 3\n")
    broken.chmod(0o755)
    found = (await versions.check_versions(broken))[0]
    assert found.status == HealthStatus.FAIL and "did not say its version" in (found.message or "")


async def test_the_health_check_sums_it_up(
    tmp_path: Path, deno: Path, sidecar: Any, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(versions, "with_server", lambda _path: True)
    plugin = versions.package_version("bgutil-ytdlp-pot-provider")
    assert plugin is not None
    major = int(plugin.split(".")[0])
    async with httpx.AsyncClient() as http:

        async def health(version: str | None) -> Any:
            address = "http://127.0.0.1:9" if version is None else sidecar(ping(version))
            source = YouTubeSource(
                YouTubeConfig(pot_base_url=address), FakePluginContext(http=http)
            )
            source.ytdlp = make_stand_in(tmp_path / "bin")
            return await source.health()

        ok = await health(plugin)
        assert ok.status == HealthStatus.OK and f"PO-token sidecar {plugin}" in (ok.message or "")
        assert (await health(f"{major}.99.0")).status == HealthStatus.WARN
        major_mismatch = await health(f"{major + 1}.0.0")
        assert major_mismatch.status == HealthStatus.FAIL and major_mismatch.hint
        assert "does not answer" in ((await health(None)).message or "")


# ---- the deployment's sidecar address (#202) -------------------------------------

USERNAME, ADMIN_PASSWORD = "synthetic-admin", "synthetic-password-0123"


@pytest.fixture
def signed_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """``start(**settings)``: a client of a fresh instance with those boot-time settings."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    clients: list[TestClient] = []

    async def administrator(url: str) -> None:
        engine = create_engine(url)
        async with engine.connect() as conn:
            await immediate(conn)
            async with AsyncSession(bind=conn) as db:
                await create_administrator(db, USERNAME, ADMIN_PASSWORD)
                await db.commit()
            await conn.commit()
        await engine.dispose()

    def start(**settings: Any) -> TestClient:
        data = tmp_path / f"data-{len(clients)}"
        data.mkdir()
        url = f"sqlite+aiosqlite:///{data / 'boardtape.db'}"
        boot = Settings(data_dir=data, database=DatabaseSettings(url=url), **settings)
        migrate.upgrade("head", boot)
        asyncio.run(administrator(url))
        client = TestClient(create_app(boot), base_url="http://localhost")
        client.__enter__()
        clients.append(client)
        body = {"username": USERNAME, "password": ADMIN_PASSWORD}
        assert client.post("/api/v1/auth/sign-in", json=body).status_code == 204
        return client

    yield start
    for client in clients:
        client.__exit__(None, None, None)


INSTANCES = "/api/v1/plugins/instances"


def youtube_schema(client: TestClient) -> dict[str, Any]:
    answer = client.get("/api/v1/plugins")
    assert answer.status_code == 200, answer.text
    plugins = answer.json()["items"]
    (found,) = [p for p in plugins if p["kind"] == "source" and p["id"] == "youtube"]
    return found["config_schema"]["properties"]


def sidecar_of(client: TestClient, instance_id: int) -> dict[str, Any]:
    answer = client.get(f"{INSTANCES}/{instance_id}/downloader")
    assert answer.status_code == 200, answer.text
    items = {c["id"]: c for c in answer.json()["items"]}
    assert list(items) == ["yt-dlp", "deno", "challenge-solver", "pot-plugin", "pot-sidecar"]
    return items["pot-sidecar"]


def test_the_default_instance_reaches_the_deployments_sidecar(
    signed_in: Any, sidecar: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """As in Compose: one variable set, and no operator step."""
    version = versions.package_version("bgutil-ytdlp-pot-provider")
    address = sidecar(ping(str(version)))
    monkeypatch.setenv("BOARDTAPE__YOUTUBE__POT_BASE_URL", address)
    c = signed_in()
    (default,) = c.get(INSTANCES, params={"kind": "source"}).json()["items"]
    assert default["config"] == {}, "the address is the deployment's, not the instance's"
    found = sidecar_of(c, default["id"])
    assert (found["status"], found["version"]) == ("ok", version)
    assert youtube_schema(c)["pot_base_url"]["default"] == address

    # The instance's own setting wins, and clearing it goes back.
    own = {"config": {"pot_base_url": "http://127.0.0.1:9"}}
    assert c.patch(f"{INSTANCES}/{default['id']}", json=own).status_code == 200
    assert "http://127.0.0.1:9" in sidecar_of(c, default["id"])["message"]
    assert c.patch(f"{INSTANCES}/{default['id']}", json={"config": {}}).status_code == 200
    assert sidecar_of(c, default["id"])["status"] == "ok"


def test_a_native_install_expects_the_sidecar_on_this_machine(signed_in: Any):
    c = signed_in()
    assert youtube_schema(c)["pot_base_url"]["default"] == "http://127.0.0.1:4416"
    shown = {s["name"]: s for s in c.get("/api/v1/settings").json()["items"]}
    assert shown["youtube.pot_base_url"]["value"] == "http://127.0.0.1:4416"


def test_inside_home_assistant_the_address_is_left_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """HA-2, #523: the setting's text names no Compose stack there, and does elsewhere."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    url = f"sqlite+aiosqlite:///{tmp_path / 'boardtape.db'}"
    boot = Settings(
        data_dir=tmp_path,
        database=DatabaseSettings(url=url),
        home_assistant=HomeAssistantSettings(enabled=True),
    )
    migrate.upgrade("head", boot)
    supervisor = TestClient(
        create_app(boot),
        base_url="http://homeassistant.local:8123",
        client=(SUPERVISOR_ADDRESS, 50000),
        headers={
            "X-Ingress-Path": "/api/hassio_ingress/Synthetic_Token-0123456789",
            "X-Forwarded-Prefix": "/api/hassio_ingress/Synthetic_Token-0123456789",
            "X-Remote-User-Id": "0123456789abcdef0123456789abcdef",
            "X-Remote-User-Name": "synthetic-admin",
            "X-Remote-User-Display-Name": "Synthetic Admin",
            "X-Remote-User-Groups": "system-admin",
        },
    )
    with supervisor as c:
        inside = youtube_schema(c)["pot_base_url"]
    assert inside["description"] == (
        "The PO-token sidecar's URL. Leave it empty: the Boardtape app runs a sidecar of its own."
    )
    assert inside["default"] == "http://127.0.0.1:4416"
    # The server that ran there has stopped: the texts are the other installs' again.
    outside = YouTubeConfig.model_json_schema()["properties"]["pot_base_url"]
    assert outside["description"].endswith("In the Compose stack: http://pot:4416.")


def test_compose_gives_the_sidecars_address():
    compose = (ROOT / "deploy/compose/compose.yaml").read_text(encoding="utf-8")
    assert re.search(r"^ +BOARDTAPE__YOUTUBE__POT_BASE_URL: http://pot:4416$", compose, re.M)
    assert YouTubeSettings(pot_base_url="http://pot:4416").pot_base_url == "http://pot:4416"


@pytest.mark.parametrize("value", ["pot:4416", "http://pot:4416/?x=1", "http://a:b@pot:4416"])
def test_a_wrong_address_stops_the_server_from_starting(value: str):
    with pytest.raises(ValidationError, match="pot_base_url"):
        YouTubeSettings(pot_base_url=value)


# ---- through the API (CFG-9, SEC-7) ----------------------------------------------


def test_the_server_enforces_the_notice_on_every_way_of_saving(signed_in: Any):
    c = signed_in()
    (default,) = c.get(INSTANCES, params={"kind": "source"}).json()["items"]
    url = f"{INSTANCES}/{default['id']}"
    secrets = {"secrets": {"cookies": COOKIES}}
    new = {"kind": "source", "plugin": "youtube", "name": "Synthetic second", **secrets}

    def refused(answer: httpx.Response) -> None:
        assert answer.status_code == 422, answer.text
        (field,) = answer.json()["fields"]
        assert field["field"] == "secrets.cookies" and "accept the notice" in field["message"]
        assert COOKIE not in answer.text

    refused(c.patch(url, json=secrets))
    refused(c.post(INSTANCES, json=new))
    refused(c.patch(url, json={**secrets, "config": {"cookies_notice_acknowledged": False}}))
    acknowledged = {"config": {"cookies_notice_acknowledged": True}}
    saved = c.patch(url, json={**secrets, **acknowledged})
    assert saved.status_code == 200 and saved.json()["state"] == "ready"
    assert {s["name"]: s["is_set"] for s in saved.json()["secrets"]}["cookies"] is True
    assert COOKIE not in saved.text
    refused(c.patch(url, json={"config": {}}))  # taken back while cookies are kept
    cleared = c.patch(url, json={"config": {}, "secrets": {"cookies": None}})
    assert cleared.status_code == 200


def test_only_a_youtube_source_has_a_downloader(signed_in: Any, tmp_path: Path):
    c = signed_in()
    root = tmp_path / "library"
    root.mkdir()
    config = {"root": str(root)}
    body = {"kind": "storage", "plugin": "local", "name": "Synthetic", "config": config}
    created = c.post(INSTANCES, json=body)
    assert created.status_code == 201, created.text
    answer = c.get(f"{INSTANCES}/{created.json()['id']}/downloader")
    assert answer.status_code == 409
    assert answer.json()["code"] == "plugin_instance.no_downloader"
    assert c.get(f"{INSTANCES}/9999/downloader").status_code == 404


# ---- a saved cookie that cannot be read (SRC-3) ----------------------------------


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'boardtape.db'}")
    await migrate.upgrade_async(engine)
    yield engine
    await engine.dispose()


@pytest.mark.parametrize("readable", [True, False])
async def test_a_job_with_unreadable_cookies_fails_and_never_runs_without_them(
    engine: AsyncEngine, tmp_path: Path, readable: bool, monkeypatch: pytest.MonkeyPatch
):
    bin_dir = tmp_path / "bin"
    executable = make_stand_in(bin_dir)
    monkeypatch.setattr("boardtape.builtin.source_youtube.find_ytdlp", lambda: executable)
    monkeypatch.setattr(YouTubeSource, "rate_limit", FAST)
    plugins = [*PLUGINS, LoadedPlugin("boardtape.sources", "youtube", YouTubeSource, None)]
    async with httpx.AsyncClient() as http:
        instances = PluginInstances(plugins, SecretsKey.generate(), http)
        world = await make_world(engine, instances, tmp_path / "library", tmp_path / "work")
        async with AsyncSession(engine, expire_on_commit=False) as db:
            source = PluginInstance(
                kind=PluginKind.SOURCE,
                plugin="youtube",
                name="Synthetic YouTube",
                config={"cookies_notice_acknowledged": True},
            )
            db.add(source)
            await db.flush()
            await set_secret(db, instances.key, source.id, "cookies", COOKIES)
            await db.commit()
            if not readable:  # as when a database is restored without its secrets key
                instances.key = SecretsKey.generate()
                with pytest.raises(InstanceUnavailable, match="cookies"):
                    await instances.get(db, source)
        ref = SourceRef(
            source="youtube",
            kind=SourceKind.ITEM,
            id="BTsingle001",
            url="https://www.youtube.com/watch?v=BTsingle001",
        )
        await world.pipeline.add_item(
            library_id=world.library_id, source_instance_id=source.id, ref=ref
        )
        worker = make_worker(world)
        await worker.start()
        try:
            if readable:
                await until(lambda: bool(runs(bin_dir)))
            else:
                (job,) = await wait_for_job(engine, INGEST, JobStatus.FAILED, within=20)
                error = json.dumps(job.error)
                assert "cookies" in error and "cannot be read" in error
                assert COOKIE not in error
        finally:
            await worker.stop(dt.timedelta(seconds=2))
        await instances.aclose()
    assert all("--cookies" in run["argv"] for run in runs(bin_dir))
    assert bool(runs(bin_dir)) == readable
