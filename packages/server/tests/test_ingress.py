# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Serving inside Home Assistant (ADR-0023 decisions 1 to 8 and 10 to 12, ADR-0029).

App mode, which requests are Ingress requests, the headers removed from every
other, the path prefix, the UI's URLs, and the framing rule. The token, the user
id and every name below are synthetic.
"""

import logging
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from at_head import at_head
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.types import Message, Scope
from typer.testing import CliRunner

from boardtape import cli
from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.ingress import SUPERVISOR_ADDRESS, is_stripped
from boardtape.api.security import with_frame_ancestors
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings

TOKEN = "Synthetic_Token-0123456789"
PREFIX = f"/api/hassio_ingress/{TOKEN}"
USER_ID = "0123456789abcdef0123456789abcdef"

#: What the Supervisor sends with every Ingress request (the spike's list), as
#: Home Assistant 2026.12 to 2027.11 do: both prefix headers, with one value.
INGRESS_HEADERS = {
    "X-Ingress-Path": PREFIX,
    "X-Remote-User-Id": USER_ID,
    "X-Remote-User-Name": "synthetic-admin",
    "X-Remote-User-Display-Name": "Synthetic Admin",
    "X-Remote-User-Groups": "system-admin",
    "X-Hass-Source": "core.ingress",
    "X-Forwarded-Prefix": PREFIX,
}
#: The headers only an Ingress request may carry; removed from every other.
HA_HEADERS = {name.lower() for name in INGRESS_HEADERS}

#: A build as Vite writes it with ``base: './'``: relative references only.
BUILT_INDEX = """<!-- SPDX-FileCopyrightText: 2026 The Boardtape contributors -->
<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <link rel="icon" type="image/svg+xml" href="./favicon.svg" />
    <title>spa</title>
    <script src="./cut-opener.js"></script>
    <script type="module" crossorigin src="./assets/app-1a2b3c.js"></script>
    <link rel="stylesheet" crossorigin href="./assets/app-4d5e6f.css">
  </head>
  <body><div id="root"></div></body>
</html>
"""


def make_settings(tmp_path: Path, enabled: bool, **kw) -> Settings:
    db = tmp_path / "data" / "boardtape.db"
    settings = Settings(
        data_dir=tmp_path / "data",
        database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}"),
        home_assistant=HomeAssistantSettings(enabled=enabled),
        **kw,
    )
    at_head(settings)
    return settings


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(BUILT_INDEX)
    (dist / "assets" / "app-1a2b3c.js").write_text("console.log(1)")
    (dist / "assets" / "app-4d5e6f.css").write_text("body{}")
    (dist / "favicon.svg").write_text("<svg/>")
    (dist / "cut-opener.js").write_text("window.opener = null;")
    return dist


@pytest.fixture(autouse=True)
def no_bundled_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")


def add_test_routes(app: FastAPI) -> FastAPI:
    @app.get("/api/v1/test-echo")
    async def echo(request: Request) -> dict:
        return {
            "headers": [name for name, _ in request.headers.items()],
            "root_path": request.scope.get("root_path", ""),
            "url": str(request.url),
        }

    @app.get("/api/v1/test-boom")
    async def boom() -> None:
        raise RuntimeError("synthetic failure")

    return app


def client(app: FastAPI, peer: str = SUPERVISOR_ADDRESS) -> TestClient:
    return TestClient(
        app, base_url="http://localhost", client=(peer, 50000), raise_server_exceptions=False
    )


def app_for(tmp_path: Path, enabled: bool = True, dist: Path | None = None, **kw) -> FastAPI:
    web = {"web": {"dist": dist}} if dist else {}
    return add_test_routes(create_app(make_settings(tmp_path, enabled, **web, **kw)))


def csp(response) -> dict[str, str]:
    policy = response.headers["content-security-policy"]
    return dict(part.strip().split(" ", 1) for part in policy.split(";"))


def assert_standalone_framing(r) -> None:
    assert csp(r)["frame-ancestors"] == "'none'", r.url
    assert r.headers["x-frame-options"] == "DENY", r.url


def assert_ingress_framing(r) -> None:
    assert csp(r)["frame-ancestors"] == "'self'", r.url
    assert r.headers["x-frame-options"] == "SAMEORIGIN", r.url


#: Attributes that hold a URL in the pages Boardtape serves.
URL_ATTRIBUTE = re.compile(
    r"""\s(?:src|href|action|data-openapi-url)=["']([^"']*)["']""", re.IGNORECASE
)
#: The only other origin a served page may name: the opt-in API docs' pinned CDN.
EXTERNAL_ALLOWED = ("https://cdn.jsdelivr.net/",)


def urls_in(html: str) -> list[str]:
    return URL_ATTRIBUTE.findall(html)


def assert_under_prefix(urls: list[str], prefix: str) -> None:
    """Every URL is the prefix plus a path: none root-absolute, relative or another host's."""
    assert urls
    for url in urls:
        if url.startswith(EXTERNAL_ALLOWED):
            continue
        assert not urlsplit(url).scheme and not url.startswith("//"), url
        assert url.startswith(f"{prefix}/"), f"{url!r} is not under {prefix or 'the root'}"


