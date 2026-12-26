# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The request guards in front of every route: Host, cross-site writes, body size,
HEAD, and the JSON error bodies they (and the 500 handler) answer with
(``test_api_errors.py`` covers the body itself).

There are no write routes yet, so the tests add throwaway ones.
"""

import json
import logging
import os
from pathlib import Path

import pytest
from at_head import at_head
from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient
from pydantic import BaseModel
from pydantic_settings import SettingsError
from starlette.responses import JSONResponse, Response
from starlette.websockets import WebSocketDisconnect

from boardtape.api import guards, ui
from boardtape.api.app import MAX_BODY_BYTES, create_app
from boardtape.api.errors import (
    CrossSiteRefused,
    ErrorResponse,
    HostNotAllowed,
    InternalError,
    RequestTooLarge,
    UnsupportedContentType,
)
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings

SECURITY = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}
UI_ORIGIN = "https://ui.example.invalid"
WRITES = ["POST", "PUT", "PATCH", "DELETE"]


def make_settings(tmp_path: Path, **kw) -> Settings:
    db = tmp_path / "data" / "boardtape.db"
    settings = Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}"), **kw
    )
    at_head(settings)
    return settings


@pytest.fixture(autouse=True)
def no_bundled_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")


class Item(BaseModel):
    name: str


def add_test_routes(app: FastAPI) -> FastAPI:
    @app.api_route("/api/v1/test-echo", methods=WRITES, include_in_schema=False)
    async def echo(item: Item) -> Item:
        return item

    @app.post("/api/v1/test-size", include_in_schema=False)
    async def size(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    @app.get("/api/v1/test-boom", include_in_schema=False)
    async def boom() -> None:
        raise RuntimeError("internal detail /secret/path")

    @app.get("/api/v1/test-head", include_in_schema=False)
    async def head_get() -> Response:
        return Response("from get", headers={"x-from": "get"})

    @app.head("/api/v1/test-head", include_in_schema=False)
    async def head_own() -> Response:
        return Response(headers={"x-from": "head"})

    @app.websocket("/api/v1/test-ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    return app


def client(tmp_path: Path, host: str = "localhost", **kw) -> TestClient:
    app = add_test_routes(create_app(make_settings(tmp_path, **kw)))
    return TestClient(app, base_url=f"http://{host}", raise_server_exceptions=False)


def assert_json_error(r, status: int, code: str | None = None) -> None:
    assert r.status_code == status, r.text
    assert r.headers["content-type"] == "application/json"
    body = ErrorResponse.model_validate_json(r.content, strict=True)
    if code is not None:
        assert body.code == code
    assert SECURITY.items() <= r.headers.items()


def body_of(error) -> dict:
    return error.body().model_dump(mode="json")


async def call(
    app, *, path: str, headers: list, chunks: tuple[bytes, ...] = (b"",), method: str = "POST"
) -> tuple[int, dict]:
    """Drive an ASGI app directly (a body in several messages, repeated headers)."""
    pending = [
        {"type": "http.request", "body": chunk, "more_body": i < len(chunks) - 1}
        for i, chunk in enumerate(chunks)
    ]
    sent: list[dict] = []

    async def receive():
        return pending.pop(0) if pending else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "headers": headers,
        "query_string": b"",
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8000),
    }
    await app(scope, receive, send)
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return sent[0]["status"], json.loads(body)


# ---- Host policy (DNS rebinding) -------------------------------------------------


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "localhost:8000",
        "LocalHost:8000",
        "app.localhost:8000",
        "127.0.0.1",
        "127.0.0.2:8000",
        "[::1]",
        "[::1]:8000",
    ],
)
@pytest.mark.parametrize("base_url", [None, "https://bt.example.invalid"])
def test_loopback_hosts_are_accepted(tmp_path: Path, host: str, base_url: str | None):
    """The container healthcheck connects to 127.0.0.1, the smoke test to localhost."""
    server = {"base_url": base_url} if base_url else {}
    with client(tmp_path, server=server) as c:
        assert c.get("/api/v1/system/health", headers={"host": host}).status_code == 200


@pytest.mark.parametrize(
    "host", ["192.168.1.20", "192.168.1.20:8000", "10.0.0.5:80", "[2001:db8::1]:8000", "[fe80::1]"]
)
def test_ip_literals_are_accepted_without_configuration(tmp_path: Path, host: str):
    """A rebinding attack carries the attacker's name, never a bare address."""
    with client(tmp_path) as c:
        assert c.get("/api/v1/system/health", headers={"host": host}).status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "attacker.example",
        "attacker.example:8000",
        "nas.local",
        "localhost.attacker.example",
        "127.0.0.1.attacker.example",
        "1.2.3",  # not an address: a name
        "::1",  # IPv6 must be bracketed
        "[::1",
        "[nope]",
        "[::1]x",
        "localhost:99999",
        "localhost:abc",
        "localhost:80:80",
        "",
    ],
)
def test_names_are_refused_without_configuration(tmp_path: Path, host: str):
    """Before the fix, any Host was served when server.base_url was unset."""
    with client(tmp_path) as c:
        for path in ("/", "/ingest", "/api/v1/system/health", "/api/v1/nope"):
            r = c.get(path, headers={"host": host})
            assert_json_error(r, 400, HostNotAllowed.code)
            assert "attacker" not in r.text


