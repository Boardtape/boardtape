# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Cursor paging (API-4): the query parameters, the cursor, and keyset queries.

The keyset tests use a throwaway table in an in-memory SQLite database, not the
application's schema, so they do not move with it.
"""

import base64
import datetime as dt
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from at_head import at_head
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import Date, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.errors import ErrorResponse
from boardtape.api.paging import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    InvalidCursor,
    Page,
    PageParams,
    PageQuery,
    Sort,
    decode_cursor,
    encode_cursor,
    fetch_page,
)
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db.types import UTCDateTime

T0 = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


class Base(DeclarativeBase):
    pass


class Row(Base):
    __tablename__ = "rows"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime())
    day: Mapped[dt.date | None] = mapped_column(Date)


def day(i: int) -> dt.date | None:
    """Every fifth row has none; the others repeat."""
    return None if i % 5 == 0 else dt.date(2026, 1, 1) + dt.timedelta(days=i % 7)


# Names repeat so the sort needs its id tie-breaker; times and days repeat too.
ROWS = [
    Row(id=i, name=f"set-{i % 4}", created_at=T0 + dt.timedelta(hours=i // 3), day=day(i))
    for i in range(1, 24)
]


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        s.add_all([Row(id=r.id, name=r.name, created_at=r.created_at, day=r.day) for r in ROWS])
        await s.commit()
        yield s
    await engine.dispose()


async def all_pages(session: AsyncSession, sort: list[Sort], limit: int) -> list[list[int]]:
    pages: list[list[int]] = []
    cursor: str | None = None
    while True:
        rows, cursor = await fetch_page(session, select(Row), sort, PageParams(limit, cursor))
        pages.append([r.id for r in rows])
        if cursor is None:
            return pages
        assert len(pages) < 100, "paging does not end"


def expected(sort: list[Sort]) -> list[int]:
    """The ids in ``sort``'s order, computed in Python: nulls last in either direction."""
    ordered = list(ROWS)
    for s in reversed(sort):  # stable sorts, least significant key first
        present = [r for r in ordered if getattr(r, s.key) is not None]
        absent = [r for r in ordered if getattr(r, s.key) is None]
        present.sort(key=lambda r, s=s: getattr(r, s.key), reverse=s.descending)
        ordered = present + absent
    return [r.id for r in ordered]


SORTS = {
    "id": [Sort(Row.id)],
    "id desc": [Sort(Row.id, descending=True)],
    "name, id": [Sort(Row.name), Sort(Row.id)],
    "name desc, id": [Sort(Row.name, descending=True), Sort(Row.id)],
    "created_at desc, id desc": [Sort(Row.created_at, descending=True), Sort(Row.id, True)],
    # A nullable column, its nulls last either way, as the Archive's date performed.
    "day desc, created_at desc, id desc": [
        Sort(Row.day, descending=True, nullable=True),
        Sort(Row.created_at, descending=True),
        Sort(Row.id, descending=True),
    ],
    "day, id": [Sort(Row.day, nullable=True), Sort(Row.id)],
}


@pytest.mark.parametrize("name", SORTS)
@pytest.mark.parametrize("limit", [1, 5, 23, 50])
async def test_pages_cover_every_row_once_in_order(session: AsyncSession, name: str, limit: int):
    sort = SORTS[name]
    pages = await all_pages(session, sort, limit)
    assert [i for page in pages for i in page] == expected(sort)
    assert all(len(page) == limit for page in pages[:-1])
    assert 1 <= len(pages[-1]) <= limit


async def test_an_exact_last_page_has_no_next_cursor(session: AsyncSession):
    rows, cursor = await fetch_page(session, select(Row), SORTS["id"], PageParams(limit=23))
    assert len(rows) == 23 and cursor is None


async def test_rows_added_while_paging_do_not_shift_the_pages(session: AsyncSession):
    sort = SORTS["id desc"]
    first, cursor = await fetch_page(session, select(Row), sort, PageParams(limit=5))
    session.add(Row(id=100, name="set-new", created_at=T0))
    await session.commit()
    second, _ = await fetch_page(session, select(Row), sort, PageParams(limit=5, cursor=cursor))
    assert [r.id for r in first] == [23, 22, 21, 20, 19]
    assert [r.id for r in second] == [18, 17, 16, 15, 14]


async def test_the_query_keeps_its_own_filter(session: AsyncSession):
    query = select(Row).where(Row.name == "set-1")
    rows, cursor = await fetch_page(session, query, SORTS["id"], PageParams(limit=2))
    rest, _ = await fetch_page(session, query, SORTS["id"], PageParams(limit=10, cursor=cursor))
    assert [r.id for r in rows] == [1, 5] and [r.id for r in rest] == [9, 13, 17, 21]