# ---- App mode and its settings ---------------------------------------------------


def test_app_mode_is_off_by_default():
    assert Settings().home_assistant.enabled is False


def test_app_mode_from_the_environment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE__HOME_ASSISTANT__ENABLED", "true")
    assert Settings().home_assistant.enabled is True


def test_app_mode_refuses_forwarded_allow_ips(tmp_path: Path):
    with pytest.raises(ValidationError, match="forwarded_allow_ips must be unset"):
        make_settings(tmp_path, True, server={"forwarded_allow_ips": "127.0.0.1"})
    # Standalone, the proxy setting is fine.
    assert make_settings(tmp_path, False, server={"forwarded_allow_ips": "127.0.0.1"})


def test_serve_refuses_forwarded_allow_ips_in_app_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    started: list[dict] = []
    monkeypatch.setattr(cli, "run_server", lambda app, options: started.append(options))
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BOARDTAPE__HOME_ASSISTANT__ENABLED", "true")
    monkeypatch.setenv("BOARDTAPE__SERVER__FORWARDED_ALLOW_IPS", "*")
    result = CliRunner().invoke(cli.app, ["serve"])
    assert result.exit_code == 1, result.output
    assert result.output.startswith("error: invalid configuration: ")
    assert "forwarded_allow_ips" in result.output
    assert started == []


# ---- Which requests are Ingress requests ------------------------------------------


def test_an_ingress_request_keeps_its_headers_and_gets_the_prefix(tmp_path: Path):
    with client(app_for(tmp_path)) as c:
        r = c.get("/api/v1/test-echo", headers=INGRESS_HEADERS)
    body = r.json()
    assert set(body["headers"]) >= HA_HEADERS
    assert body["root_path"] == PREFIX
    assert body["url"] == f"http://localhost{PREFIX}/api/v1/test-echo"
    assert_ingress_framing(r)


def test_x_forwarded_prefix_alone_is_an_ingress_request(tmp_path: Path):
    """As Home Assistant 2027.12 sends it, with no ``X-Ingress-Path`` (ADR-0029)."""
    headers = {k: v for k, v in INGRESS_HEADERS.items() if k != "X-Ingress-Path"}
    with client(app_for(tmp_path)) as c:
        r = c.get("/api/v1/test-echo", headers=headers)
    body = r.json()
    assert "x-forwarded-prefix" in body["headers"]
    assert body["root_path"] == PREFIX
    assert body["url"] == f"http://localhost{PREFIX}/api/v1/test-echo"
    assert_ingress_framing(r)


def test_the_prefix_is_read_once_not_from_both_headers(tmp_path: Path):
    """Both headers carry the prefix; it is applied once, never twice."""
    with client(app_for(tmp_path)) as c:
        r = c.get("/api/v1/test-echo", headers=INGRESS_HEADERS)
    assert r.json()["root_path"] == PREFIX
    assert PREFIX + PREFIX not in r.json()["url"]


def forged(**changes: str | None) -> dict[str, str]:
    headers = dict(INGRESS_HEADERS)
    for name, value in changes.items():
        name = name.replace("_", "-")
        if value is None:
            headers.pop(name)
        else:
            headers[name] = value
    return headers


def prefixed(value: str) -> dict[str, str]:
    """The Ingress headers with both prefix headers set to ``value``."""
    return forged(**{"X-Forwarded-Prefix": value, "X-Ingress-Path": value})


OTHER_PREFIX = "/api/hassio_ingress/Other_Token-0123456789"