@pytest.mark.parametrize(
    ("base_url", "host"),
    [
        ("https://bt.example.invalid", "bt.example.invalid"),
        ("https://bt.example.invalid", "bt.example.invalid."),
        ("https://BT.Example.invalid:8443/sub/", "bt.example.invalid:8443"),
        ("https://bücher.example.invalid", "xn--bcher-kva.example.invalid"),
        ("https://faß.example.invalid", "xn--fa-hia.example.invalid"),
    ],
)
def test_base_url_host_is_accepted(tmp_path: Path, base_url: str, host: str):
    with client(tmp_path, server={"base_url": base_url}) as c:
        assert c.get("/api/v1/system/health", headers={"host": host}).status_code == 200


@pytest.mark.parametrize(
    "host", ["attacker.example", "bt.example.invalid.attacker.example", "www.bt.example.invalid"]
)
def test_other_names_are_refused_with_base_url(tmp_path: Path, host: str):
    with client(tmp_path, server={"base_url": "https://bt.example.invalid"}) as c:
        assert_json_error(c.get("/api/v1/system/health", headers={"host": host}), 400)


@pytest.mark.parametrize("host", ["nas.local", "NAS.local:8000", "nas.local.", "music.home.arpa"])
def test_allowed_hosts_are_accepted(tmp_path: Path, host: str):
    with client(tmp_path, server={"allowed_hosts": ["nas.local", "music.home.arpa"]}) as c:
        assert c.get("/api/v1/system/health", headers={"host": host}).status_code == 200
        assert_json_error(c.get("/api/v1/system/health", headers={"host": "nas.lan"}), 400)


