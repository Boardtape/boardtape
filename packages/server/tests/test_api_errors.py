# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The API's error body (API-3): one shape, a stable code, a message, a hint, the fields.

There are few routes yet, so the tests add throwaway ones. ``test_api_guards.py``
checks each guard's refusal in detail; here one of each shows they share the shape.
"""

import inspect
import re
from pathlib import Path

import pytest
from at_head import at_head
from fastapi import FastAPI, HTTPException, Query
from fastapi.testclient import TestClient
from pydantic import BaseModel

from boardtape.api import errors, ui
from boardtape.api.app import create_app
from boardtape.api.errors import (
    ApiError,
    Conflict,
    ErrorResponse,
    NotFound,
    ValidationFailed,
)
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.errors import BoardtapeError
from boardtape_sdk import PluginError

CODE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
SECRET = "synthetic-secret-value-7f3a"


class Thing(BaseModel):
    name: str
    count: int


class StorageFull(BoardtapeError):
    code = "storage.full"
    retryable = True


@pytest.fixture(autouse=True)
def no_bundled_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")


def add_test_routes(app: FastAPI) -> FastAPI:
    @app.get("/api/v1/test-not-found", include_in_schema=False)
    async def not_found() -> None:
        raise NotFound("No such thing.", hint="List the things to find its id.")

    @app.get("/api/v1/test-conflict", include_in_schema=False)
    async def conflict() -> None:
        raise Conflict(headers={"retry-after": "5"}, retryable=True)

    @app.get("/api/v1/test-core-error", include_in_schema=False)
    async def core_error() -> None:
        raise ApiError.from_error(StorageFull("The library is full.", hint="Free some space."))

    @app.get("/api/v1/test-plugin-error", include_in_schema=False)
    async def plugin_error() -> None:
        error = PluginError("source.unavailable", "The source did not answer.", retryable=True)
        raise ApiError.from_error(error, status_code=502)

    @app.get("/api/v1/test-escaped-core-error", include_in_schema=False)
    async def escaped_core_error() -> None:
        raise StorageFull(f"full at /srv/{SECRET}")

    @app.get("/api/v1/test-boom", include_in_schema=False)
    async def boom() -> None:
        raise RuntimeError(f"internal detail {SECRET}")

    @app.get("/api/v1/test-http/{status}", include_in_schema=False)
    async def http(status: int) -> None:
        headers = {"www-authenticate": "Bearer"} if status == 401 else None
        raise HTTPException(status, headers=headers)

    @app.get("/api/v1/test-http-detail", include_in_schema=False)
    async def http_detail() -> None:
        raise HTTPException(404, detail="That thing has gone.")

    @app.post("/api/v1/test-things", include_in_schema=False)
    async def things(thing: Thing, verbose: bool = Query(False)) -> Thing:
        return thing

    return app


def client(tmp_path: Path, **kw) -> TestClient:
    db = tmp_path / "data" / "boardtape.db"
    settings = Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}"), **kw
    )
    at_head(settings)
    app = add_test_routes(create_app(settings))
    return TestClient(app, base_url="http://localhost", raise_server_exceptions=False)


def error_of(r, status: int) -> ErrorResponse:
    """The response's body, which must be exactly an ErrorResponse."""
    assert r.status_code == status, r.text
    assert r.headers["content-type"] == "application/json"
    assert set(r.json()) == {"code", "message", "hint", "retryable", "fields"}
    body = ErrorResponse.model_validate_json(r.content, strict=True)
    assert CODE.match(body.code), body.code
    return body


# ---- Routes --------------------------------------------------------------------


def test_a_route_raises_a_coded_error(tmp_path: Path):
    with client(tmp_path) as c:
        body = error_of(c.get("/api/v1/test-not-found"), 404)
    assert body == ErrorResponse(
        code="http.not_found",
        message="No such thing.",
        hint="List the things to find its id.",
        retryable=False,
        fields=[],
    )


def test_an_error_keeps_its_headers_and_retryable(tmp_path: Path):
    with client(tmp_path) as c:
        r = c.get("/api/v1/test-conflict")
    body = error_of(r, 409)
    assert (body.code, body.message, body.retryable) == ("http.conflict", "Conflict", True)
    assert r.headers["retry-after"] == "5"


def test_core_and_plugin_errors_pass_on_their_own_code(tmp_path: Path):
    with client(tmp_path) as c:
        core = error_of(c.get("/api/v1/test-core-error"), 400)
        plugin = error_of(c.get("/api/v1/test-plugin-error"), 502)
    assert (core.code, core.message, core.hint, core.retryable) == (
        "storage.full",
        "The library is full.",
        "Free some space.",
        True,
    )
    assert (plugin.code, plugin.message, plugin.hint, plugin.retryable) == (
        "source.unavailable",
        "The source did not answer.",
        None,
        True,
    )


@pytest.mark.parametrize("path", ["/api/v1/test-boom", "/api/v1/test-escaped-core-error"])
def test_unhandled_errors_are_a_coded_500_without_detail(tmp_path: Path, path: str):
    """Anything but an ApiError, a BoardtapeError included, says nothing of itself."""
    with client(tmp_path) as c:
        r = c.get(path, headers={"accept": "text/html"})
    body = error_of(r, 500)
    assert body.code == "server.internal_error" and body.retryable is False
    assert body.hint == "The server's log has the details."
    assert SECRET not in r.text and "Traceback" not in r.text


