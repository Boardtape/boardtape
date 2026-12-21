# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Cursor paging for list endpoints (API-4).

A list route takes ``PageQuery`` (``?limit=`` and ``?cursor=``) and answers
with a ``Page[Item]``: the items, and ``next_cursor``, the cursor for the page
after this one, or ``null`` on the last page. A client passes ``next_cursor``
back unchanged and never builds or reads one: it is opaque.

Paging is by keyset, not offset: the cursor holds the sort key of the last
item sent, and the next page starts after it, so rows added or removed while a
client pages through do not shift what it sees. The sort must be total: end it
with a unique column, normally ``id``. A column that may be null says so
(``Sort(..., nullable=True)``): its nulls come after every value, whichever
the direction, and the cursor holds the null. ``fetch_page`` does all of it
for an ORM query::

    @router.get("/libraries", operation_id="libraries_list")
    async def list_libraries(page: PageQuery, session: ...) -> Page[LibraryOut]:
        rows, next_cursor = await fetch_page(
            session, select(Library), [Sort(Library.name), Sort(Library.id)], page
        )
        return Page(items=[LibraryOut.from_row(r) for r in rows], next_cursor=next_cursor)

A cursor that is malformed, or was made for another sort, is a 422 naming the
``cursor`` field (``InvalidCursor``). A limit outside 1 to ``MAX_PAGE_SIZE``
is a 422 naming ``limit``.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, Select, and_, false, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from .errors import FieldError, ValidationFailed

__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "InvalidCursor",
    "Page",
    "PageParams",
    "PageQuery",
    "Sort",
    "decode_cursor",
    "encode_cursor",
    "fetch_page",
    "keyset_query",
    "next_cursor",
    "page_params",
]

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
#: Longer than any cursor this module makes; refused before decoding.
MAX_CURSOR_LENGTH = 1024

type CursorValue = int | str | dt.datetime | dt.date | None

#: Unpadded URL-safe base64: what ``encode_cursor`` makes, and all ``decode_cursor`` reads.
_CURSOR = re.compile(r"[A-Za-z0-9_-]*")


class Page[T](BaseModel):
    """One page of a list."""

    items: list[T]
    next_cursor: str | None = Field(
        description="Pass as ?cursor= for the next page; null on the last page. Opaque."
    )


@dataclass(frozen=True, slots=True)
class PageParams:
    limit: int = DEFAULT_PAGE_SIZE
    cursor: str | None = None


def page_params(
    limit: Annotated[
        int, Query(ge=1, le=MAX_PAGE_SIZE, description="How many items to return at most.")
    ] = DEFAULT_PAGE_SIZE,
    cursor: Annotated[
        str | None,
        Query(
            max_length=MAX_CURSOR_LENGTH,
            description="A previous page's next_cursor; leave out for the first page.",
        ),
    ] = None,
) -> PageParams:
    return PageParams(limit=limit, cursor=cursor)


#: A list route's paging parameters: ``page: PageQuery``.
PageQuery = Annotated[PageParams, Depends(page_params)]


class InvalidCursor(ValidationFailed):
    """A cursor this list did not make: malformed, edited, or from another sort."""

    default_message = "The cursor is not valid for this list."
    default_hint = "Start again from the first page, without a cursor."

    def __init__(self) -> None:
        super().__init__(
            fields=[
                FieldError(
                    location="query",
                    field="cursor",
                    message="Not a cursor this list made.",
                    code="cursor_invalid",
                )
            ]
        )


# ---- Cursors ---------------------------------------------------------------------


def _encode_value(value: CursorValue) -> list[Any]:
    if value is None:  # only a nullable column's (Sort.nullable)
        return ["n"]
    # bool is an int; a sort key that is a bool is not worth supporting.
    if isinstance(value, bool) or not isinstance(value, int | str | dt.date):
        raise TypeError(
            f"a sort key must be an int, a str, a datetime or a date, not {type(value)}"
        )
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            raise ValueError("a datetime sort key must be aware (UTCDateTime is)")
        return ["d", value.isoformat()]
    if isinstance(value, dt.date):
        return ["D", value.isoformat()]
    return ["i" if isinstance(value, int) else "s", value]


