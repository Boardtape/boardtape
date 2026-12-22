# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Real responses of the running server match its published OpenAPI schema (PRD-0001 API-1).

API-1 says the published OpenAPI 3.1 schema always describes the running
server exactly. The UI's generated client is checked against the schema; this
holds the server's real answers to it. A whole session is driven through the
routes of a real app, with its startup, worker and scheduler: setup, sign-in,
API keys, plugin instances, a library, an ingest through the SDK's fake source
that is published, its tracklists and jobs, a subscription, the audit log, and
errors (401, 404, 409, 422). Every response is checked against what
``app.openapi()`` gives for its operation and status:

- a success status the operation does not list fails, as does a body on a
  ``204`` or a content type the operation does not list; an error status falls
  to the ``default`` response, which every operation has;
- a JSON body is validated against the response's schema, its ``$ref``s
  resolved to ``components/schemas``, and a property the schema does not
  declare fails too (stricter than JSON Schema, which allows it by default).

Then every ``GET`` whose success response is JSON must have answered with
success at least once, but those in ``NOT_REACHED``, each with its reason.

No JSON Schema validator is locked as a dependency, so the subset of JSON
Schema the generated schema uses is checked here (``problems``); a keyword it
does not know fails, rather than pass unchecked. ``format`` is checked for
``date-time`` and ``date`` only.

Nothing uses the network: the source is the SDK's fake, the player is the
SDK's fake player, the library is the local storage driver in a temporary
folder. Publishing needs ffmpeg and ffprobe. Runs on SQLite, and on
PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL`` names one. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from pipeline_harness import CLOSING, ThumbnailSource, clear

from boardtape import bookmarklet
from boardtape.api import app as app_module
from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.builtin.setlist_manual import ManualImporter
from boardtape.builtin.storage_local import LocalStorage
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.plugins.registry import LoadedPlugin
from boardtape_sdk.testing import FakePlayer

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
V1 = "/api/v1"
USERNAME = "synthetic-schema-admin"
PASSWORD = "synthetic schema password 0123"
NEW_PASSWORD = "synthetic schema password 4567"
MISSING = 987654
CLIENT_ERROR = range(400, 500)

#: GET operations with a JSON success response that the session does not reach, and why.
NOT_REACHED: dict[str, str] = {}

# ---------------------------------------------------------------- the validator

#: The keywords ``problems`` checks, or knows it may leave alone.
CHECKED = {
    "$ref", "type", "properties", "required", "additionalProperties", "items", "anyOf",
    "oneOf", "allOf", "enum", "const", "minLength", "maxLength", "minimum", "maximum",
    "minItems", "maxItems", "format",
}  # fmt: skip
ANNOTATIONS = {
    "title", "description", "default", "examples", "deprecated", "readOnly", "writeOnly",
    "contentMediaType", "contentEncoding",
}  # fmt: skip


def _is(value: Any, kind: str) -> bool:
    match kind:
        case "null":
            return value is None
        case "boolean":
            return isinstance(value, bool)
        case "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        case "number":
            return isinstance(value, int | float) and not isinstance(value, bool)
        case "string":
            return isinstance(value, str)
        case "array":
            return isinstance(value, list)
        case "object":
            return isinstance(value, dict)
    raise AssertionError(f"unknown JSON Schema type {kind!r}")


def _format_problem(value: str, fmt: str) -> str | None:
    try:
        if fmt == "date-time":
            dt.datetime.fromisoformat(value)
        elif fmt == "date":
            dt.date.fromisoformat(value)
    except ValueError:
        return f"{value!r} is not a {fmt}"
    return None


