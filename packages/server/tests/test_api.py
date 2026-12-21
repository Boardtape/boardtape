# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import base64
import gc
import hashlib
import logging
import os
import re
import sys
import weakref
from pathlib import Path

import pytest
from at_head import at_head
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from boardtape import __version__
from boardtape.api import app as app_module
from boardtape.api import docs as api_docs
from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings

SECURITY = {
    "cross-origin-opener-policy": "same-origin",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}
DEFAULT_CSP = (
    "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)


NOT_FOUND = {
    "code": "http.not_found",
    "message": "Not Found",
    "hint": None,
    "retryable": False,
    "fields": [],
}


def local_client(app, **kw) -> TestClient:
    """A test client that sends ``Host: localhost``.

    TestClient's default, ``testserver``, is a name the Host policy refuses.
    """
    return TestClient(app, base_url="http://localhost", **kw)


def make_settings(tmp_path: Path, **kw) -> Settings:
    db = tmp_path / "data" / "boardtape.db"
    database = DatabaseSettings(url=f"sqlite+aiosqlite:///{db}")
    settings = Settings(data_dir=tmp_path / "data", database=database, **kw)
    at_head(settings)
    return settings


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    return make_settings(tmp_path)


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>spa</title>")
    (dist / "assets" / "app-1a2b3c.js").write_text("console.log(1)")
    (dist / "favicon.svg").write_text("<svg/>")
    (dist / "cut-opener.js").write_text("window.opener = null;")
    return dist


@pytest.fixture
def spa(tmp_path: Path, dist: Path):
    app = create_app(make_settings(tmp_path, web={"dist": dist}))
    assert app.state.ui == "spa"
    with local_client(app) as client:
        yield client


def test_health(settings: Settings):
    with local_client(create_app(settings)) as client:
        r = client.get("/api/v1/system/health")
    assert r.status_code == 200
    assert r.json() == {
        "status": "ok",
        "version": __version__,
        "database": "ok",
        "worker": "running",
        "scheduler": "running",
    }


def test_health_status_is_an_open_string_in_openapi(settings: Settings):
    with local_client(create_app(settings)) as client:
        spec = client.get("/api/v1/openapi.json").json()
    status = spec["components"]["schemas"]["Health"]["properties"]["status"]
    assert status["type"] == "string"
    assert "enum" not in status and "const" not in status


def test_placeholder_ui_when_no_build(settings: Settings):
    app = create_app(settings)
    assert app.state.ui == "placeholder"
    with local_client(app) as client:
        for path in ("/", "/ingest"):
            r = client.get(path)
            assert r.status_code == 200
            assert "Boardtape" in r.text and "/api/v1/system/health" in r.text
            assert r.headers["cache-control"] == "no-cache"
            assert SECURITY.items() <= r.headers.items()


def test_configured_dist_without_index_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    empty = tmp_path / "empty-dist"
    empty.mkdir()
    with caplog.at_level(logging.ERROR, logger="boardtape.api.ui"):
        app = create_app(make_settings(tmp_path, web={"dist": empty}))
    assert app.state.ui == "placeholder"
    assert any("no index.html" in r.getMessage() for r in caplog.records)


def test_spa_fallback_and_api_404(spa: TestClient):
    assert "spa" in spa.get("/ingest").text  # client-side route
    assert spa.get("/assets/app-1a2b3c.js").status_code == 200
    assert spa.get("/assets/missing.js").status_code == 404
    assert spa.get("/api/v1/nope").status_code == 404
    assert spa.get("/api/v1/system/health").json()["status"] == "ok"


@pytest.mark.parametrize(
    "path", ["/", "/ingest", "/artists/Mr.Oizo", "/sets/2026.01.01", "/apiary", "/apis/x"]
)
def test_client_routes_get_index_uncached(spa: TestClient, path: str):
    r = spa.get(path)
    assert r.status_code == 200
    assert "spa" in r.text
    assert r.headers["cache-control"] == "no-cache"


def test_index_revalidation_keeps_no_cache(spa: TestClient):
    first = spa.get("/")
    again = spa.get("/", headers={"if-none-match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.headers["cache-control"] == "no-cache"


def test_unhashed_scripts_are_revalidated(spa: TestClient):
    # cut-opener.js is a security fix (ADR-0004): a release must reach browsers.
    r = spa.get("/cut-opener.js")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/javascript")
    assert r.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("path", ["/cut-opener-old.js", "/sets/x.mjs"])
def test_missing_scripts_are_404_not_index(spa: TestClient, path: str):
    r = spa.get(path)
    assert r.status_code == 404
    assert "spa" not in r.text


def test_hashed_assets_are_immutable(spa: TestClient):
    r = spa.get("/assets/app-1a2b3c.js")
    assert "immutable" in r.headers["cache-control"]
    assert "cache-control" not in spa.get("/favicon.svg").headers


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("path", ["/api", "/api/", "/api/v1/nope", "/api/v2/x.json"])
def test_unknown_api_paths_are_json_404(spa: TestClient, method: str, path: str):
    r = spa.request(method, path)
    assert r.status_code == 404
    assert r.json() == NOT_FOUND


def test_wrong_method_on_a_real_route_is_405(spa: TestClient):
    assert spa.post("/api/v1/system/health").status_code == 405


async def raw_get(app, path: str) -> tuple[int, bytes]:
    """GET with an unnormalised path (HTTP clients collapse "/../" themselves)."""
    sent: list[dict] = []
    requested = False

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        # The client has gone: a response that listens for that ends at once
        # instead of waiting (if a file were served, its 200 still shows).
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"localhost")],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
    }
    await app(scope, receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, body


@pytest.mark.parametrize(
    "path",
    ["/../secret.txt", "/../../secret.txt", "/assets/../../secret.txt", "/a/../../secret.txt"],
)
async def test_raw_dot_dot_paths_are_404(tmp_path: Path, dist: Path, path: str):
    (tmp_path / "secret.txt").write_text("TOP SECRET")
    app = create_app(make_settings(tmp_path, web={"dist": dist}))
    status, body = await raw_get(app, path)
    assert b"TOP SECRET" not in body
    assert status == 404


@pytest.mark.parametrize(
    "path", ["../secret.txt", "../../secret.txt", "assets/../../secret.txt", "/etc/passwd", "ABS"]
)
async def test_static_lookup_refuses_paths_outside_the_dist(tmp_path: Path, dist: Path, path: str):
    """The guard itself, without an HTTP round trip: 404, never a file or index.html."""
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET")
    path = str(secret) if path == "ABS" else path
    with pytest.raises(HTTPException) as caught:
        await ui.SPAStaticFiles(dist).get_response(path, {"method": "GET", "headers": []})
    assert caught.value.status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/%2e%2e/secret.txt",
        "/..%2fsecret.txt",
        "/assets/..%2f..%2fsecret.txt",
        "/%2e%2e%2f%2e%2e%2fsecret.txt",
        "/outside/secret.txt",
        "/outside-file",
    ],
)
def test_path_traversal_is_404(tmp_path: Path, dist: Path, spa: TestClient, path: str):
    (tmp_path / "secret.txt").write_text("TOP SECRET")
    (dist / "outside").symlink_to(tmp_path, target_is_directory=True)
    (dist / "outside-file").symlink_to(tmp_path / "secret.txt")
    r = spa.get(path)
    assert "TOP SECRET" not in r.text
    assert r.status_code == 404