async def test_a_page_can_end_inside_the_nulls(session: AsyncSession):
    """The cursor then holds the null, and the next page goes on among the nulls."""
    sort = SORTS["day desc, created_at desc, id desc"]
    order = expected(sort)
    undated = [i for i in order if day(i) is None]
    assert order[-len(undated) :] == undated  # the nulls are last
    first, cursor = await fetch_page(session, select(Row), sort, PageParams(len(order) - 2))
    assert first[-1].day is None and cursor is not None
    assert decode_cursor(cursor, ["day", "created_at", "id"])[0] is None
    rest, end = await fetch_page(session, select(Row), sort, PageParams(10, cursor))
    assert [r.id for r in rest] == undated[-2:] and end is None


async def test_a_null_in_a_cursor_is_refused_for_a_column_that_is_never_null(
    session: AsyncSession,
):
    cursor = encode_cursor(["id"], [None])
    with pytest.raises(InvalidCursor):
        await fetch_page(session, select(Row), SORTS["id"], PageParams(limit=2, cursor=cursor))


async def test_a_cursor_for_another_sort_is_refused(session: AsyncSession):
    _, cursor = await fetch_page(session, select(Row), SORTS["name, id"], PageParams(limit=2))
    assert cursor is not None
    with pytest.raises(InvalidCursor):
        await fetch_page(session, select(Row), SORTS["id"], PageParams(limit=2, cursor=cursor))


# ---- Cursors ---------------------------------------------------------------------


def test_cursors_round_trip():
    values = (7, "set-é", T0 + dt.timedelta(microseconds=5), dt.date(2026, 2, 3), None)
    keys = ["id", "name", "created_at", "day", "other_day"]
    cursor = encode_cursor(keys, values)
    assert cursor.isascii() and "=" not in cursor and "/" not in cursor and "+" not in cursor
    decoded = decode_cursor(cursor, keys)
    assert decoded == values
    # A date stays a date, not a datetime.
    assert type(decoded[3]) is dt.date


def raw(payload: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "not base64!",
        "é",
        base64.urlsafe_b64encode(b"\xff\xfe").decode(),
        raw([1, 2]),
        raw({"k": ["id"], "v": []}),
        raw({"k": ["id"], "v": [["i", True]]}),
        raw({"k": ["id"], "v": [["i", "7"]]}),
        raw({"k": ["id"], "v": [["x", 7]]}),
        raw({"k": ["id"], "v": [["d", "2026-01-01T00:00:00"]]}),  # no zone
        raw({"k": ["id"], "v": [["d", "yesterday"]]}),
        raw({"k": ["id"], "v": [["D", "yesterday"]]}),
        raw({"k": ["id"], "v": [["D", 20260101]]}),
        raw({"k": ["id"], "v": [["n", None]]}),
        raw({"k": ["name"], "v": [["s", "a"]]}),
        "A" * 2000,
        raw({"k": ["id"], "v": [["i", 1]]}) + "%%",
        raw({"k": ["id"], "v": [["i", 1]]}).replace("J", "+"),
        raw({"k": ["id"], "v": [["i", 1]], "extra": 1}),
    ],
)
def test_malformed_cursors_are_refused(cursor: str):
    with pytest.raises(InvalidCursor) as caught:
        decode_cursor(cursor, ["id"])
    error = caught.value
    assert (error.status_code, error.code) == (422, "request.invalid")
    assert [(f.location, f.field) for f in error.fields] == [("query", "cursor")]


@pytest.mark.parametrize("value", [True, 1.5, dt.datetime(2026, 1, 1)])
def test_sort_keys_must_be_ints_strings_dates_or_aware_datetimes(value):
    with pytest.raises((TypeError, ValueError)):
        encode_cursor(["k"], [value])


# ---- The route side --------------------------------------------------------------


class Item(BaseModel):
    n: int


@pytest.fixture(autouse=True)
def no_bundled_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")


def client(tmp_path: Path) -> TestClient:
    db = tmp_path / "data" / "boardtape.db"
    settings = Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}")
    )
    at_head(settings)
    app: FastAPI = create_app(settings)

    @app.get("/api/v1/test-items", operation_id="test_items")
    async def items(page: PageQuery) -> Page[Item]:
        start = decode_cursor(page.cursor, ["n"])[0] if page.cursor else 0
        assert isinstance(start, int)
        got = [Item(n=n) for n in range(start + 1, min(start + page.limit, 30) + 1)]
        more = bool(got) and got[-1].n < 30
        return Page(items=got, next_cursor=encode_cursor(["n"], [got[-1].n]) if more else None)

    return TestClient(app, base_url="http://localhost", raise_server_exceptions=False)


