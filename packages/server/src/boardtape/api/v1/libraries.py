# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The library routes (LIB-1 to LIB-5, PUB-6).

- ``GET /api/v1/libraries``: the libraries, paged, by id. More than one may
  exist (LIB-4).
- ``POST /api/v1/libraries``: create one on a storage plugin instance
  (``storage_instance_id``), with a name, a path layout and a genre, each
  with its default when left out, and zero or more player targets (LIB-1).
  Before anything is saved, the storage instance must be ready and not hold
  another library, and its driver writes its library marker
  (``create_marker``, LIB-3, PUB-8, ADR-0027). A driver refuses a root that
  does not exist (``storage.not_a_library``) or already holds another
  library's marker (``storage.other_library``), and whatever else stops it
  writing there; the error carries the driver's code and hint. Nothing is
  saved then. The local driver's refusal names the folder; inside Home
  Assistant (app mode), one for want of permission says which folder the app
  lets Boardtape write (ADR-0030 decision 4).
- ``GET /api/v1/libraries/{library_id}``: one library.
- ``PATCH /api/v1/libraries/{library_id}``: rename it (LIB-5), or change its
  layout, genre or player targets. Its storage instance cannot change
  (LIB-5). A new layout applies to what is published from then on: nothing
  already published moves (PUB-12).
- ``POST /api/v1/libraries/{library_id}/relayout``: move what is already
  published to the paths the library's layout now gives, and tell its players
  the old and the new paths (PUB-12). It queues the library's
  ``library.relayout`` job and answers ``202`` with it; asking again while it
  is queued answers with the same job. ``boardtape.pipeline.relayout``
  describes the job.
- ``POST /api/v1/libraries/layout-preview``: the paths a layout gives a
  sample performance, before it is saved (PUB-6), with the documented
  fields. ``boardtape.pipeline.layout`` describes layouts.

A layout that cannot be used is ``422 library.layout_invalid`` on the
``path_layout`` field, with a message that says why.

**Authorization.** Listing, creating and previewing are instance-wide; reading
and changing a library are actions on that library (ADR-0003).
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

import datetime as dt
from typing import Annotated, NoReturn, cast

from fastapi import APIRouter, Path, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import PluginError, StorageDriver, clean_text

from ...auth import audit
from ...auth.authorize import (
    LIBRARIES_CREATE,
    LIBRARIES_LIST,
    LIBRARIES_PREVIEW_LAYOUT,
    LIBRARIES_READ,
    LIBRARIES_RELAYOUT,
    LIBRARIES_UPDATE,
    Actor,
)
from ...config import Settings
from ...db.models import Library, PlayerTarget, PluginInstance, PluginKind, utcnow
from ...errors import BoardtapeError
from ...jobs.redact import redact
from ...pipeline.layout import (
    DEFAULT_LAYOUT,
    FIELDS,
    SAMPLE,
    LayoutFields,
    LayoutInvalid,
    parse_layout,
    preview_layout,
)
from ...pipeline.relayout import request_relayout
from ...renditions import DEFAULT_GENRE
from ..deps import DbSession, library_in_path, require
from ..errors import Conflict, FieldError, NotFound, ValidationFailed
from ..job_deps import JobBackendDep
from ..paging import Page, PageQuery, Sort, fetch_page
from .events import JobSummary
from .plugins import PluginInstancesDep

__all__ = [
    "LayoutField",
    "LayoutPreview",
    "LayoutPreviewRequest",
    "LibraryCreate",
    "LibraryOut",
    "LibraryUpdate",
    "SamplePerformance",
    "StorageRef",
    "router",
]

router = APIRouter(prefix="/libraries", tags=["libraries"])

LibraryId = Annotated[int, Path(description="The library's id.")]


def _check_genre(value: str) -> str:
    cleaned = clean_text(value)
    if not cleaned:
        raise ValueError("must have a visible character")
    return cleaned