def test_security_headers_everywhere(spa: TestClient):
    for r in (
        spa.get("/"),
        spa.get("/assets/app-1a2b3c.js"),
        spa.get("/api/v1/system/health"),
        spa.get("/api/v1/nope"),
        spa.get("/api/v1/openapi.json"),
    ):
        assert SECURITY.items() <= r.headers.items(), r.url


@pytest.mark.parametrize("cors", [False, True])
def test_security_headers_on_unhandled_errors(tmp_path: Path, dist: Path, cors: bool):
    """A 500 from an unhandled exception comes from ServerErrorMiddleware, outside
    every add_middleware() layer, and must still carry the headers."""
    extra = {"cors": {"allowed_origins": ["https://ui.example.invalid"]}} if cors else {}
    app = create_app(make_settings(tmp_path, web={"dist": dist}, **extra))

    @app.get("/api/v1/test-boom")
    async def boom() -> None:
        raise RuntimeError("internal detail")

    with local_client(app, raise_server_exceptions=False) as client:
        r = client.get("/api/v1/test-boom", headers={"Origin": "https://ui.example.invalid"})
    assert r.status_code == 500
    assert "internal detail" not in r.text
    assert SECURITY.items() <= r.headers.items()


def test_openapi_lives_under_v1(settings: Settings):
    with local_client(create_app(settings)) as client:
        spec = client.get("/api/v1/openapi.json").json()
    assert spec["openapi"].startswith("3.1")
    assert "/api/v1/system/health" in spec["paths"]