FORGED_HEADERS = {
    "no prefix at all": forged(**{"X-Forwarded-Prefix": None, "X-Ingress-Path": None}),
    # As Home Assistant before 2026.12 sends it, which the app does not run on.
    "x-ingress-path alone": forged(**{"X-Forwarded-Prefix": None}),
    "two different prefixes": forged(**{"X-Ingress-Path": OTHER_PREFIX}),
    "two different prefixes, the other way": forged(**{"X-Forwarded-Prefix": OTHER_PREFIX}),
    "prefixes differing in case": forged(**{"X-Ingress-Path": PREFIX.upper()}),
    "an empty x-ingress-path": forged(**{"X-Ingress-Path": ""}),
    "no user id": forged(**{"X-Remote-User-Id": None}),
    "path outside ingress": prefixed("/api/hassio/x"),
    "path with no token": prefixed("/api/hassio_ingress/"),
    "path with a trailing slash": prefixed(f"{PREFIX}/"),
    "path with two segments": prefixed(f"{PREFIX}/more"),
    "path with a dot segment": prefixed("/api/hassio_ingress/.."),
    "path with an encoded slash": prefixed("/api/hassio_ingress/a%2Fb"),
    "path with a quote": prefixed('/api/hassio_ingress/a"b'),
    "token too long": prefixed("/api/hassio_ingress/" + "a" * 129),
    "relative path": prefixed("api/hassio_ingress/x"),
    "malformed x-forwarded-prefix alone": forged(
        **{"X-Forwarded-Prefix": f"{PREFIX}/", "X-Ingress-Path": None}
    ),
    "user id in uppercase": forged(**{"X-Remote-User-Id": USER_ID.upper()}),
    "user id too short": forged(**{"X-Remote-User-Id": USER_ID[:-1]}),
    "user id too long": forged(**{"X-Remote-User-Id": USER_ID + "0"}),
    "user id not hex": forged(**{"X-Remote-User-Id": "g" * 32}),
}


def assert_standalone(r) -> None:
    body = r.json()
    assert not HA_HEADERS & set(body["headers"]), body["headers"]
    assert not any(name.startswith("x-remote-user-") for name in body["headers"])
    assert body["root_path"] == ""
    assert body["url"] == "http://localhost/api/v1/test-echo"
    assert_standalone_framing(r)


@pytest.mark.parametrize("case", FORGED_HEADERS)
def test_malformed_ingress_headers_get_the_standalone_treatment(tmp_path: Path, case: str):
    with client(app_for(tmp_path)) as c:
        assert_standalone(c.get("/api/v1/test-echo", headers=FORGED_HEADERS[case]))


@pytest.mark.parametrize("header", ["X-Forwarded-Prefix", "X-Ingress-Path", "X-Remote-User-Id"])
def test_a_repeated_ingress_header_gets_the_standalone_treatment(tmp_path: Path, header: str):
    headers = [*INGRESS_HEADERS.items(), (header, INGRESS_HEADERS[header])]
    with client(app_for(tmp_path)) as c:
        assert_standalone(c.get("/api/v1/test-echo", headers=headers))


@pytest.mark.parametrize(
    "peer", ["172.30.32.1", "172.30.32.20", "172.30.33.2", "127.0.0.1", "::1", "testclient"]
)
def test_valid_headers_from_any_other_peer_get_the_standalone_treatment(
    tmp_path: Path, peer: str, caplog: pytest.LogCaptureFixture
):
    with (
        caplog.at_level(logging.WARNING, logger="boardtape.api.ingress"),
        client(app_for(tmp_path), peer=peer) as c,
    ):
        assert_standalone(c.get("/api/v1/test-echo", headers=INGRESS_HEADERS))
    assert any("did not come through Ingress" in r.getMessage() for r in caplog.records)
    assert all(
        USER_ID not in r.getMessage() and TOKEN not in r.getMessage() for r in caplog.records
    )