LibraryName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=255),
    Field(description="A name for people, unique among the libraries."),
]
Genre = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=255),
    AfterValidator(_check_genre),
    Field(description="The genre written to tags and CUE files (LIB-2)."),
]
PathLayout = Annotated[
    str,
    Field(
        max_length=1024,
        description="Where each performance's files go: a relative path ending in .m4a, with "
        "the fields {performer}, {title}, {date} and {source_id} (PUB-6).",
    ),
]
PlayerIds = Annotated[
    list[int],
    Field(description="The player plugin instances told of what this library publishes."),
]


# ------------------------------------------------------------------ the models


class StorageRef(BaseModel):
    """The storage plugin instance that holds a library."""

    id: int
    plugin: str
    name: str


class LibraryOut(BaseModel):
    """A library and its settings (LIB-1)."""

    id: int
    name: str
    storage: StorageRef
    path_layout: str
    genre: str
    player_instance_ids: list[int]
    created_at: dt.datetime
    updated_at: dt.datetime


class LibraryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: LibraryName
    storage_instance_id: int = Field(
        description="The storage plugin instance that holds the library. One library each."
    )
    path_layout: PathLayout = DEFAULT_LAYOUT
    genre: Genre = DEFAULT_GENRE
    player_instance_ids: PlayerIds = Field(default_factory=list)


class LibraryUpdate(BaseModel):
    """What to change. A field left out keeps its value; the storage instance never changes."""

    model_config = ConfigDict(extra="forbid")

    name: LibraryName | None = None
    path_layout: PathLayout | None = None
    genre: Genre | None = None
    player_instance_ids: PlayerIds | None = None


class SamplePerformance(BaseModel):
    """The values a layout is previewed with. A field left out or null is absent."""

    model_config = ConfigDict(extra="forbid")

    performer: str | None = Field(default=None, max_length=1024)
    title: str | None = Field(default=None, max_length=1024)
    date: dt.date | None = None
    source_id: str | None = Field(default=None, max_length=1024)


class LayoutPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path_layout: PathLayout
    sample: SamplePerformance | None = Field(
        default=None, description="The performance to preview with; Boardtape's own when left out."
    )


class LayoutField(BaseModel):
    """A field a layout may use."""

    name: str
    absent: str = Field(description="What stands in for the field when it has no value.")


class LayoutPreview(BaseModel):
    """The paths a layout gives the sample performance, in the library (PUB-6)."""

    path_layout: str
    sample: SamplePerformance
    audio: str = Field(description="The audio file's path.")
    cue: str = Field(description="The CUE sidecar's path.")
    cover: str = Field(description="The cover image's path.")
    fields: list[LayoutField]


# ------------------------------------------------------------------ helpers


def _no_library(library_id: int) -> NotFound:
    return NotFound(f"There is no library {library_id}.")


def _name_taken(name: str) -> Conflict:
    return Conflict(
        f"There is already a library named {name!r}.",
        code="library.name_taken",
        hint="Choose another name.",
    )


def _storage_in_use(instance: PluginInstance) -> Conflict:
    return Conflict(
        f"The storage instance {instance.name!r} already holds a library.",
        code="library.storage_in_use",
        hint="Each library needs a storage instance of its own: create another one.",
    )


def _field_refused(field: str, message: str, code: str, problem: str) -> ValidationFailed:
    return ValidationFailed(
        message,
        code=code,
        fields=[FieldError(location="body", field=field, message=problem, code=code)],
    )


def _check_layout(template: str) -> str:
    try:
        parse_layout(template)
    except LayoutInvalid as exc:
        raise ValidationFailed(
            exc.message,
            code=exc.code,
            hint=exc.hint,
            fields=[
                FieldError(
                    location="body", field="path_layout", message=exc.message, code="invalid"
                )
            ],
        ) from None
    return template