def test_lifespan_creates_parent_of_explicit_sqlite_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db = tmp_path / "elsewhere" / "nested" / "bt.db"
    # The database stays unmigrated, so that nothing but the lifespan makes its folder;
    # the one startup step that needs its tables is left out (test_default_instances).
    monkeypatch.setattr(app_module, "create_default_instances", _no_defaults)
    app = create_app(
        Settings(
            data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}")
        )
    )
    with local_client(app):
        assert db.parent.is_dir()
    # data_dir itself now exists, as the worker's work_dir is inside it; the database is not.
    assert not os.path.exists(tmp_path / "data" / "boardtape.db")


async def _no_defaults(*args: object) -> list[int]:
    return []


def csp(response) -> dict[str, str]:
    policy = response.headers["content-security-policy"]
    return dict(part.strip().split(" ", 1) for part in policy.split(";"))


def test_default_csp_everywhere(spa: TestClient):
    for path in ("/", "/ingest", "/assets/app-1a2b3c.js", "/api/v1/system/health", "/api/v1/nope"):
        assert spa.get(path).headers["content-security-policy"] == DEFAULT_CSP, path


def test_ingest_cannot_be_framed(spa: TestClient, settings: Settings):
    with local_client(create_app(settings)) as placeholder:
        for client in (spa, placeholder):
            r = client.get("/ingest")
            assert r.headers["x-frame-options"] == "DENY"
            assert csp(r)["frame-ancestors"] == "'none'"


def test_placeholder_csp_allows_only_its_own_inline_style(settings: Settings):
    with local_client(create_app(settings)) as client:
        r = client.get("/")
    policy = csp(r)
    styles = re.findall(r"<style>(.*?)</style>", r.text, re.DOTALL)
    assert len(styles) == 1
    digest = base64.b64encode(hashlib.sha256(styles[0].encode()).digest()).decode()
    assert policy["style-src"] == f"'sha256-{digest}'"
    assert "<script" not in r.text
    assert policy["default-src"] == "'self'" and policy["frame-ancestors"] == "'none'"
    assert "unsafe-inline" not in r.headers["content-security-policy"]


WEB_DIST = Path(__file__).resolve().parents[3] / "web" / "dist"


#: Set in CI, which builds the UI first: there a missing build is a failure.
REQUIRE_WEB_DIST = "BOARDTAPE_REQUIRE_WEB_DIST"


def require_built_ui() -> None:
    if (WEB_DIST / "index.html").is_file():
        return
    if os.environ.get(REQUIRE_WEB_DIST) == "1":
        pytest.fail(f"web/dist is not built but {REQUIRE_WEB_DIST}=1 (run: pnpm -C web build)")
    pytest.skip("web/dist not built")


def test_a_missing_ui_build_fails_only_when_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(sys.modules[__name__], "WEB_DIST", tmp_path / "missing")
    monkeypatch.delenv(REQUIRE_WEB_DIST, raising=False)
    with pytest.raises(pytest.skip.Exception):
        require_built_ui()
    monkeypatch.setenv(REQUIRE_WEB_DIST, "1")
    with pytest.raises(pytest.fail.Exception, match=REQUIRE_WEB_DIST):
        require_built_ui()