# ---- HTTPException and the router's own errors -----------------------------------


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (400, "http.bad_request", False),
        (401, "http.unauthorized", False),
        (403, "http.forbidden", False),
        (404, "http.not_found", False),
        (409, "http.conflict", False),
        (429, "http.too_many_requests", True),
        (418, "http.client_error", False),
        (503, "http.service_unavailable", True),
        (599, "http.server_error", False),
    ],
)
def test_http_exceptions_get_a_code_from_their_status(
    tmp_path: Path, status: int, code: str, retryable: bool
):
    with client(tmp_path) as c:
        r = c.get(f"/api/v1/test-http/{status}")
    body = error_of(r, status)
    assert (body.code, body.retryable, body.hint) == (code, retryable, None)
    if status == 401:
        assert r.headers["www-authenticate"] == "Bearer"


def test_an_http_exception_keeps_its_detail_as_the_message(tmp_path: Path):
    with client(tmp_path) as c:
        body = error_of(c.get("/api/v1/test-http-detail"), 404)
    assert (body.code, body.message) == ("http.not_found", "That thing has gone.")


def test_no_content_statuses_stay_without_a_body(tmp_path: Path):
    with client(tmp_path) as c:
        r = c.get("/api/v1/test-http/304")
    assert r.status_code == 304 and r.content == b""


def test_unknown_paths_and_wrong_methods(tmp_path: Path):
    with client(tmp_path) as c:
        missing = c.get("/api/v1/no-such-thing")
        wrong = c.delete("/api/v1/system/health")
        head = c.head("/api/v1/system/health")
    assert error_of(missing, 404).code == "http.not_found"
    assert error_of(wrong, 405).code == "http.method_not_allowed"
    # HEAD is answered wherever GET is (guards.HeadFallback); FastAPI lists it from 0.170.0.
    assert head.status_code == 200
    assert wrong.headers["allow"] in ("GET", "GET, HEAD")


# ---- Validation ----------------------------------------------------------------


def test_validation_errors_name_each_field(tmp_path: Path):
    with client(tmp_path) as c:
        r = c.post("/api/v1/test-things?verbose=maybe", json={"count": SECRET})
    body = error_of(r, 422)
    assert (body.code, body.retryable) == ("request.invalid", False)
    assert body.hint == ValidationFailed.default_hint
    named = {(f.location, f.field, f.code) for f in body.fields}
    assert named == {
        ("body", "name", "missing"),
        ("body", "count", "int_parsing"),
        ("query", "verbose", "bool_parsing"),
    }
    assert all(f.message for f in body.fields)
    # Pydantic keeps the refused input; the response never repeats it (SEC-7).
    assert SECRET not in r.text and "maybe" not in r.text


def test_a_body_that_is_not_json(tmp_path: Path):
    with client(tmp_path) as c:
        r = c.post(
            "/api/v1/test-things",
            content=b'{"name": ',
            headers={"content-type": "application/json"},
        )
    body = error_of(r, 422)
    assert [(f.location, f.field, f.code) for f in body.fields] == [("body", "", "json_invalid")]


def test_nested_fields_are_dotted():
    fields = errors.field_errors(
        [
            {"loc": ("body", "items", 0, "name"), "msg": "Field required", "type": "missing"},
            {"loc": ("path", "id"), "msg": "Input should be a valid integer", "type": "int_type"},
            {"loc": ("name",), "msg": "Field required", "type": "missing"},
        ]
    )
    assert [(f.location, f.field) for f in fields] == [
        ("body", "items.0.name"),
        ("path", "id"),
        ("body", "name"),
    ]


# ---- Guards -----------------------------------------------------------------------


def test_a_guards_refusal_has_the_same_shape(tmp_path: Path):
    with client(tmp_path) as c:
        host = c.get("/api/v1/system/health", headers={"host": "attacker.example"})
        cross = c.post("/api/v1/test-things", json={}, headers={"origin": "https://evil.example"})
        form = c.post("/api/v1/test-things", content=b"x", headers={"content-type": "text/plain"})
        large = c.post(
            "/api/v1/test-things",
            content=b"x",
            headers={"content-type": "application/json", "content-length": str(2 * 1024**2)},
        )
    refused = error_of(host, 400)
    assert refused.code == "request.host_not_allowed"
    assert refused.hint and "server.allowed_hosts" in refused.hint
    assert "attacker.example" not in host.text  # never echoes the header back
    assert error_of(cross, 403).code == "request.cross_site"
    assert error_of(form, 415).code == "request.unsupported_content_type"
    assert error_of(large, 413).code == "request.body_too_large"


# ---- Codes and the OpenAPI schema --------------------------------------------------


def api_error_classes() -> list[type[ApiError]]:
    return [
        cls for _, cls in inspect.getmembers(errors, inspect.isclass) if issubclass(cls, ApiError)
    ]


def test_codes_are_well_formed_and_unique():
    classes = api_error_classes()
    assert len(classes) > 5
    for cls in classes:
        assert CODE.match(cls.code), cls
        assert cls.default_message, cls
    for code in errors.HTTP_STATUS_CODES.values():
        assert CODE.match(code), code
    assert len({cls.code for cls in classes}) == len(classes), "two classes share a code"


def test_the_error_body_is_one_component_on_every_operation(tmp_path: Path):
    with client(tmp_path) as c:
        schema = c.get("/api/v1/openapi.json").json()
    components = schema["components"]["schemas"]
    error = components["ErrorResponse"]
    assert set(error["required"]) == {"code", "message", "hint", "retryable", "fields"}
    assert error["properties"]["fields"]["items"] == {"$ref": "#/components/schemas/FieldError"}
    assert set(components["FieldError"]["required"]) == {"location", "field", "message", "code"}
    # FastAPI's own validation body is not the one the API sends, so it must not appear.
    assert "HTTPValidationError" not in components and "ValidationError" not in components
    operations = [op for path in schema["paths"].values() for op in path.values()]
    assert operations
    for op in operations:
        assert op["responses"]["default"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ErrorResponse"
        }, op["operationId"]