def problems(doc: dict[str, Any], schema: dict[str, Any], value: Any, at: str = "$") -> list[str]:
    """What is wrong with ``value`` under ``schema``, each with its place in the body."""
    unknown = set(schema) - CHECKED - ANNOTATIONS
    if unknown:
        return [f"{at}: the check does not know the keyword(s) {sorted(unknown)}"]
    found: list[str] = []
    if "$ref" in schema:
        ref = schema["$ref"]
        assert ref.startswith("#/components/schemas/"), ref
        target = doc["components"]["schemas"][ref.rsplit("/", 1)[1]]
        found += problems(doc, target, value, at)
    if "type" in schema:
        kinds = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is(value, kind) for kind in kinds):
            return [*found, f"{at}: {type(value).__name__} {value!r:.60}, the schema says {kinds}"]
    if "const" in schema and value != schema["const"]:
        found.append(f"{at}: {value!r}, the schema says const {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        found.append(f"{at}: {value!r}, the schema says one of {schema['enum']}")
    for sub in schema.get("allOf", []):
        found += problems(doc, sub, value, at)
    for word in ("anyOf", "oneOf"):
        if word in schema:
            each = [problems(doc, sub, value, at) for sub in schema[word]]
            matched = sum(not p for p in each)
            if matched == 0 or (word == "oneOf" and matched > 1):
                found.append(f"{at}: matches {matched} of {word}: {each}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 1e18):
            found.append(f"{at}: {len(value)} characters, outside the schema's length")
        if (fmt := schema.get("format")) and (problem := _format_problem(value, fmt)):
            found.append(f"{at}: {problem}")
    if _is(value, "number") and not (
        schema.get("minimum", value) <= value <= schema.get("maximum", value)
    ):
        found.append(f"{at}: {value} is outside the schema's range")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 1e18):
            found.append(f"{at}: {len(value)} items, outside the schema's count")
        if "items" in schema:
            for i, item in enumerate(value):
                found += problems(doc, schema["items"], item, f"{at}[{i}]")
    if isinstance(value, dict):
        declared = schema.get("properties", {})
        missing = [name for name in schema.get("required", []) if name not in value]
        found += [f"{at}: no {name!r}, which is required" for name in missing]
        # Strict: with ``properties`` and no ``additionalProperties``, nothing else is allowed.
        extra = schema.get("additionalProperties", "properties" not in schema)
        for name, item in value.items():
            if name in declared:
                found += problems(doc, declared[name], item, f"{at}.{name}")
            elif extra is False:
                found.append(f"{at}.{name}: a property the schema does not declare")
            elif isinstance(extra, dict):
                found += problems(doc, extra, item, f"{at}.{name}")
    return found


def operations(doc: dict[str, Any]) -> list[tuple[str, str, re.Pattern[str]]]:
    """Every (method, path template, pattern), templates with fewer parameters first."""
    found = [
        (method.upper(), path, re.compile("^" + re.sub(r"\{[^/}]+\}", "[^/]+", path) + "$"))
        for path, ops in doc["paths"].items()
        for method in ops
    ]
    return sorted(found, key=lambda op: op[1].count("{"))


def check_response(
    doc: dict[str, Any], method: str, path: str, status: int, content_type: str, body: bytes
) -> tuple[str | None, list[str]]:
    """The operation's path template that ``path`` matches, and what is wrong with the answer."""
    template = next((t for m, t, p in operations(doc) if m == method and p.match(path)), None)
    name = f"{method} {template or path} {status}"
    if template is None:
        return None, [f"{name}: no operation in the schema"]
    responses = doc["paths"][template][method.lower()]["responses"]
    key = str(status) if str(status) in responses else "default" if status >= 400 else None
    if key is None or key not in responses:
        return template, [f"{name}: a status the operation does not list ({sorted(responses)})"]
    content = responses[key].get("content", {})
    media = content_type.split(";")[0].strip()
    if not content:
        return template, [f"{name}: a body, where the schema lists none"] if body else []
    if media not in content:
        return template, [f"{name}: {media or 'no content type'}, the schema lists {list(content)}"]
    if media != "application/json":
        return template, []
    return template, [
        f"{name}: {p}" for p in problems(doc, content[media]["schema"], json.loads(body))
    ]


class Recorder:
    """Sends each request, checks its answer against the schema, and remembers what it reached."""

    def __init__(self, client: TestClient, doc: dict[str, Any]) -> None:
        self.client, self.doc = client, doc
        self.problems: list[str] = []
        self.succeeded: set[tuple[str, str]] = set()

    def __call__(self, method: str, path: str, expect: int | range = 200, **kw: Any) -> Any:
        r: Response = self.client.request(method, V1 + path, **kw)
        template, found = check_response(
            self.doc, method, r.request.url.path, r.status_code,
            r.headers.get("content-type", ""), r.content,
        )  # fmt: skip
        self.problems += found
        if template is not None and r.is_success:
            self.succeeded.add((method, template))
        assert r.status_code in (expect if isinstance(expect, range) else (expect,)), (
            f"{method} {path}: {r.status_code} {r.text}"
        )
        return r.json() if r.content and "json" in r.headers.get("content-type", "") else None

    def get(self, path: str, expect: int | range = 200, **kw: Any) -> Any:
        return self("GET", path, expect, **kw)

    def post(self, path: str, expect: int | range = 200, **kw: Any) -> Any:
        return self("POST", path, expect, **kw)

    def until(self, path: str, done: Any, within: float = 60) -> Any:
        """``GET path`` until ``done(body)``."""
        deadline = time.monotonic() + within
        while not done(body := self.get(path)):
            assert time.monotonic() < deadline, f"{path} did not settle: {body}"
            time.sleep(0.05)
        return body


def json_gets(doc: dict[str, Any]) -> set[tuple[str, str]]:
    """Every GET operation whose success response is JSON."""
    return {
        ("GET", path)
        for path, ops in doc["paths"].items()
        if "get" in ops
        and any(code.startswith("2") and "application/json" in r.get("content", {})
                for code, r in ops["get"]["responses"].items())
    }  # fmt: skip


# ---------------------------------------------------------------- the checks of the check

TOY = {
    "paths": {
        "/api/v1/things/{thing_id}": {
            "get": {
                "responses": {
                    "200": {
                        "content": {
                            "application/json": {"schema": {"$ref": "#/components/schemas/Thing"}}
                        }
                    },
                    "default": {"content": {"application/json": {"schema": {"type": "object"}}}},
                }
            },
            "delete": {"responses": {"204": {}}},
        }
    },
    "components": {
        "schemas": {
            "Thing": {
                "type": "object",
                "required": ["id", "seen_at"],
                "properties": {
                    "id": {"type": "integer"},
                    "seen_at": {"type": "string", "format": "date-time"},
                    "note": {"anyOf": [{"type": "string", "maxLength": 5}, {"type": "null"}]},
                    "tags": {"type": "array", "items": {"enum": ["a", "b"]}},
                },
            }
        }
    },
}
GOOD = b'{"id": 1, "seen_at": "2026-03-01T20:00:00Z", "note": null, "tags": ["a"]}'


@pytest.mark.parametrize(
    ("method", "status", "body", "wanted"),
    [
        ("GET", 200, b'{"id": "1", "seen_at": "2026-03-01T20:00:00Z"}', "$.id: str"),
        ("GET", 200, b'{"id": true, "seen_at": "2026-03-01T20:00:00Z"}', "$.id: bool"),
        ("GET", 200, b'{"id": 1}', "no 'seen_at', which is required"),
        ("GET", 200, b'{"id": 1, "seen_at": "yesterday"}', "is not a date-time"),
        ("GET", 200, b'{"id": 1, "seen_at": "2026-03-01", "extra": 1}', "does not declare"),
        ("GET", 200, b'{"id": 1, "seen_at": "2026-03-01", "note": "too long"}', "0 of anyOf"),
        ("GET", 200, b'{"id": 1, "seen_at": "2026-03-01", "tags": ["c"]}', "$.tags[0]: 'c'"),
        ("GET", 201, GOOD, "a status the operation does not list"),
        ("DELETE", 204, b"{}", "a body, where the schema lists none"),
        ("DELETE", 404, b"", "a status the operation does not list"),
        ("PUT", 200, GOOD, "no operation in the schema"),
    ],
    ids=["string-for-integer", "boolean-for-integer", "required", "format", "undeclared",
         "any-of", "enum", "unlisted-success", "body-on-204", "no-default", "no-operation"],
)  # fmt: skip
def test_the_check_refuses_what_the_schema_does_not_describe(
    method: str, status: int, body: bytes, wanted: str
):
    _, found = check_response(TOY, method, "/api/v1/things/7", status, "application/json", body)
    assert any(wanted in problem for problem in found), found


def test_the_check_passes_what_the_schema_describes():
    for method, status, body in (("GET", 200, GOOD), ("GET", 404, b"{}"), ("DELETE", 204, b"")):
        assert check_response(
            TOY, method, "/api/v1/things/7", status, "application/json", body
        ) == ("/api/v1/things/{thing_id}", [])


# ---------------------------------------------------------------- the running server


class SchemaSource(ThumbnailSource):
    """The fake source, which also says what it downloads with, as YouTube's does (CFG-8)."""

    async def components(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(id="yt-dlp", name="yt-dlp", status="ok", version="2026.01.01",
                                message="The synthetic one.", hint=None)]  # fmt: skip


class SchemaPlayer(FakePlayer):
    """The fake player, which also lists library sources, as Music Assistant's does (PLY-6)."""

    async def library_sources(self) -> list[SimpleNamespace]:
        found = {"id": "synthetic-folder", "name": "Synthetic Folder", "domain": "filesystem_local"}
        extra = {"available": True, "content_type": "music", "folders": ["Synthetic"]}
        return [SimpleNamespace(**found, **extra, chosen=False)]


#: A tracklist for the fake source's closing set, for the manual importer (ING-14).
CUE_SHEET = f"""REM SOURCE "fake"
REM SOURCE_ID "{CLOSING}"
PERFORMER "Synthetic Artist"
TITLE "Synthetic Closing Set"
FILE "synthetic.m4a" WAVE
  TRACK 01 AUDIO
    PERFORMER "Alpha Synth"
    TITLE "First"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    PERFORMER "Beta Synth"
    TITLE "Second"
    INDEX 01 00:04:00
""".encode()

PLUGINS = [
    LoadedPlugin("boardtape.sources", "fake", SchemaSource, "boardtape-sdk"),
    LoadedPlugin("boardtape.storage", "local", LocalStorage, "boardtape", first_party=True),
    LoadedPlugin("boardtape.players", "fake", SchemaPlayer, "boardtape-sdk"),
    LoadedPlugin("boardtape.setlists", "manual", ManualImporter, "boardtape", first_party=True),
]


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'schema.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


def bookmarklet_placeholder() -> str:
    """build.mjs's placeholder, the quotes included, encoded as the link holds it."""
    return quote('"__BOARDTAPE_BASE__"', safe="")


@pytest.fixture
def app(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, not_set_up: None
) -> Iterator[FastAPI]:
    """A real app, before setup, with only the fake plugins installed."""
    del not_set_up
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    monkeypatch.setattr(app_module, "load_plugins", lambda data_dir: list(PLUGINS))
    # The bookmarklet's template is built by build.mjs and ignored by Git, so a
    # checkout, CI's test job among them, may have none: give it one that holds
    # the placeholder and nothing else, as test_bookmarklet.py's stub does.
    template = tmp_path / "bookmarklet.txt"
    template.write_text(f"javascript:a({bookmarklet_placeholder()})\n", encoding="ascii")
    monkeypatch.setattr(bookmarklet, "TEMPLATE", template)
    (tmp_path / "imports").mkdir()
    settings = Settings(
        data_dir=tmp_path / "data",
        database=DatabaseSettings(url=database_url),
        imports={"roots": [str(tmp_path / "imports")]},
    )
    migrate.upgrade("head", settings)
    asyncio.run(_emptied(database_url))
    yield create_app(settings)
    asyncio.run(_emptied(database_url))


async def _emptied(url: str) -> None:
    engine = create_engine(url)
    try:
        await clear(engine, accounts=True)
    finally:
        await engine.dispose()


def session(api: Recorder, app: FastAPI, root: Path) -> None:
    """What an administrator does in a first session, through every kind of route."""
    api.get("/system/health")
    api.get("/libraries", 503)  # not set up yet (SETUP-1)
    api.get("/setup")
    admin = {"username": USERNAME, "password": PASSWORD}
    api.post("/setup", CLIENT_ERROR, json={"token": "synthetic-wrong-token", **admin})
    api.post("/setup", 201, json={"token": app.state.setup.issue_token(), **admin})
    api.get("/setup", 404)
    api.post("/auth/sign-out", 204)
    api.get("/auth/session", 401)
    api.post("/auth/sign-in", 401, json={**admin, "password": "synthetic wrong password"})
    api.post("/auth/sign-in", 204, json=admin)
    api.get("/auth/session")
    password = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    api.post("/auth/password", 204, json=password)
    api.post("/auth/end-other-sessions")
    key = api.post("/auth/keys", 201, json={"name": "Synthetic Key"})
    api.get("/auth/keys")
    api("DELETE", f"/auth/keys/{key['id']}", 204)
    api("DELETE", f"/auth/keys/{key['id']}", 404)

    api.get("/plugins")
    instances = "/plugins/instances"
    (root / "library").mkdir()
    storage = api.post(instances, 201, json={
        "kind": "storage", "plugin": "local", "name": "Synthetic Folder",
        "config": {"root": str(root / "library")},
    })["id"]  # fmt: skip
    source = api.post(
        instances, 201, json={"kind": "source", "plugin": "fake", "name": "Synthetic Source"}
    )["id"]
    player = api.post(
        instances, 201, json={"kind": "player", "plugin": "fake", "name": "Synthetic Player"}
    )["id"]
    api.post(instances, 422, json={"kind": "source", "plugin": "fake"})
    spare = {"kind": "source", "plugin": "fake", "name": "Synthetic Spare"}
    api("DELETE", f"{instances}/{api.post(instances, 201, json=spare)['id']}", 204)
    api.get(instances)
    api.get(f"{instances}/{source}")
    api("PATCH", f"{instances}/{player}", json={"name": "Synthetic Speaker"})
    api.post(f"{instances}/{source}/health")
    api.post(f"{instances}/{player}/test-notification")
    api.get(f"{instances}/{player}/library-sources")
    api.get(f"{instances}/{source}/downloader")
    api.get(f"{instances}/{storage}/downloader", 409)
    api.get(f"{instances}/{MISSING}", 404)
    api.get("/plugins/music-assistant/found")

    new_library = {"name": "Synthetic Library", "storage_instance_id": storage}
    new_library["player_instance_ids"] = [player]
    library = api.post("/libraries", 201, json=new_library)["id"]
    api.get("/libraries")
    layout = api.get(f"/libraries/{library}")["path_layout"]
    api("PATCH", f"/libraries/{library}", json={"genre": "Synthetic Genre"})
    api.post("/libraries/layout-preview", json={"path_layout": layout})
    api.get(f"/libraries/{library}/check-schedule")
    api("PUT", f"/libraries/{library}/check-schedule", json={"preset": "daily", "enabled": False})

    url = f"https://fake.invalid/item/{CLOSING}"
    api.post("/ingest/recognise", json={"url": url})
    previews = f"/libraries/{library}/ingest/previews"
    preview = api.post(previews, 202, json={"url": url})["id"]
    finished = ("succeeded", "failed", "cancelled")
    api.until(f"{previews}/{preview}", lambda body: body["job"]["status"] in finished)
    added = api.post(f"{previews}/{preview}/confirm")
    performance = added["performances"][0]["performance_id"]
    one = f"/performances/{performance}"
    detail = api.until(one, lambda body: body["state"] in ("published", "needs_attention"))
    assert detail["state"] == "published", detail
    api.get("/performances")
    api.get("/performances", 422, params={"limit": 0})
    api.get(f"/performances/{MISSING}", 404)
    api("PATCH", one, json={"title": "Synthetic Closing Set, Edited"})
    drafts = f"/libraries/{library}/ingest/tracklists"
    sheet = {"content": base64.b64encode(CUE_SHEET).decode(), "filename": "synthetic.cue"}
    api.post(f"{drafts}/preview", json=sheet)
    api.post(drafts, 202, json=sheet)
    tracklists = api.until(f"{one}/tracklists", lambda body: body["tracklists"])["tracklists"]
    tracklist = api.get(f"{one}/tracklists/{tracklists[0]['id']}")
    api.post(f"{one}/tracklists/{tracklists[0]['id']}/activate")
    rows = [{"from_position": row["position"]} for row in tracklist["content"]["rows"]]
    api.post(f"{one}/tracklists/{tracklists[0]['id']}/edits/preview", json={"rows": rows})
    api.get(f"{one}/artwork")
    api.post(f"{one}/republish", 202)
    api.post(f"{one}/check", 202)
    api.post(f"/libraries/{library}/check", 202)
    jobs = api.get("/jobs")["items"]
    api.get(f"/jobs/{jobs[0]['id']}")
    api.get(f"/jobs/{jobs[0]['id']}/log")
    api.get(f"/jobs/{MISSING}", 404)

    api.post("/subscriptions/schedule-check", json={"preset": "hourly"})
    playlist = api.post(
        previews, 202, json={"url": "https://fake.invalid/playlist/synthetic-playlist"}
    )["id"]
    api.until(f"{previews}/{playlist}", lambda body: body["job"]["status"] in finished)
    choice = {"schedule": {"preset": "hourly"}, "backfill": "new"}
    api.post(f"{previews}/{playlist}/subscription-estimate", json=choice)
    subscription = api.post(f"{previews}/{playlist}/subscribe", 201, json=choice)["id"]
    api.post(f"{previews}/{playlist}/subscribe", 409, json=choice)
    api.get("/subscriptions")
    api.get(f"/subscriptions/{subscription}")
    api.post(f"/subscriptions/{subscription}/pause")
    api.post(f"/subscriptions/{subscription}/resume")
    api.post(f"/subscriptions/{subscription}/run", 202)
    api("DELETE", f"/subscriptions/{subscription}", 204)

    import_root = api.get("/ingest/import-roots")["roots"][0]["path"]
    api.post(f"/libraries/{library}/ingest/imports/scan", json={"root": import_root})
    api.get("/settings")
    api.get("/bookmarklet", params={"origin": "http://localhost"})
    api.get("/system/diagnostics")
    api.get("/audit-log")
    trash = api("DELETE", one, 202)["job"]["id"]
    api.until(f"/jobs/{trash}", lambda body: body["status"] in finished)
    api.post(f"{one}/restore", 202)


@pytest.mark.ffmpeg
def test_real_responses_match_the_published_schema(app: FastAPI, tmp_path: Path):
    doc = app.openapi()
    with TestClient(app, base_url="http://localhost") as client:
        api = Recorder(client, doc)
        session(api, app, tmp_path)
    assert not api.problems, "\n".join(api.problems)
    wanted = json_gets(doc)
    assert set(NOT_REACHED) <= {path for _, path in wanted}, "NOT_REACHED names no such GET"
    missed = {path for _, path in wanted - api.succeeded} - set(NOT_REACHED)
    assert not missed, f"GET operations no response reached: {sorted(missed)}"
    assert not set(NOT_REACHED) & {path for _, path in api.succeeded}, (
        "reached: drop it from NOT_REACHED"
    )