def test_built_ui_has_no_inline_code_for_the_csp_to_block():
    require_built_ui()
    html = (WEB_DIST / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script\b([^>]*)>", html)
    assert scripts and all("src=" in attrs for attrs in scripts)
    assert "<style" not in html and " style=" not in html
    assert not re.search(r"""(src|href)=["']?(https?:)?//""", html)  # all same-origin


def test_api_docs_are_off_by_default(settings: Settings):
    with local_client(create_app(settings)) as client:
        assert client.get("/api/docs").status_code == 404
        assert client.get("/api/docs").json() == NOT_FOUND
        assert client.get("/docs/oauth2-redirect").status_code == 404
        assert client.get("/api/v1/openapi.json").status_code == 200  # still served


def test_docs_paths_stay_with_the_spa_when_off(spa: TestClient):
    r = spa.get("/docs/oauth2-redirect")  # FastAPI's default oauth2 redirect route
    assert r.status_code == 200 and "spa" in r.text


@pytest.fixture
def docs_client(tmp_path: Path, dist: Path):
    app = create_app(make_settings(tmp_path, web={"dist": dist}, server={"api_docs": True}))
    with local_client(app) as client:
        yield client


def test_api_docs_when_enabled_are_pinned_with_sri(docs_client: TestClient):
    r = docs_client.get("/api/docs")
    assert r.status_code == 200
    assert "@5/" not in r.text
    version = api_docs.SWAGGER_UI_VERSION
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    for url, sri in (
        (api_docs.SWAGGER_JS, api_docs.SWAGGER_JS_SRI),
        (api_docs.SWAGGER_CSS, api_docs.SWAGGER_CSS_SRI),
    ):
        assert f"swagger-ui-dist@{version}/" in url
        assert f'"{url}" integrity="{sri}" crossorigin="anonymous"' in r.text
        assert re.fullmatch(r"sha256-[A-Za-z0-9+/]{43}=", sri)
    assert 'data-openapi-url="/api/v1/openapi.json"' in r.text
    assert SECURITY.items() <= r.headers.items()


def test_api_docs_csp_is_relaxed_only_on_the_docs_route(docs_client: TestClient):
    r = docs_client.get("/api/docs")
    policy = csp(r)
    inline = re.findall(r"<script>(.*?)</script>", r.text, re.DOTALL)
    assert len(inline) == 1
    digest = base64.b64encode(hashlib.sha256(inline[0].encode()).digest()).decode()
    assert policy["script-src"] == f"{api_docs.SWAGGER_JS} 'sha256-{digest}'"
    assert policy["frame-ancestors"] == "'none'" and policy["object-src"] == "'none'"
    assert "unsafe-inline" not in policy["script-src"]
    for path in ("/", "/ingest", "/api/v1/system/health", "/api/v1/openapi.json"):
        assert docs_client.get(path).headers["content-security-policy"] == DEFAULT_CSP


@pytest.mark.parametrize("build", ["placeholder", "spa"])
def test_an_app_that_has_answered_is_freed(settings: Settings, dist: Path, build: str):
    """FastAPI keeps each endpoint it has called for the life of the process.

    One that closes over the app would keep every app the tests make, and slow
    each full garbage collection until it outlasts SQLite's busy timeout.
    """
    changes = {"server": {"api_docs": True}, "web": {"dist": dist if build == "spa" else None}}
    app = create_app(Settings.model_validate({**settings.model_dump(), **changes}))
    with local_client(app) as client:
        for path in ("/", "/ingest", "/api/docs", api_docs.OPENAPI_PATH, "/api/v1/system/health"):
            assert client.get(path).status_code == 200
    alive = weakref.ref(app)
    del app, client
    gc.collect()
    assert alive() is None


def test_api_docs_follow_root_path(tmp_path: Path, dist: Path):
    app = create_app(make_settings(tmp_path, web={"dist": dist}, server={"api_docs": True}))
    with local_client(app, root_path="/bt") as client:
        r = client.get("/bt/api/docs")
    assert 'data-openapi-url="/bt/api/v1/openapi.json"' in r.text


# The Host policy, CSRF guard, body limit and HEAD: test_api_guards.py


# ---- CORS ------------------------------------------------------------------------

UI_ORIGIN = "https://ui.example.invalid"
CORS_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


def preflight(client: TestClient, origin: str, method: str = "POST"):
    return client.options(
        "/api/v1/system/health",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )


@pytest.fixture
def cors_client(tmp_path: Path, dist: Path):
    app = create_app(
        make_settings(tmp_path, web={"dist": dist}, cors={"allowed_origins": [UI_ORIGIN]})
    )
    with local_client(app) as client:
        yield client


def test_cors_preflight_for_a_configured_origin(cors_client: TestClient):
    r = preflight(cors_client, UI_ORIGIN)
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == UI_ORIGIN
    # Bearer tokens, never cookies: credentials must not be allowed cross-origin.
    assert "access-control-allow-credentials" not in r.headers
    methods = {m.strip() for m in r.headers["access-control-allow-methods"].split(",")}
    assert methods == CORS_METHODS
    allowed_headers = r.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed_headers and "idempotency-key" in allowed_headers

    get = cors_client.get("/api/v1/system/health", headers={"Origin": UI_ORIGIN})
    assert get.headers["access-control-allow-origin"] == UI_ORIGIN
    assert "access-control-allow-credentials" not in get.headers


@pytest.mark.parametrize("method", ["HEAD", "OPTIONS", "TRACE", "CONNECT"])
def test_cors_preflight_refuses_other_methods(cors_client: TestClient, method: str):
    r = preflight(cors_client, UI_ORIGIN, method)
    assert r.status_code == 400
    assert "access-control-allow-credentials" not in r.headers


@pytest.mark.parametrize("origin", ["https://attacker.example", "https://ui.example.invalid.evil"])
def test_cors_ignores_unconfigured_origins(cors_client: TestClient, origin: str):
    r = preflight(cors_client, origin)
    assert r.status_code == 400
    assert "access-control-allow-origin" not in r.headers
    get = cors_client.get("/api/v1/system/health", headers={"Origin": origin})
    assert get.status_code == 200
    assert not [h for h in get.headers if h.startswith("access-control-")]


def test_no_cors_headers_without_configured_origins(spa: TestClient):
    r = preflight(spa, UI_ORIGIN)
    assert not [h for h in r.headers if h.startswith("access-control-")]
    get = spa.get("/api/v1/system/health", headers={"Origin": UI_ORIGIN})
    assert not [h for h in get.headers if h.startswith("access-control-")]


# ---- UI routing details ------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "root_path", "expected"),
    [
        ("/bt/api/v1/x", "/bt", "/api/v1/x"),
        ("/bt", "/bt", ""),
        ("/api/v1/x", "", "/api/v1/x"),
        ("/btx/api", "/bt", "/btx/api"),  # only at a segment boundary
        ("/api/v1/x", "/ap", "/api/v1/x"),
        ("/other/api", "/bt", "/other/api"),
    ],
)
def test_route_path_strips_root_path_at_a_boundary(path: str, root_path: str, expected: str):
    assert ui.route_path({"path": path, "root_path": root_path}) == expected