def test_a_list_route_pages_with_limit_and_cursor(tmp_path: Path):
    with client(tmp_path) as c:
        first = c.get("/api/v1/test-items").json()
        assert len(first["items"]) == min(DEFAULT_PAGE_SIZE, 30) and first["next_cursor"] is None
        a = c.get("/api/v1/test-items", params={"limit": 20}).json()
        b = c.get("/api/v1/test-items", params={"limit": 20, "cursor": a["next_cursor"]}).json()
    assert [i["n"] for i in a["items"] + b["items"]] == list(range(1, 31))
    assert b["next_cursor"] is None


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"limit": 0}, "limit"),
        ({"limit": MAX_PAGE_SIZE + 1}, "limit"),
        ({"limit": "many"}, "limit"),
        ({"cursor": "x" * 1025}, "cursor"),
        ({"cursor": "not-a-cursor"}, "cursor"),
    ],
)
def test_bad_paging_parameters_name_the_field(tmp_path: Path, params: dict, field: str):
    with client(tmp_path) as c:
        r = c.get("/api/v1/test-items", params=params)
    assert r.status_code == 422, r.text
    body = ErrorResponse.model_validate_json(r.content, strict=True)
    assert body.code == "request.invalid"
    assert [(f.location, f.field) for f in body.fields] == [("query", field)]


def test_the_page_and_its_parameters_are_in_the_schema(tmp_path: Path):
    with client(tmp_path) as c:
        schema = c.get("/api/v1/openapi.json").json()
    op = schema["paths"]["/api/v1/test-items"]["get"]
    params = {p["name"]: p for p in op["parameters"]}
    assert params["limit"]["schema"]["maximum"] == MAX_PAGE_SIZE
    assert params["limit"]["schema"]["minimum"] == 1
    assert params["limit"]["schema"]["default"] == DEFAULT_PAGE_SIZE
    assert not params["cursor"]["required"]
    ref = op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    page = schema["components"]["schemas"][ref.rsplit("/", 1)[1]]
    assert set(page["required"]) == {"items", "next_cursor"}


# ---- Every list route pages, or is a named exception ------------------------------

# The lists API-4 returns whole, as PRD-0001 revision 19 names them (#360). Paths are
# as the server spells them; the PRD writes each path parameter as ``{id}``.
WHOLE_LISTS = frozenset(
    {
        "/api/v1/plugins",
        "/api/v1/settings",
        "/api/v1/performances/{performance_id}/tracklists",
        "/api/v1/plugins/instances/{instance_id}/library-sources",
        "/api/v1/plugins/instances/{instance_id}/downloader",
        "/api/v1/plugins/music-assistant/found",
    }
)


def _gets(schema: dict) -> dict[str, dict]:
    return {path: ops["get"] for path, ops in schema["paths"].items() if "get" in ops}


def _json_body(schema: dict, op: dict) -> dict | None:
    body = op["responses"].get("200", {}).get("content", {}).get("application/json")
    if body is None:
        return None
    found = body.get("schema", {})
    if "$ref" in found:
        found = schema["components"]["schemas"][found["$ref"].rsplit("/", 1)[1]]
    return found


def _is_list(schema: dict, op: dict) -> bool:
    """An operation named as a list, or whose response is, or holds, an array of items."""
    body = _json_body(schema, op)
    if body is None:
        return False
    holds_items = body.get("properties", {}).get("items", {}).get("type") == "array"
    return op["operationId"].endswith("_list") or body.get("type") == "array" or holds_items


def _pages(schema: dict, op: dict) -> bool:
    """It takes ``limit`` and ``cursor``, and its response is a ``Page``."""
    params = {p["name"] for p in op.get("parameters", []) if p["in"] == "query"}
    body = _json_body(schema, op) or {}
    return {"limit", "cursor"} <= params and {"items", "next_cursor"} <= set(
        body.get("required", [])
    )


def test_every_list_route_pages_or_is_one_api_4_returns_whole(tmp_path: Path):
    with client(tmp_path) as c:
        schema = c.get("/api/v1/openapi.json").json()
    gets = _gets(schema)
    lists = {path for path, op in gets.items() if _is_list(schema, op)}
    unpaged = {path for path in lists if not _pages(schema, gets[path])}
    assert unpaged <= WHOLE_LISTS, f"list routes that do not page: {sorted(unpaged - WHOLE_LISTS)}"
    # The exceptions are real routes, so a renamed one cannot hide here.
    assert not WHOLE_LISTS - lists, f"not list routes: {sorted(WHOLE_LISTS - lists)}"
    # And the test sees the paged ones, its own synthetic route among them.
    assert {"/api/v1/test-items", "/api/v1/performances", "/api/v1/jobs"} <= lists - unpaged