def test_standalone_never_honours_ingress_headers(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    """App mode off: even the Supervisor's address with valid headers is standalone."""
    app = app_for(tmp_path, enabled=False)  # migrated, so the scheduler's first tick logs nothing
    with (
        caplog.at_level(logging.WARNING, logger="boardtape.api.ingress"),
        client(app) as c,
    ):
        assert_standalone(c.get("/api/v1/test-echo", headers=INGRESS_HEADERS))
    assert not caplog.records  # nothing to warn about outside Home Assistant


def test_other_remote_user_headers_are_removed_too(tmp_path: Path):
    headers = {"X-Remote-User-Role": "admin", "x-remote-user-": "x", "X-Other": "kept"}
    with client(app_for(tmp_path), peer="192.0.2.10") as c:
        names = c.get("/api/v1/test-echo", headers=headers).json()["headers"]
    assert "x-other" in names
    assert not [name for name in names if name.startswith("x-remote-user")]


@pytest.mark.parametrize(
    "name",
    [
        b"x-ingress-path",
        b"x-forwarded-prefix",
        b"x-hass-source",
        b"x-remote-user-id",
        b"x-remote-user-anything",
    ],
)
def test_stripped_header_names(name: bytes):
    assert is_stripped(name)
    assert not is_stripped(b"x-remote-users") and not is_stripped(b"x-forwarded-for")


# ---- Framing and the other response headers ---------------------------------------

ROUTES = ["/", "/ingest", "/api/v1/system/health", "/api/v1/nope", "/api/v1/test-boom"]
SPA_ROUTES = [*ROUTES, "/assets/app-1a2b3c.js", "/favicon.svg", "/cut-opener.js", "/api/docs"]


@pytest.mark.parametrize("built", [False, True], ids=["placeholder", "spa"])
def test_only_ingress_responses_may_be_framed(tmp_path: Path, dist: Path, built: bool):
    app = app_for(tmp_path, dist=dist if built else None, server={"api_docs": True})
    routes = SPA_ROUTES if built else [*ROUTES, "/api/docs"]
    with client(app) as c:
        for path in routes:
            inside = c.get(path, headers=INGRESS_HEADERS)
            assert inside.status_code in (200, 404, 500), path
            assert_ingress_framing(inside)
            for headers in (forged(**{"X-Remote-User-Id": None}), {}):
                assert_standalone_framing(c.get(path, headers=headers))
    with client(app, peer="192.0.2.10") as c:
        for path in routes:
            assert_standalone_framing(c.get(path, headers=INGRESS_HEADERS))


@pytest.mark.parametrize("built", [False, True], ids=["placeholder", "spa"])
def test_a_standalone_install_refuses_framing_everywhere(tmp_path: Path, dist: Path, built: bool):
    app = app_for(tmp_path, enabled=False, dist=dist if built else None, server={"api_docs": True})
    with client(app) as c:
        for path in SPA_ROUTES if built else [*ROUTES, "/api/docs"]:
            for headers in (INGRESS_HEADERS, {}):
                r = c.get(path, headers=headers)
                assert_standalone_framing(r)
                assert "'self'" not in csp(r)["frame-ancestors"]


def test_csp_differs_only_in_frame_ancestors(tmp_path: Path, dist: Path):
    """Decision 11: every other directive is the same inside Home Assistant and out."""
    app = app_for(tmp_path, dist=dist, server={"api_docs": True})
    with client(app) as c:
        for path in SPA_ROUTES:
            inside = csp(c.get(path, headers=INGRESS_HEADERS))
            outside = csp(c.get(path))
            assert inside.pop("frame-ancestors") == "'self'"
            assert outside.pop("frame-ancestors") == "'none'"
            assert inside == outside, path
            if path != "/api/docs":  # the docs page's own relaxation, as before
                assert inside["default-src"] == "'self'" and inside["base-uri"] == "'none'"
                assert inside["object-src"] == "'none'" and inside["form-action"] == "'self'"
                assert "unsafe-inline" not in str(inside) and "unsafe-eval" not in str(inside)


def test_the_other_security_headers_are_sent_inside_home_assistant(tmp_path: Path, dist: Path):
    """Decision 12: COOP, nosniff and Referrer-Policy as on every response."""
    with client(app_for(tmp_path, dist=dist)) as c:
        for path in SPA_ROUTES[:-1]:
            r = c.get(path, headers=INGRESS_HEADERS)
            assert r.headers["cross-origin-opener-policy"] == "same-origin"
            assert r.headers["x-content-type-options"] == "nosniff"
            assert r.headers["referrer-policy"] == "no-referrer"


def test_no_cookie_is_set_on_an_ingress_response(tmp_path: Path, dist: Path):
    with client(app_for(tmp_path, dist=dist)) as c:
        for path in SPA_ROUTES[:-1]:
            assert "set-cookie" not in c.get(path, headers=INGRESS_HEADERS).headers


def test_with_frame_ancestors_replaces_only_that_directive():
    policy = "default-src 'self'; frame-ancestors 'none'; style-src 'sha256-x'"
    assert with_frame_ancestors(policy, "'self'") == (
        "default-src 'self'; style-src 'sha256-x'; frame-ancestors 'self'"
    )
    assert with_frame_ancestors("default-src 'self'", "'none'") == (
        "default-src 'self'; frame-ancestors 'none'"
    )
    doubled = "frame-ancestors *; FRAME-ANCESTORS https://a.example; img-src 'self'"
    assert with_frame_ancestors(doubled, "'none'") == "img-src 'self'; frame-ancestors 'none'"


# ---- The path prefix ---------------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/ingest", "/archive/123", "/index.html"])
def test_index_is_served_under_the_prefix(tmp_path: Path, dist: Path, path: str):
    with client(app_for(tmp_path, dist=dist)) as c:
        r = c.get(path, headers=INGRESS_HEADERS)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    assert f'<meta name="boardtape-prefix" content="{PREFIX}">' in r.text
    assert_under_prefix(urls_in(r.text), PREFIX)
    assert f'<script src="{PREFIX}/cut-opener.js"></script>' in r.text


@pytest.mark.parametrize("path", ["/", "/ingest", "/archive/123", "/index.html"])
def test_index_is_served_at_the_root(tmp_path: Path, dist: Path, path: str):
    """A reload of a deep link still finds the files: /assets, not ./assets."""
    with client(app_for(tmp_path, enabled=False, dist=dist)) as c:
        r = c.get(path, headers=INGRESS_HEADERS)
    assert '<meta name="boardtape-prefix" content="">' in r.text
    assert_under_prefix(urls_in(r.text), "")
    assert '<script src="/cut-opener.js"></script>' in r.text
    assert PREFIX not in r.text


def test_the_prefix_is_html_escaped():
    html = ui.prefixed_index('<head><link href="./x.css"></head>', '/a"<b>')
    assert 'href="/a&quot;&lt;b&gt;/x.css"' in html
    assert 'content="/a&quot;&lt;b&gt;"' in html
    assert "<b>" not in html


def test_only_the_builds_own_references_are_rewritten():
    html = ui.prefixed_index(
        '<head><a href="https://example.invalid/">x</a><img src="data:,"><p>./assets/</p></head>',
        PREFIX,
    )
    assert 'href="https://example.invalid/"' in html and 'src="data:,"' in html
    assert "<p>./assets/</p>" in html


def test_index_revalidation_follows_the_prefix(tmp_path: Path, dist: Path):
    with client(app_for(tmp_path, dist=dist)) as c:
        inside = c.get("/", headers=INGRESS_HEADERS)
        again = c.get("/", headers={**INGRESS_HEADERS, "if-none-match": inside.headers["etag"]})
        assert again.status_code == 304
        assert again.headers["cache-control"] == "no-cache"
        # The same ETag is not the root's page: that one is served afresh.
        outside = c.get("/", headers={"if-none-match": inside.headers["etag"]})
        assert outside.status_code == 200 and PREFIX not in outside.text


def test_index_is_reread_after_an_upgrade(tmp_path: Path, dist: Path):
    with client(app_for(tmp_path, dist=dist)) as c:
        assert "app-1a2b3c.js" in c.get("/").text
        (dist / "index.html").write_text(BUILT_INDEX.replace("app-1a2b3c", "app-new0000"))
        assert "app-new0000.js" in c.get("/").text


def test_files_are_served_below_the_prefix(tmp_path: Path, dist: Path):
    """The Supervisor strips the prefix: routes match from the app's root (decision 6)."""
    with client(app_for(tmp_path, dist=dist)) as c:
        index = c.get("/", headers=INGRESS_HEADERS).text
        for url in urls_in(index):
            r = c.get(url.removeprefix(PREFIX), headers=INGRESS_HEADERS)
            assert r.status_code == 200, url
        assert c.get("/api/v1/system/health", headers=INGRESS_HEADERS).json()["status"] == "ok"
        assert c.get("/assets/missing.js", headers=INGRESS_HEADERS).status_code == 404
        assert c.get("/api/v1/nope", headers=INGRESS_HEADERS).json()["code"] == "http.not_found"


@pytest.mark.parametrize("enabled", [True, False])
def test_the_placeholder_links_under_the_prefix(tmp_path: Path, enabled: bool):
    prefix = PREFIX if enabled else ""
    with client(app_for(tmp_path, enabled=enabled)) as c:
        for path in ("/", "/ingest"):
            r = c.get(path, headers=INGRESS_HEADERS)
            assert r.status_code == 200
            assert f'href="{prefix}/api/v1/system/health"' in r.text
            assert_under_prefix(urls_in(r.text), prefix)


@pytest.mark.parametrize("enabled", [True, False])
def test_redirects_stay_under_the_prefix(tmp_path: Path, enabled: bool):
    prefix = PREFIX if enabled else ""
    with client(app_for(tmp_path, enabled=enabled)) as c:
        r = c.get("/api/v1/system/health/", headers=INGRESS_HEADERS, follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == f"{prefix}/api/v1/system/health"


@pytest.mark.parametrize("enabled", [True, False])
def test_the_api_docs_follow_the_prefix(tmp_path: Path, dist: Path, enabled: bool):
    prefix = PREFIX if enabled else ""
    app = app_for(tmp_path, enabled=enabled, dist=dist, server={"api_docs": True})
    with client(app) as c:
        r = c.get("/api/docs", headers=INGRESS_HEADERS)
        assert f'data-openapi-url="{prefix}/api/v1/openapi.json"' in r.text
        assert_under_prefix(urls_in(r.text), prefix)


def test_the_openapi_servers_follow_the_prefix_without_mixing(tmp_path: Path):
    with client(app_for(tmp_path)) as c:
        inside = c.get("/api/v1/openapi.json", headers=INGRESS_HEADERS).json()
        outside = c.get("/api/v1/openapi.json").json()
        other = c.get(
            "/api/v1/openapi.json",
            headers=prefixed("/api/hassio_ingress/other"),
        ).json()
        again = c.get("/api/v1/openapi.json").json()
    assert inside["servers"] == [{"url": PREFIX}]
    assert other["servers"] == [{"url": "/api/hassio_ingress/other"}]
    assert "servers" not in outside and "servers" not in again
    assert "/api/v1/system/health" in inside["paths"]


# ---- The real build ------------------------------------------------------------------

WEB_DIST = Path(__file__).resolve().parents[3] / "web" / "dist"


@pytest.fixture
def built_ui() -> Path:
    """``web/dist``, as test_api.py's require_built_ui() finds it: CI fails without it."""
    if not (WEB_DIST / "index.html").is_file():
        if os.environ.get("BOARDTAPE_REQUIRE_WEB_DIST") == "1":
            pytest.fail("web/dist is not built but BOARDTAPE_REQUIRE_WEB_DIST=1")
        pytest.skip("web/dist not built")
    return WEB_DIST


def test_built_ui_uses_relative_urls_only(built_ui: Path):
    html = (built_ui / "index.html").read_text(encoding="utf-8")
    urls = urls_in(html)
    assert urls and all(url.startswith("./") for url in urls), urls
    assert "./cut-opener.js" in urls


@pytest.mark.parametrize("enabled", [True, False], ids=["under a prefix", "at the root"])
def test_built_ui_is_served_under_the_prefix_and_at_the_root(
    tmp_path: Path, built_ui: Path, enabled: bool
):
    prefix = PREFIX if enabled else ""
    with client(app_for(tmp_path, enabled=enabled, dist=built_ui)) as c:
        for path in ("/", "/ingest", "/archive/123"):
            r = c.get(path, headers=INGRESS_HEADERS)
            assert r.status_code == 200
            urls = urls_in(r.text)
            assert_under_prefix(urls, prefix)
            assert f'<meta name="boardtape-prefix" content="{prefix}">' in r.text
            # The first script still cuts the opener, before the bundle (ADR-0004).
            # Case-insensitive, so a <SCRIPT> tag can't slip in ahead of it unseen.
            scripts = re.findall(r"<script\b[^>]*>", r.text, re.IGNORECASE)
            assert scripts[0] == f'<script src="{prefix}/cut-opener.js">'
        for url in urls:
            assert c.get(url.removeprefix(prefix), headers=INGRESS_HEADERS).status_code == 200
        assert c.get("/api/v1/system/health", headers=INGRESS_HEADERS).status_code == 200


async def test_head_on_the_index_sends_its_headers_only(tmp_path: Path, dist: Path):
    app = app_for(tmp_path, dist=dist)
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "HEAD",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"localhost")],
        "client": ("192.0.2.10", 50000),
        "server": ("localhost", 80),
    }
    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    length = dict(start["headers"])[b"content-length"]
    assert start["status"] == 200 and int(length) > 0
    assert b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body") == b""