def test_outside_home_assistant_a_refused_name_is_told_of_the_two_settings(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    """#544: the Home Assistant app's wording is for the app only."""
    with caplog.at_level(logging.WARNING, logger="boardtape.api.guards"), client(tmp_path) as c:
        r = c.get("/api/v1/system/health", headers={"host": "nas.lan"})
    assert r.status_code == 400 and r.json()["code"] == "request.host_not_allowed"
    (line,) = [m for m in caplog.messages if "refused a request for Host" in m]
    for said in (r.json()["hint"], line):
        assert "server.base_url" in said and "server.allowed_hosts" in said
        assert "Home Assistant" not in said and "own port" not in said


def test_allowed_host_names_use_idna_2008():
    """IDNA 2003 (str.encode("idna")) maps faß to fass; browsers send xn--fa-hia."""
    names = guards.allowed_host_names("https://faß.example", ["Bücher.example", "nas.local"])
    assert names == {"xn--fa-hia.example", "xn--bcher-kva.example", "nas.local"}
    assert guards.allowed_host_names("http://[::1]:8000", ["192.0.2.1"]) == frozenset()
    assert guards.allowed_host_names(None) == frozenset()


@pytest.mark.parametrize(
    ("base_url", "allowed"),
    [("https://user:hunter2@💩.example", []), (None, ["💩.example"])],
)
def test_names_idna_refuses_are_a_configuration_error(base_url: str | None, allowed: list[str]):
    with pytest.raises(SettingsError) as caught:
        guards.allowed_host_names(base_url, allowed)
    message = str(caught.value)
    assert "\n" not in message and "hunter2" not in message
    assert "punycode" in message


async def test_multiple_host_headers_are_refused(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    headers = [(b"host", b"localhost"), (b"host", b"attacker.example")]
    status, body = await call(app, method="GET", path="/api/v1/system/health", headers=headers)
    assert (status, body) == (400, body_of(HostNotAllowed()))


def test_websockets_follow_the_host_policy(tmp_path: Path):
    with client(tmp_path) as c:
        # websocket_connect always sends Host: testserver unless told otherwise.
        with c.websocket_connect("/api/v1/test-ws", headers={"host": "localhost"}) as ws:
            assert ws.receive_text() == "hello"
        with (
            pytest.raises(WebSocketDisconnect) as caught,
            c.websocket_connect("/api/v1/test-ws", headers={"host": "attacker.example"}),
        ):
            pass
        assert caught.value.code == 1008


def test_trailing_slash_redirect_stays_on_an_allowed_host(tmp_path: Path):
    """The redirect is built from Host; only allowed hosts get that far. Its Location
    keeps only the path, which carries the prefix (ADR-0023 decision 6)."""
    with client(tmp_path) as c:
        r = c.get(
            "/api/v1/system/health/",
            headers={"host": "attacker.example"},
            follow_redirects=False,
        )
        assert_json_error(r, 400)
        assert "location" not in r.headers
        r = c.get(
            "/api/v1/system/health/", headers={"host": "localhost:8000"}, follow_redirects=False
        )
    assert r.status_code == 307
    assert r.headers["location"] == "/api/v1/system/health"


# ---- Cross-site writes (CSRF) ----------------------------------------------------

ITEM = {"name": "x"}


@pytest.mark.parametrize("method", WRITES)
def test_clients_without_browser_headers_can_write(tmp_path: Path, method: str):
    """curl, scripts and API-key clients send neither Origin nor Sec-Fetch-Site."""
    with client(tmp_path) as c:
        r = c.request(method, "/api/v1/test-echo", json=ITEM)
    assert r.status_code == 200 and r.json() == ITEM


@pytest.mark.parametrize(
    ("host", "headers"),
    [
        ("localhost", {"origin": "http://localhost", "sec-fetch-site": "same-origin"}),
        ("localhost:8000", {"origin": "http://localhost:8000"}),
        ("192.168.1.20:8000", {"origin": "http://192.168.1.20:8000"}),
        ("[::1]:8000", {"origin": "http://[::1]:8000"}),
        # Behind a TLS proxy the request arrives as http while the page is https.
        ("localhost", {"origin": "https://localhost"}),
        ("localhost", {"sec-fetch-site": "none"}),
    ],
)
def test_same_origin_writes_pass(tmp_path: Path, host: str, headers: dict[str, str]):
    with client(tmp_path, host=host) as c:
        for method in WRITES:
            r = c.request(method, "/api/v1/test-echo", json=ITEM, headers=headers)
            assert r.status_code == 200, (method, r.text)


def test_an_internationalised_base_url_origin_is_compared_in_punycode(tmp_path: Path):
    with client(
        tmp_path, host="127.0.0.1", server={"base_url": "https://faß.example.invalid"}
    ) as c:
        r = c.post(
            "/api/v1/test-echo", json=ITEM, headers={"origin": "https://xn--fa-hia.example.invalid"}
        )
    assert r.status_code == 200


def test_base_url_origin_passes_when_a_proxy_rewrites_host(tmp_path: Path):
    with client(
        tmp_path, host="127.0.0.1:8000", server={"base_url": "https://bt.example.invalid"}
    ) as c:
        r = c.post(
            "/api/v1/test-echo",
            json=ITEM,
            headers={"origin": "https://bt.example.invalid", "sec-fetch-site": "same-origin"},
        )
    assert r.status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"origin": "https://attacker.example"},
        {"origin": "https://attacker.example", "sec-fetch-site": "cross-site"},
        {"origin": "null"},  # sandboxed frames, data: URLs
        {"origin": "http://localhost:9999"},  # another service on this machine
        {"origin": "http://localhost", "sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},  # another service under the same domain
    ],
)
@pytest.mark.parametrize("method", WRITES)
def test_cross_site_writes_are_refused(tmp_path: Path, method: str, headers: dict[str, str]):
    with client(tmp_path) as c:
        r = c.request(method, "/api/v1/test-echo", json=ITEM, headers=headers)
    assert_json_error(r, 403, CrossSiteRefused.code)


def test_cross_site_reads_are_not_refused(tmp_path: Path):
    with client(tmp_path) as c:
        r = c.get(
            "/api/v1/system/health",
            headers={"origin": "https://attacker.example", "sec-fetch-site": "cross-site"},
        )
    assert r.status_code == 200


def test_configured_cors_origins_may_write(tmp_path: Path):
    with client(tmp_path, cors={"allowed_origins": [UI_ORIGIN]}) as c:
        r = c.post(
            "/api/v1/test-echo",
            json=ITEM,
            headers={"origin": UI_ORIGIN, "sec-fetch-site": "cross-site"},
        )
        assert r.status_code == 200
        assert r.headers["access-control-allow-origin"] == UI_ORIGIN
        other = c.post("/api/v1/test-echo", json=ITEM, headers={"origin": UI_ORIGIN + ".evil"})
        assert_json_error(other, 403)