def _decode_value(item: Any) -> CursorValue:
    match item:
        case ["i", int() as value] if not isinstance(value, bool):
            return value
        case ["s", str() as value]:
            return value
        case ["d", str() as text]:
            value = dt.datetime.fromisoformat(text)
            if value.tzinfo is None:
                raise ValueError
            return value
        case ["D", str() as text]:
            return dt.date.fromisoformat(text)
        case ["n"]:
            return None
        case _:
            raise ValueError


def encode_cursor(keys: Sequence[str], values: Sequence[CursorValue]) -> str:
    """An opaque cursor for the position after ``values``, in the sort named by ``keys``."""
    if len(keys) != len(values):
        raise ValueError("one value per sort key")
    payload = {"k": list(keys), "v": [_encode_value(v) for v in values]}
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_cursor(cursor: str, keys: Sequence[str]) -> tuple[CursorValue, ...]:
    """The sort key values ``cursor`` holds; ``InvalidCursor`` unless it was made for ``keys``."""
    try:
        if len(cursor) > MAX_CURSOR_LENGTH or not _CURSOR.fullmatch(cursor):
            raise ValueError
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        payload = json.loads(raw)
        if not isinstance(payload, dict) or set(payload) != {"k", "v"}:
            raise ValueError
        if payload["k"] != list(keys):
            raise ValueError
        values = payload["v"]
        if not isinstance(values, list) or len(values) != len(keys):
            raise ValueError
        return tuple(_decode_value(v) for v in values)
    except (ValueError, binascii.Error, UnicodeDecodeError, RecursionError):
        raise InvalidCursor() from None


# ---- Keyset queries --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Sort:
    """One column of a list's sort, ascending unless ``descending``.

    A column that may hold nulls must say so with ``nullable``: its nulls sort
    after every value, in either direction. Any other column must never be
    null, and a cursor that holds a null for it is refused.
    """

    column: InstrumentedAttribute[Any]
    descending: bool = False
    nullable: bool = False

    @property
    def key(self) -> str:
        return self.column.key

    def order(self) -> ColumnElement[Any]:
        ordered = self.column.desc() if self.descending else self.column.asc()
        return ordered.nulls_last() if self.nullable else ordered

    def equal(self, value: CursorValue) -> ColumnElement[bool]:
        """The rows whose value is ``value``."""
        return self.column.is_(None) if value is None else self.column == value

    def after(self, value: CursorValue) -> ColumnElement[bool]:
        """The rows that sort after ``value``: past it in the direction, then the nulls."""
        if value is None:  # the nulls come last: nothing follows them in this column
            return false()
        past = self.column < value if self.descending else self.column > value
        return or_(past, self.column.is_(None)) if self.nullable else past


def keyset_query[S: Select[Any]](statement: S, sort: Sequence[Sort], params: PageParams) -> S:
    """``statement`` ordered by ``sort``, from after ``params.cursor``, one row past the limit.

    The extra row says whether there is a next page. The condition is spelt out
    (``a > x OR (a = x AND b > y)``) rather than a row-value comparison, so the
    columns may sort in different directions, and a nullable column's nulls
    may come last.
    """
    if not sort:
        raise ValueError("a keyset sort needs at least one column")
    keys = [s.key for s in sort]
    if params.cursor is not None:
        values = decode_cursor(params.cursor, keys)
        if any(v is None and not s.nullable for s, v in zip(sort, values, strict=True)):
            raise InvalidCursor()
        branches = []
        for i, s in enumerate(sort):
            equal = [sort[j].equal(values[j]) for j in range(i)]
            branches.append(and_(*equal, s.after(values[i])))
        statement = statement.where(or_(*branches))
    return statement.order_by(*(s.order() for s in sort)).limit(params.limit + 1)


def next_cursor[R](rows: Sequence[R], sort: Sequence[Sort], params: PageParams) -> str | None:
    """The cursor after the page's last row, or None when ``rows`` holds no more than a page.

    ``rows`` are the results of ``keyset_query``: up to ``params.limit + 1`` of them.
    """
    if len(rows) <= params.limit:
        return None
    last = rows[params.limit - 1]
    return encode_cursor([s.key for s in sort], [getattr(last, s.key) for s in sort])


async def fetch_page[R](
    session: AsyncSession, statement: Select[R], sort: Sequence[Sort], params: PageParams
) -> tuple[list[R], str | None]:
    """One page of an ORM query's rows, and the cursor for the next page (None on the last)."""
    result = await session.scalars(keyset_query(statement, sort, params))
    rows = list(result)
    return rows[: params.limit], next_cursor(rows, sort, params)