async def _name_is_taken(db: AsyncSession, name: str, other_than: int | None = None) -> bool:
    statement = select(Library.id).where(Library.name == name)
    if other_than is not None:
        statement = statement.where(Library.id != other_than)
    return await db.scalar(statement) is not None


async def _check_players(db: AsyncSession, ids: list[int]) -> list[int]:
    """``ids`` without repeats, in order; 422 unless each is a player instance."""
    unique = list(dict.fromkeys(ids))
    if not unique:
        return unique
    found = set(
        (
            await db.scalars(
                select(PluginInstance.id).where(
                    PluginInstance.id.in_(unique), PluginInstance.kind == PluginKind.PLAYER
                )
            )
        ).all()
    )
    missing = [i for i in unique if i not in found]
    if missing:
        raise _field_refused(
            "player_instance_ids",
            f"There is no player instance {missing[0]}.",
            "library.player_unknown",
            "Each id must be a player plugin instance.",
        )
    return unique


async def _set_players(db: AsyncSession, library: Library, ids: list[int], actor: Actor) -> None:
    await db.execute(delete(PlayerTarget).where(PlayerTarget.library_id == library.id))
    for player_id in ids:
        db.add(
            PlayerTarget(
                library_id=library.id, player_instance_id=player_id, created_by=actor.user_id
            )
        )


async def _players_of(db: AsyncSession, library_ids: list[int]) -> dict[int, list[int]]:
    found: dict[int, list[int]] = {i: [] for i in library_ids}
    if library_ids:
        pairs = await db.execute(
            select(PlayerTarget.library_id, PlayerTarget.player_instance_id)
            .where(PlayerTarget.library_id.in_(library_ids))
            .order_by(PlayerTarget.id)
        )
        for library_id, player_id in pairs:
            found[library_id].append(player_id)
    return found