@pytest.mark.parametrize(
    "content_type",
    ["text/plain", "Text/Plain; charset=utf-8", "application/x-www-form-urlencoded"],
)
@pytest.mark.parametrize("method", WRITES)
def test_form_body_types_are_refused(tmp_path: Path, method: str, content_type: str):
    """The types a cross-site form or no-preflight fetch can send, even with JSON inside."""
    with client(tmp_path) as c:
        r = c.request(
            method,
            "/api/v1/test-echo",
            content=b'{"name": "x"}',
            headers={"content-type": content_type},
        )
    assert_json_error(r, 415, UnsupportedContentType.code)


def test_multipart_is_left_to_the_route(tmp_path: Path):
    with client(tmp_path) as c:
        r = c.post("/api/v1/test-size", files={"f": ("a.txt", b"abc")})
    assert r.status_code == 200


def test_cross_site_websockets_are_refused(tmp_path: Path):
    with client(tmp_path) as c:
        with (
            pytest.raises(WebSocketDisconnect) as caught,
            c.websocket_connect(
                "/api/v1/test-ws",
                headers={"host": "localhost", "origin": "https://attacker.example"},
            ),
        ):
            pass
        assert caught.value.code == 1008
        with c.websocket_connect(
            "/api/v1/test-ws", headers={"host": "localhost", "origin": "http://localhost"}
        ) as ws:
            assert ws.receive_text() == "hello"


# ---- Body size -------------------------------------------------------------------


def test_default_body_limit_is_one_mebibyte():
    assert MAX_BODY_BYTES == guards.MAX_BODY_BYTES == 1024 * 1024


def test_bodies_up_to_the_limit_are_accepted(tmp_path: Path):
    with client(tmp_path) as c:
        r = c.post("/api/v1/test-size", content=b"x" * MAX_BODY_BYTES)
    assert r.json() == {"size": MAX_BODY_BYTES}


@pytest.mark.parametrize("path", ["/api/v1/test-size", "/api/v1/test-echo", "/api/v1/nope", "/"])
def test_declared_oversize_bodies_are_refused_up_front(tmp_path: Path, path: str):
    with client(tmp_path) as c:
        r = c.post(
            path,
            content=b"x" * (MAX_BODY_BYTES + 1),
            headers={"content-type": "application/json"},
        )
    assert_json_error(r, 413, RequestTooLarge.code)