def test_api_paths_under_a_root_path_get_the_json_404(tmp_path: Path, dist: Path):
    app = create_app(make_settings(tmp_path, web={"dist": dist}))
    with local_client(app, root_path="/bt") as client:
        r = client.get("/bt/api/v1/nope")
        assert r.status_code == 404 and r.json() == NOT_FOUND
        assert client.get("/bt/api/v1/system/health").json()["status"] == "ok"
        page = client.get("/bt/ingest")
        assert page.status_code == 200 and "spa" in page.text


def test_root_path_is_only_stripped_at_a_segment_boundary(tmp_path: Path, dist: Path):
    """With root_path /ap, /api/... is not /ap + i/...: it stays an API path."""
    app = create_app(make_settings(tmp_path, web={"dist": dist}))
    with local_client(app, root_path="/ap") as client:
        r = client.get("/api/v1/nope")
    assert r.status_code == 404 and r.json() == NOT_FOUND


@pytest.mark.parametrize(
    "path", ["../secret.txt", "a/../../secret.txt", "/etc/passwd", "assets/x.js", "assets"]
)
def test_paths_outside_the_ui_or_under_assets_are_not_client_routes(dist: Path, path: str):
    assert ui.SPAStaticFiles(dist)._is_client_route(path) is False


@pytest.mark.parametrize("path", ["", ".", "ingest", "sets/2026.01.01"])
def test_missing_ui_paths_are_client_routes(dist: Path, path: str):
    assert ui.SPAStaticFiles(dist)._is_client_route(path) is True


def test_a_dangling_symlink_is_404_not_index(tmp_path: Path, dist: Path, spa: TestClient):
    (dist / "gone").symlink_to(tmp_path / "missing-target")
    r = spa.get("/gone")
    assert r.status_code == 404
    assert "spa" not in r.text


def test_every_html_file_is_revalidated(dist: Path, spa: TestClient):
    (dist / "about.html").write_text("<!doctype html><title>about</title>")
    r = spa.get("/about.html")
    assert r.status_code == 200 and "about" in r.text
    assert r.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("kind", ["websocket", "lifespan"])
async def test_ui_fallback_passes_non_http_scopes_to_the_router(dist: Path, kind: str):
    """StaticFiles only speaks HTTP; anything else gets the router's default."""
    called: list[str] = []

    async def not_found(scope, receive, send) -> None:
        called.append(scope["type"])

    class Static(ui.SPAStaticFiles):
        async def __call__(self, scope, receive, send) -> None:
            raise AssertionError("static files got a non-HTTP scope")

    fallback = ui.UIFallback(Static(dist), not_found)
    scope = {"type": kind, "path": "/ingest", "root_path": ""}
    await fallback(scope, None, None)  # type: ignore[arg-type]
    assert called == [kind]