async def _outs(db: AsyncSession, rows: list[Library]) -> list[LibraryOut]:
    ids = [row.id for row in rows]
    players = await _players_of(db, ids)
    storage = {
        row.id: row
        for row in (
            await db.scalars(
                select(PluginInstance).where(
                    PluginInstance.id.in_({row.storage_instance_id for row in rows})
                )
            )
        ).all()
    }
    return [
        LibraryOut(
            id=row.id,
            name=row.name,
            storage=StorageRef(
                id=row.storage_instance_id,
                plugin=storage[row.storage_instance_id].plugin,
                name=storage[row.storage_instance_id].name,
            ),
            path_layout=row.path_layout,
            genre=row.genre,
            player_instance_ids=players[row.id],
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in rows
    ]


async def _library(db: AsyncSession, library_id: int) -> Library:
    row = await db.get(Library, library_id)
    if row is None:
        raise _no_library(library_id)
    return row


#: The one folder of Home Assistant's media folder that the app lets Boardtape
#: write (ADR-0030 decision 4); the web UI's ``HOME_ASSISTANT_LIBRARY_FOLDER``.
HOME_ASSISTANT_LIBRARY_FOLDER = "/media/boardtape"
#: In place of the local driver's "Check that the Boardtape user can write ..."
#: inside Home Assistant, where there is no user to change (issue 382).
APP_MODE_PERMISSION_HINT = (
    f"Inside Home Assistant, Boardtape can write only to {HOME_ASSISTANT_LIBRARY_FOLDER} "
    "in the media folder. Choose that folder, or a folder inside it."
)


def _plugin_refusal(
    exc: BaseException, instance: PluginInstance, *, app_mode: bool = False
) -> Conflict:
    """The storage driver could not take the library: its own code, message and hint.

    In app mode, the local driver's refusal for want of permission gets
    :data:`APP_MODE_PERMISSION_HINT` in place of its own hint, which is about a
    user the person cannot change there. Its code and message stay as they are.
    """
    if isinstance(exc, PluginError | BoardtapeError):
        code, message, hint = exc.code, redact(exc.message), redact(exc.hint) if exc.hint else None
    else:
        code, message, hint = "library.storage_refused", type(exc).__name__, None
    if app_mode and code == "local.io_error" and isinstance(exc.__cause__, PermissionError):
        hint = APP_MODE_PERMISSION_HINT
    return Conflict(
        f"The storage instance {instance.name!r} cannot hold the library: {message}",
        code=code,
        hint=hint or "Check the storage instance's settings and its health.",
    )


async def _commit(db: AsyncSession, name: str, storage: PluginInstance) -> None:
    try:
        await db.commit()
    except IntegrityError:  # another request took the name or the storage since the check
        await _taken_since(db, name, storage)


async def _taken_since(db: AsyncSession, name: str, storage: PluginInstance) -> NoReturn:
    """Refuse a library whose name or storage another request took since the checks."""
    await db.rollback()
    if await _name_is_taken(db, name):
        raise _name_taken(name) from None
    raise _storage_in_use(storage) from None


# ------------------------------------------------------------------ the routes


@router.get("", operation_id="libraries_list", dependencies=[require(LIBRARIES_LIST)])
async def list_libraries(db: DbSession, page: PageQuery) -> Page[LibraryOut]:
    """The libraries, by id (LIB-4)."""
    rows, next_cursor = await fetch_page(db, select(Library), [Sort(Library.id)], page)
    return Page(items=await _outs(db, list(rows)), next_cursor=next_cursor)


@router.post("", status_code=201, operation_id="libraries_create")
async def create_library(
    body: LibraryCreate,
    actor: Annotated[Actor, require(LIBRARIES_CREATE)],
    db: DbSession,
    instances: PluginInstancesDep,
    request: Request,
) -> LibraryOut:
    """Create a library on a storage instance, which first writes its marker (LIB-1, LIB-3)."""
    _check_layout(body.path_layout)
    storage = await db.get(PluginInstance, body.storage_instance_id)
    if storage is None or storage.kind != PluginKind.STORAGE:
        raise _field_refused(
            "storage_instance_id",
            f"There is no storage instance {body.storage_instance_id}.",
            "library.storage_unknown",
            "Must be a storage plugin instance.",
        )
    players = await _check_players(db, body.player_instance_ids)
    if await _name_is_taken(db, body.name):
        raise _name_taken(body.name)
    if await db.scalar(select(Library.id).where(Library.storage_instance_id == storage.id)):
        raise _storage_in_use(storage)
    # The driver writes its marker before anything is saved: a folder it refuses
    # leaves no library behind. Writing it again for the same instance is harmless,
    # so a retry after a failed commit succeeds.
    try:
        driver = cast(StorageDriver, await instances.get(db, storage))
    except Exception as exc:
        raise _plugin_refusal(exc, storage) from None
    # End the checks' transaction before the driver writes: it holds the write
    # lock on SQLite (api.deps). The unique indexes still refuse a name or a
    # storage instance another request took meanwhile (_commit).
    await db.commit()
    try:
        await driver.create_marker()
    except Exception as exc:
        settings: Settings = request.app.state.settings
        raise _plugin_refusal(exc, storage, app_mode=settings.home_assistant.enabled) from None
    row = Library(
        name=body.name,
        storage_instance_id=storage.id,
        path_layout=body.path_layout,
        genre=body.genre,
        created_by=actor.user_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError:
        await _taken_since(db, body.name, storage)
    await _set_players(db, row, players, actor)
    await audit.record(
        db,
        actor,
        LIBRARIES_CREATE,
        audit.Target("library", row.id, library_id=row.id),
        details={
            "name": row.name,
            "storage_instance_id": storage.id,
            "path_layout": row.path_layout,
            "genre": row.genre,
            "player_instance_ids": players,
        },
    )
    await _commit(db, body.name, storage)
    (out,) = await _outs(db, [row])
    return out


@router.post(
    "/layout-preview",
    operation_id="libraries_preview_layout",
    dependencies=[require(LIBRARIES_PREVIEW_LAYOUT)],
)
async def preview_library_layout(body: LayoutPreviewRequest) -> LayoutPreview:
    """The paths a layout gives a sample performance, before it is saved (PUB-6)."""
    _check_layout(body.path_layout)
    if body.sample is None:
        sample = SamplePerformance(
            performer=SAMPLE.performer,
            title=SAMPLE.title,
            date=SAMPLE.date,
            source_id=SAMPLE.source_id,
        )
    else:
        sample = body.sample
    keys = preview_layout(
        body.path_layout,
        LayoutFields(
            performer=sample.performer,
            title=sample.title,
            date=sample.date,
            source_id=sample.source_id,
        ),
    )
    return LayoutPreview(
        path_layout=body.path_layout,
        sample=sample,
        audio=keys["audio"],
        cue=keys["cue"],
        cover=keys["cover"],
        fields=[LayoutField(name=name, absent=absent) for name, absent in FIELDS.items()],
    )


@router.get(
    "/{library_id}",
    operation_id="libraries_get",
    dependencies=[require(LIBRARIES_READ, library_in_path)],
)
async def get_library(library_id: LibraryId, db: DbSession) -> LibraryOut:
    """One library."""
    (out,) = await _outs(db, [await _library(db, library_id)])
    return out


@router.patch("/{library_id}", operation_id="libraries_update")
async def update_library(
    library_id: LibraryId,
    body: LibraryUpdate,
    actor: Annotated[Actor, require(LIBRARIES_UPDATE, library_in_path)],
    db: DbSession,
) -> LibraryOut:
    """Rename a library, or change its layout, genre or player targets (LIB-2, LIB-5, PUB-6).

    A new layout applies to what is published from then on (PUB-12).
    """
    row = await _library(db, library_id)
    if body.path_layout is not None:
        _check_layout(body.path_layout)
    players = (
        await _check_players(db, body.player_instance_ids)
        if body.player_instance_ids is not None
        else None
    )
    changed: dict[str, object] = {}
    if body.name is not None and body.name != row.name:
        if await _name_is_taken(db, body.name, other_than=row.id):
            raise _name_taken(body.name)
        changed["name"] = row.name = body.name
    if body.path_layout is not None and body.path_layout != row.path_layout:
        changed["path_layout"] = row.path_layout = body.path_layout
    if body.genre is not None and body.genre != row.genre:
        changed["genre"] = row.genre = body.genre
    if players is not None and players != (await _players_of(db, [row.id]))[row.id]:
        await _set_players(db, row, players, actor)
        changed["player_instance_ids"] = players
    if changed:
        row.updated_at = utcnow()
        await audit.record(
            db,
            actor,
            LIBRARIES_UPDATE,
            audit.Target("library", row.id, library_id=row.id),
            details=changed,
        )
    storage = await db.get(PluginInstance, row.storage_instance_id)
    assert storage is not None  # libraries.storage_instance_id is RESTRICT
    await _commit(db, row.name, storage)
    (out,) = await _outs(db, [row])
    return out


@router.post("/{library_id}/relayout", status_code=202, operation_id="libraries_relayout")
async def relayout_library(
    library_id: LibraryId,
    actor: Annotated[Actor, require(LIBRARIES_RELAYOUT, library_in_path)],
    db: DbSession,
    backend: JobBackendDep,
) -> JobSummary:
    """Move the library's published files to the paths its layout now gives (PUB-12).

    Queues the library's move, or finds the one already queued, and answers
    with it. The job tells the library's players the old and the new paths.
    """
    await _library(db, library_id)
    await audit.record(
        db,
        actor,
        LIBRARIES_RELAYOUT,
        audit.Target("library", library_id, library_id=library_id),
    )
    await db.commit()  # the backend queues on a connection of its own
    job = await request_relayout(backend, library_id=library_id, created_by=actor.user_id)
    return JobSummary.of(job)