@pytest.mark.parametrize("path", ["/api/v1/test-size", "/api/v1/test-echo"])
def test_streamed_oversize_bodies_are_refused(tmp_path: Path, path: str):
    """No Content-Length (chunked): the bytes are counted as they arrive."""

    def chunks():
        for _ in range(3):
            yield b" " * (MAX_BODY_BYTES // 2)

    with client(tmp_path) as c:
        r = c.post(path, content=chunks(), headers={"content-type": "application/json"})
    assert "content-length" not in r.request.headers
    assert_json_error(r, 413, RequestTooLarge.code)


async def test_a_lying_content_length_does_not_help(tmp_path: Path):
    async def reader(scope, receive, send):
        while (await receive()).get("more_body"):
            pass
        await JSONResponse({"read": True})(scope, receive, send)

    limited = guards.BodyLimit(reader, max_bytes=10)
    status, body = await call(
        limited, path="/x", headers=[(b"content-length", b"5")], chunks=(b"12345", b"678901")
    )
    assert (status, body) == (413, body_of(RequestTooLarge()))
    status, body = await call(limited, path="/x", headers=[], chunks=(b"12345", b"67890"))
    assert (status, body) == (200, {"read": True})


async def test_upload_routes_can_have_a_larger_limit():
    async def reader(scope, receive, send):
        while (await receive()).get("more_body"):
            pass
        await JSONResponse({"read": True})(scope, receive, send)

    limited = guards.BodyLimit(reader, max_bytes=10, larger={"/api/v1/uploads": 100})
    for path, status in [
        ("/api/v1/uploads", 200),
        ("/api/v1/uploads/abc", 200),
        ("/api/v1/uploadsx", 413),
        ("/api/v1/other", 413),
    ]:
        got, _ = await call(limited, path=path, headers=[], chunks=(b"x" * 50,))
        assert got == status, path


async def test_a_larger_limit_can_name_a_path_parameter():
    """``{name}`` stands for one whole segment, so the tracklist routes of every library match."""

    async def reader(scope, receive, send):
        while (await receive()).get("more_body"):
            pass
        await JSONResponse({"read": True})(scope, receive, send)

    limited = guards.BodyLimit(
        reader, max_bytes=10, larger={"/api/v1/libraries/{library_id}/ingest/tracklists": 100}
    )
    for path, status in [
        ("/api/v1/libraries/1/ingest/tracklists", 200),
        ("/api/v1/libraries/42/ingest/tracklists/preview", 200),
        ("/api/v1/libraries/1/ingest/tracklistsx", 413),
        ("/api/v1/libraries/1/ingest/previews", 413),
        ("/api/v1/libraries//ingest/tracklists", 413),
        ("/api/v1/libraries/1/2/ingest/tracklists", 413),
        ("/api/v1/libraries/{library_id}x/ingest/tracklists", 200),  # any one segment
        ("/api/v1/libraries", 413),
    ]:
        got, _ = await call(limited, path=path, headers=[], chunks=(b"x" * 50,))
        assert got == status, path


# ---- HEAD ------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/api/v1/system/health", "/", "/ingest", "/api/v1/openapi.json"])
def test_head_is_served_wherever_get_is(tmp_path: Path, path: str):
    """Uptime checkers use HEAD; it was a 405 on every FastAPI route."""
    with client(tmp_path) as c:
        get, head = c.get(path), c.head(path)
    assert head.status_code == 200
    assert head.content == b""
    assert head.headers["content-length"] == get.headers["content-length"]
    assert head.headers["content-type"] == get.headers["content-type"]
    assert SECURITY.items() <= head.headers.items()


def test_head_on_the_api_docs_and_the_spa(tmp_path: Path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>spa</title>")
    with client(tmp_path, web={"dist": dist}, server={"api_docs": True}) as c:
        for path in ("/api/docs", "/", "/ingest", "/api/v1/system/health"):
            r = c.head(path)
            assert r.status_code == 200 and r.content == b"", path
        assert c.head("/assets/missing.js").status_code == 404


def test_head_keeps_its_own_handler_and_other_refusals(tmp_path: Path):
    with client(tmp_path) as c:
        assert c.head("/api/v1/test-head").headers["x-from"] == "head"
        refused = c.head("/api/v1/test-size")  # POST only
        assert refused.status_code == 405 and refused.headers["allow"] == "POST"
        assert c.head("/api/v1/nope").status_code == 404


# ---- 500 and unreadable UI files ------------------------------------------------


def test_unhandled_errors_are_a_json_500_without_details(tmp_path: Path):
    with client(tmp_path) as c:
        r = c.get("/api/v1/test-boom", headers={"accept": "text/html"})
    assert_json_error(r, 500, InternalError.code)
    assert "internal detail" not in r.text and "Traceback" not in r.text


needs_permissions = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads files regardless of mode"
)


@needs_permissions
def test_an_unreadable_ui_directory_is_a_500_not_401(tmp_path: Path):
    dist = tmp_path / "dist"
    (dist / "locked").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>spa</title>")
    (dist / "locked" / "page.html").write_text("hidden")
    (dist / "locked").chmod(0)
    try:
        with client(tmp_path, web={"dist": dist}) as c:
            r = c.get("/locked/page.html")
    finally:
        (dist / "locked").chmod(0o755)
    assert_json_error(r, 500, InternalError.code)


@needs_permissions
def test_an_unreadable_ui_file_is_a_json_500(tmp_path: Path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>spa</title>")
    (dist / "locked.js").write_text("secret()")
    (dist / "locked.js").chmod(0)
    try:
        with client(tmp_path, web={"dist": dist}) as c:
            r = c.get("/locked.js")
    finally:
        (dist / "locked.js").chmod(0o644)
    assert_json_error(r, 500, InternalError.code)


def test_every_guard_error_is_json(tmp_path: Path):
    with client(tmp_path, cors={"allowed_origins": [UI_ORIGIN]}) as c:
        # The configured web client can read the errors (CORS wraps the guards).
        r = c.post(
            "/api/v1/test-size", content=b"x" * (MAX_BODY_BYTES + 1), headers={"origin": UI_ORIGIN}
        )
        assert_json_error(r, 413)
        assert r.headers["access-control-allow-origin"] == UI_ORIGIN
        assert_json_error(c.get("/", headers={"host": "attacker.example"}), 400)
        assert_json_error(c.post("/api/v1/test-echo", headers={"origin": "null"}), 403)
