# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A performance's tracklists: storage, the active one, the operator's choice, the import job.

**Storage** (SET-1). Each tracklist is a ``tracklists`` row: one per provider
and import, with the SDK's ``SetlistCandidate`` as validated, its row count
and whether its rows are timed. ``store_tracklists`` adds a performance's new
tracklists. A tracklist the performance already holds, from the same
provider and origin with the same content, is not added again: an import
that runs twice, after a restart or a retry, or the same document sent
twice, gives the same tracklist (PIPE-5, ING-12). When the content was
captured (``extracted_at``) is not part of that comparison, since an
importer may stamp each run with the time.

**The active tracklist** (SET-2, PD-6). Exactly one of a performance's
tracklists is active while it has any (``uq_tracklists_active`` allows at
most one). Until the operator chooses one, it is chosen by origin, in
SET-2's order: one the operator imported or edited (``import``, ``edit``),
then the source's chapters, then timestamps in its description; among those
of the same rank, the newest. Once the operator has chosen or edited one
(``performances.tracklist_chosen``), that one stays active whatever is
imported later, and a retry changes nothing (PD-6). ``settle_active``
applies the rule; ``choose_tracklist`` records the operator's choice. Both,
through ``store_tracklists`` and ``choose_tracklist``, then credit the active
tracklist's performer when the operator has not set one
(``boardtape.pipeline.performer``, PUB-5), and a performer that changes is a
change to republish, as a new active tracklist is.

**Fewer chapters** (SET-2, revision 21). An import that would replace the
active tracklist, by that order, but would give fewer chapters is asked about
on the Add screen first (``boardtape.api.v1.ingest_tracklists``);
``replaced_active`` says which active tracklist an import would replace. The
operator's answer travels with the import (``ImportRequest.fewer_chapters``):
``keep_active`` stores the import and leaves the active tracklist as it is,
``use_import`` makes the import active. Either answer is the operator's
choice, so it stays active until they change it (PD-6). Keeping the active
tracklist changes nothing that is published, so it queues no republish.

**The import job** (``tracklist.import``). It runs a setlist importer on what
was handed in (``ImportRequest``), finds the performance its tracklist is for,
stores what it found and, when that changes the active tracklist, requests a
republish (``boardtape.pipeline.republish``). Work package 5.6's submission
queues it, with ``import_spec``.

- *The importer.* An instance the request names, or the plugin it names, or
  else the first setlist importer that accepts what was handed in. A plugin
  is run through an enabled instance of it when there is one. A built-in
  importer whose every setting has a default runs without one, since a fresh
  install has none (``PluginInstances.without_instance``); a third-party
  importer needs an instance. No transaction is open while it runs (rule 12
  of the implementation plan).
- *The performance* (ING-9, PD-5). The one the operator picked, else the
  recording at the address they entered, else the recording the tracklist
  names (``SetlistCandidate.recording``), looked up in the library. A
  recording not yet in the library is added through ``add_item``, as
  ``Pipeline.add_item`` does, which queues its ingest. When none of these
  gives a performance, the job fails with ``tracklist.no_performance``, and
  the operator picks one or enters its address.
- *The source's own tracklists* (SET-2, SET-3). Once the ingest, and again
  once the download, has stored a recording's metadata,
  ``import_source_tracklists`` hands it to the ``youtube`` setlist provider
  (``boardtape.builtin.setlist_youtube``), which reads the recording's
  chapters and the timestamps in its description from it, with no request.
  Only a recording from a source in ``SOURCE_TRACKLIST_SOURCES``, the YouTube
  source, is read: SET-3 asks for YouTube's, and a tracklist from another
  source would name YouTube as its provider. Reading the same metadata again
  stores nothing new. It is run twice, once with the description taken out
  of the metadata and once with the chapters taken out, so each tracklist's
  origin is the part it was read from: ``source_chapters`` or
  ``source_description``. Both are stored; SET-2's order makes the chapters
  active. A provider that fails, or finds nothing, leaves the performance
  without them and the download done, with a warning on its job when it
  failed.
- *A recording that has not arrived yet* (PD-5). The tracklist is stored at
  once, and its publication waits on the recording's download with the rest
  of the chain: the plan, queued behind the download, reads the active
  tracklist when it runs, so the republish folds into the chain. The
  tracklist is not held back in a job of its own that waits on the download,
  because cancelling the download would cancel such a job with it, and the
  tracklist would be lost.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, cast

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import (
    EmptyImportError,
    ImportPayload,
    JobContext,
    PluginError,
    SetlistCandidate,
    SetlistCapability,
    SetlistImporter,
    SourceKind,
    SourceMetadata,
    SourcePlugin,
    SourceRef,
    load_stored,
)

from ..db.models import (
    Performance,
    PerformanceState,
    PluginInstance,
    PluginKind,
    Recording,
    Tracklist,
    TracklistOrigin,
)
from ..jobs.backend import JobRecord, JobSpec
from .core import Services, write_session
from .errors import TracklistImporterMissing, TracklistTargetMissing
from .ingest import add_item
from .performer import settle_performer
from .republish import request_republish

__all__ = [
    "IMPORT",
    "KEEP_ACTIVE",
    "ORIGIN_RANK",
    "SOURCE_PROVIDER",
    "SOURCE_TRACKLIST_SKIPPED",
    "SOURCE_TRACKLIST_SOURCES",
    "USE_IMPORT",
    "FewerChaptersChoice",
    "ImportRequest",
    "Stored",
    "Target",
    "choose_tracklist",
    "find_importer",
    "import_source_tracklists",
    "import_spec",
    "pick_active",
    "replaced_active",
    "resolve_target",
    "run_import",
    "settle_active",
    "store_tracklists",
    "stored_timed_rows",
    "timed_rows",
]

log = logging.getLogger(__name__)


def timed_rows(candidate: SetlistCandidate) -> int:
    """How many of ``candidate``'s rows have a time (SET-1, #450)."""
    return len({t.position for t in candidate.times if t.start_ms is not None})


def stored_timed_rows(candidate: Mapping[str, Any]) -> int:
    """:func:`timed_rows` of a stored tracklist's ``candidate``, read as it was stored."""
    times = candidate.get("times")
    if not isinstance(times, list):
        return 0
    return len(
        {
            t.get("position")
            for t in times
            if isinstance(t, Mapping) and t.get("start_ms") is not None
        }
    )


#: The import job's kind.
IMPORT: Final = "tracklist.import"

#: The operator's answer when an import gives fewer chapters (SET-2): keep the active one...
KEEP_ACTIVE: Final = "keep_active"
#: ...or make the import active.
USE_IMPORT: Final = "use_import"
FewerChaptersChoice = Literal["keep_active", "use_import"]

#: The setlist provider that reads a recording's own chapters and description (SET-3).
SOURCE_PROVIDER: Final = "youtube"
#: The sources whose recordings' metadata that provider reads.
SOURCE_TRACKLIST_SOURCES: frozenset[str] = frozenset({"youtube"})
#: A warning's code, when that provider failed on a recording's metadata.
SOURCE_TRACKLIST_SKIPPED: Final = "tracklist.source_skipped"

#: SET-2's order: a lower rank is preferred. An origin not listed comes last.
ORIGIN_RANK: Final[Mapping[str, int]] = {
    TracklistOrigin.IMPORT: 0,
    TracklistOrigin.EDIT: 0,
    TracklistOrigin.SOURCE_CHAPTERS: 1,
    TracklistOrigin.SOURCE_DESCRIPTION: 2,
}


# ---------------------------------------------------------------- the active tracklist


def pick_active(tracklists: Iterable[Tracklist]) -> Tracklist | None:
    """The tracklist SET-2's order makes active: the best origin, then the newest."""
    return min(
        tracklists,
        key=lambda t: (ORIGIN_RANK.get(t.origin, len(ORIGIN_RANK)), -t.id),
        default=None,
    )


async def _locked(db: AsyncSession, performance_id: int) -> Performance | None:
    """The performance, its row locked for this transaction on PostgreSQL."""
    return await db.scalar(
        select(Performance).where(Performance.id == performance_id).with_for_update()
    )


async def _tracklists(db: AsyncSession, performance_id: int) -> list[Tracklist]:
    return list(
        await db.scalars(
            select(Tracklist)
            .where(Tracklist.performance_id == performance_id)
            .order_by(Tracklist.id)
        )
    )


async def _activate(db: AsyncSession, tracklists: Sequence[Tracklist], active: Tracklist) -> None:
    for tracklist in tracklists:
        if tracklist.is_active and tracklist is not active:
            tracklist.is_active = False
    await db.flush()  # one active at a time: clear the old one before setting the new
    active.is_active = True
    await db.flush()


async def settle_active(
    db: AsyncSession, performance: Performance
) -> tuple[Tracklist | None, bool]:
    """Make the tracklist SET-2 calls for active; the active one, and whether it changed.

    An operator's choice is kept (PD-6). Runs in the caller's transaction,
    which should hold the performance's row (``_locked``).
    """
    tracklists = await _tracklists(db, performance.id)
    current = next((t for t in tracklists if t.is_active), None)
    if performance.tracklist_chosen and current is not None:
        return current, False
    active = pick_active(tracklists)
    if active is None or active is current:
        return current, False
    await _activate(db, tracklists, active)
    return active, True


async def choose_tracklist(db: AsyncSession, performance_id: int, tracklist_id: int) -> bool | None:
    """Make ``tracklist_id`` the performance's active tracklist, as the operator's choice.

    Returns whether what is published changed: the active tracklist, or the
    performer it credits (``settle_performer``, PUB-5); ``None`` when the
    performance has no such tracklist. From then on it stays active until the
    operator chooses another (PD-6). The caller commits, then republishes if
    it changed.
    """
    performance = await _locked(db, performance_id)
    if performance is None:
        return None
    tracklists = await _tracklists(db, performance_id)
    chosen = next((t for t in tracklists if t.id == tracklist_id), None)
    if chosen is None:
        return None
    performance.tracklist_chosen = True
    changed = not chosen.is_active
    if changed:
        await _activate(db, tracklists, chosen)
    else:
        await db.flush()
    return await settle_performer(db, performance) or changed


# ---------------------------------------------------------------- storage


def _comparable(candidate: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in candidate.items() if k != "extracted_at"}


def _same(
    existing: Iterable[Tracklist], candidate: SetlistCandidate, origin: str
) -> Tracklist | None:
    """The tracklist of ``existing`` that holds ``candidate`` already, if one does."""
    stored = _comparable(candidate.model_dump(mode="json"))
    return next(
        (
            t
            for t in existing
            if t.provider == candidate.provider
            and t.origin == origin
            and _comparable(t.candidate) == stored
        ),
        None,
    )


async def replaced_active(
    db: AsyncSession, performance_id: int, candidate: SetlistCandidate
) -> Tracklist | None:
    """The active tracklist an import of ``candidate`` would replace by SET-2's order.

    ``None`` when it would replace none: the performance has no active
    tracklist, the operator has chosen one (PD-6), or it holds this tracklist
    already, so storing it again changes nothing. Changes nothing itself.
    """
    performance = await db.get(Performance, performance_id)
    if performance is None or performance.tracklist_chosen:
        return None
    tracklists = await _tracklists(db, performance_id)
    current = next((t for t in tracklists if t.is_active), None)
    if current is None or _same(tracklists, candidate, TracklistOrigin.IMPORT) is not None:
        return None
    rank = ORIGIN_RANK[TracklistOrigin.IMPORT]
    if ORIGIN_RANK.get(current.origin, len(ORIGIN_RANK)) < rank:
        return None  # it outranks an import; the newest of a rank wins, and the import is newer
    return current


@dataclass(frozen=True)
class Stored:
    """What ``store_tracklists`` did.

    ``tracklist_ids`` are the candidates' tracklists, in the order given,
    whether added now or found. ``active_changed`` says whether the active
    tracklist is another one now, and ``performer_changed`` whether the
    performer is another one now (``settle_performer``, PUB-5). Either is
    ``changed``: the performance is republished.
    """

    tracklist_ids: tuple[int, ...]
    added: int
    active_id: int | None
    active_changed: bool
    performer_changed: bool = False

    @property
    def changed(self) -> bool:
        """Whether what the performance publishes changed: it is to be republished."""
        return self.active_changed or self.performer_changed


async def store_tracklists(
    db: AsyncSession,
    *,
    performance_id: int,
    recording_id: int | None,
    candidates: Sequence[SetlistCandidate],
    origin: str,
    created_by: int | None = None,
    fewer_chapters: FewerChaptersChoice | None = None,
) -> Stored:
    """Add ``candidates`` to the performance's tracklists, then apply SET-2's rule.

    Runs in the caller's writing transaction (``write_session``). A candidate
    the performance already holds is found, not added (see the module
    docstring). When one import gives several, the first is preferred: it is
    stored last, so it is the newest. ``fewer_chapters`` is the operator's
    answer when it gives fewer chapters than the active tracklist (SET-2):
    ``keep_active`` keeps the active tracklist, ``use_import`` makes the first
    candidate active, and either is the operator's choice from then on (PD-6).
    """
    performance = await _locked(db, performance_id)
    if performance is None:
        raise TracklistTargetMissing(
            "The performance this tracklist is for no longer exists.",
            hint="Import the tracklist again for another performance.",
        )
    existing = await _tracklists(db, performance_id)
    ids: dict[int, int] = {}
    added = 0
    for index in reversed(range(len(candidates))):
        candidate = candidates[index]
        stored = candidate.model_dump(mode="json")
        same = _same(existing, candidate, origin)
        if same is None:
            same = Tracklist(
                library_id=performance.library_id,
                performance_id=performance_id,
                recording_id=recording_id,
                provider=candidate.provider,
                provider_ref=candidate.provider_ref,
                origin=origin,
                is_active=False,
                row_count=len(candidate.entries),
                timed=timed_rows(candidate) > 0,
                candidate=stored,
                created_by=created_by,
            )
            db.add(same)
            await db.flush()
            existing.append(same)
            added += 1
        ids[index] = same.id
    current = next((t for t in existing if t.is_active), None)
    if fewer_chapters == KEEP_ACTIVE and current is not None:
        performance.tracklist_chosen = True  # the active one stays: settle_active keeps it
    elif fewer_chapters == USE_IMPORT and candidates:
        chosen = next(t for t in existing if t.id == ids[0])
        performance.tracklist_chosen = True
        if chosen is not current:
            await _activate(db, existing, chosen)
    active, changed = await settle_active(db, performance)
    if fewer_chapters == USE_IMPORT and candidates:
        changed = current is None or current.id != ids[0]
    return Stored(
        tracklist_ids=tuple(ids[i] for i in range(len(candidates))),
        added=added,
        active_id=active.id if active else None,
        active_changed=changed,
        performer_changed=await settle_performer(db, performance),
    )


# ---------------------------------------------------------------- the import job


class ImportRequest(BaseModel):
    """What the import job is asked to import, and for which performance: its payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    payload: ImportPayload = Field(description="What was handed in.")
    importer: str | None = Field(
        default=None, description="The setlist plugin to read it with; any that accepts it if null."
    )
    instance_id: int | None = Field(
        default=None, description="The setlist instance to read it with, if one was chosen."
    )
    performance_id: int | None = Field(
        default=None, description="The performance the operator picked for it (ING-9)."
    )
    url: str | None = Field(
        default=None, description="The address the operator entered for its recording (ING-9)."
    )
    fewer_chapters: FewerChaptersChoice | None = Field(
        default=None,
        description="The operator's answer when the import gives fewer chapters than the "
        "active tracklist (SET-2): keep_active or use_import. Null to apply SET-2's order.",
    )


def import_spec(
    request: ImportRequest, *, library_id: int, created_by: int | None = None
) -> JobSpec:
    """The import job for ``request`` in a library.

    Its dedupe key names the library and the request's content, so the same
    request queued again while its job is queued or running returns that job.
    """
    stored = request.model_dump(mode="json")
    # A request with no answer keeps the key it had before there was one.
    keyed = request.model_dump(
        mode="json", exclude={"fewer_chapters"} if request.fewer_chapters is None else None
    )
    digest = hashlib.sha256(
        json.dumps(keyed, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return JobSpec(
        kind=IMPORT,
        payload=stored,
        library_id=library_id,
        dedupe_key=f"{IMPORT}:library:{int(library_id)}:{digest}",
        performance_id=request.performance_id,
        created_by=created_by,
    )


def _accepts(importer: SetlistImporter, payload: ImportPayload, name: str) -> bool:
    try:
        return bool(importer.accepts(payload))
    except Exception as exc:  # a plugin that fails here reads nothing
        log.warning("setlist importer %s failed to look at an import: %s", name, type(exc).__name__)
        return False


def _as_importer(live: object, name: str) -> SetlistImporter | None:
    return cast(SetlistImporter, live) if isinstance(live, SetlistImporter) else None


async def _setlist_rows(db: AsyncSession, plugin: str | None = None) -> list[PluginInstance]:
    statement = select(PluginInstance).where(
        PluginInstance.kind == PluginKind.SETLIST, PluginInstance.enabled.is_(True)
    )
    if plugin is not None:
        statement = statement.where(PluginInstance.plugin == plugin)
    return list(await db.scalars(statement.order_by(PluginInstance.id)))


async def find_importer(
    services: Services, db: AsyncSession, request: ImportRequest
) -> tuple[SetlistImporter, str]:
    """The importer to run on ``request``, and its plugin's id. See the module docstring.

    Raises ``TracklistImporterMissing`` when none can read it. The caller ends
    its transaction before it runs the importer (rule 12).
    """
    instances = services.instances
    payload = request.payload
    if request.instance_id is not None:
        row = await db.get(PluginInstance, request.instance_id)
        if row is None or row.kind != PluginKind.SETLIST:
            raise TracklistImporterMissing(
                f"There is no setlist instance {request.instance_id}.",
                hint="Import the tracklist again, with another setlist provider.",
            )
        importer = _as_importer(await instances.get(db, row), row.plugin)
        if importer is None or not _accepts(importer, payload, row.plugin):
            raise TracklistImporterMissing(
                f"The setlist instance {row.name!r} cannot read this.",
                hint="Import the tracklist again, with another setlist provider.",
            )
        return importer, row.plugin
    if request.importer is not None:
        names = [request.importer]
    else:
        names = [
            plugin.name
            for kind, plugin in instances.plugins()
            if kind == PluginKind.SETLIST and SetlistCapability.IMPORT in plugin.cls.capabilities
        ]
    for name in names:
        for row in await _setlist_rows(db, name):
            try:
                importer = _as_importer(await instances.get(db, row), name)
            except Exception as exc:  # an instance that cannot run reads nothing
                log.info("setlist instance %s cannot run: %s", row.id, type(exc).__name__)
                continue
            if importer is not None and _accepts(importer, payload, name):
                return importer, name
        if instances.runs_without_instance(PluginKind.SETLIST, name):
            importer = _as_importer(
                await instances.without_instance(PluginKind.SETLIST, name), name
            )
            if importer is not None and _accepts(importer, payload, name):
                return importer, name
    if request.importer is not None:
        raise TracklistImporterMissing(
            f"The {request.importer} setlist provider cannot read this, or is not set up.",
            hint="Check the file, or add an instance of the provider in the plugin settings.",
        )
    raise TracklistImporterMissing(
        "No setlist provider reads this.",
        hint="Export the tracklist again with the Boardtape bookmarklet, or use another file.",
    )


def _no_target(detail: str) -> TracklistTargetMissing:
    return TracklistTargetMissing(
        detail, hint="Pick the performance it is for, or enter its recording's address."
    )


async def _claim(
    services: Services, db: AsyncSession, url: str
) -> tuple[PluginInstance, SourceRef] | None:
    """The first enabled source instance that claims ``url``, and its ref (offline)."""
    rows = await db.scalars(
        select(PluginInstance)
        .where(PluginInstance.kind == PluginKind.SOURCE, PluginInstance.enabled.is_(True))
        .order_by(PluginInstance.id)
    )
    for row in rows:
        try:
            source = cast(SourcePlugin, await services.instances.get(db, row))
            ref = source.claims(url)
        except Exception as exc:  # an instance that cannot run, or fails here, claims nothing
            log.info("source instance %s did not read an address: %s", row.id, type(exc).__name__)
            continue
        if ref is not None:
            return row, ref
    return None


async def _source_instance(db: AsyncSession, source: str) -> int | None:
    """An enabled instance of the source plugin ``source``, the oldest."""
    return await db.scalar(
        select(PluginInstance.id)
        .where(
            PluginInstance.kind == PluginKind.SOURCE,
            PluginInstance.plugin == source,
            PluginInstance.enabled.is_(True),
        )
        .order_by(PluginInstance.id)
        .limit(1)
    )


async def _recording_for(db: AsyncSession, library_id: int, ref: SourceRef) -> Recording | None:
    return await db.scalar(
        select(Recording).where(
            Recording.library_id == library_id,
            Recording.source == ref.source,
            Recording.source_kind == ref.kind,
            Recording.external_id == ref.id,
        )
    )


@dataclass(frozen=True)
class Target:
    """The performance an import is for, as ``resolve_target`` finds it, offline.

    ``performance_id`` is set when it is in the library already. Otherwise
    ``adds`` is the recording the import adds to the library, through the
    source instance ``source_instance_id``; or, when neither is set,
    ``message`` says why there is no performance, and the operator picks one
    or enters its recording's address (ING-9).
    """

    performance_id: int | None = None
    adds: SourceRef | None = None
    source_instance_id: int | None = None
    message: str | None = None


async def resolve_target(
    services: Services,
    db: AsyncSession,
    request: ImportRequest,
    candidates: Sequence[SetlistCandidate],
    library_id: int,
) -> Target:
    """The performance ``request``'s tracklist is for (ING-9, PD-5), changing nothing.

    The one the operator picked, else the recording at the address they
    entered, else the recording the tracklist names. ``claims`` is offline.
    The import job adds a recording that is not in the library yet; this only
    says which.
    """
    if request.performance_id is not None:
        performance = await db.get(Performance, request.performance_id)
        if (
            performance is None
            or performance.library_id != library_id
            or performance.state == PerformanceState.DELETED
        ):
            return Target(message=f"Performance {request.performance_id} is not in this library.")
        return Target(performance_id=performance.id)
    instance_id: int | None
    if request.url is not None:
        claimed = await _claim(services, db, request.url)
        if claimed is None:
            return Target(message="No source recognises the address entered for the recording.")
        instance_id, ref = claimed[0].id, claimed[1]
    else:
        named = next((c.recording for c in candidates if c.recording is not None), None)
        if named is None:
            return Target(message="The tracklist does not say which recording it is for.")
        ref = named
        instance_id = await _source_instance(db, ref.source)
    recording = await _recording_for(db, library_id, ref)
    if recording is not None:
        return Target(performance_id=recording.performance_id)
    if instance_id is None or ref.kind != SourceKind.ITEM:
        return Target(message="The recording the tracklist names is not in the library.")
    return Target(adds=ref, source_instance_id=instance_id)


async def _target(
    services: Services,
    request: ImportRequest,
    candidates: Sequence[SetlistCandidate],
    library_id: int,
    created_by: int | None,
) -> int:
    """The performance the tracklist is for, added to the library if it must be (ING-9, PD-5)."""
    async with AsyncSession(services.engine) as db:
        target = await resolve_target(services, db, request, candidates, library_id)
    if target.performance_id is not None:
        return target.performance_id
    if target.adds is None or target.source_instance_id is None:
        raise _no_target(target.message or "The tracklist's performance is not in the library.")
    added = await add_item(
        services.engine,
        services.backend,
        library_id=library_id,
        source_instance_id=target.source_instance_id,
        ref=target.adds,
        created_by=created_by,
    )
    return added.performance_id


async def _chosen(
    db: AsyncSession, library_id: int, performance_id: int
) -> tuple[int, SourceMetadata | None]:
    """The performance the operator picked, checked, and its recording's stored metadata."""
    performance = await db.get(Performance, performance_id)
    if (
        performance is None
        or performance.library_id != library_id
        or performance.state == PerformanceState.DELETED
    ):
        raise _no_target(f"Performance {performance_id} is not in this library.")
    stored = await db.scalar(
        select(Recording.metadata_)
        .where(Recording.performance_id == performance_id)
        .order_by(Recording.id)
        .limit(1)
    )
    return performance_id, load_stored(SourceMetadata, stored) if stored is not None else None


async def run_import(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The ``tracklist.import`` job. See the module docstring."""
    request = load_stored(ImportRequest, job.payload)
    library_id = job.library_id
    if library_id is None:
        raise _no_target("The import names no library.")
    performance_id: int | None = None
    metadata: SourceMetadata | None = None
    async with AsyncSession(services.engine) as db:
        if request.performance_id is not None:
            performance_id, metadata = await _chosen(db, library_id, request.performance_id)
        importer, provider = await find_importer(services, db, request)
    payload = request.payload
    if payload.metadata is None and metadata is not None:
        payload = payload.model_copy(update={"metadata": metadata})
    ctx.progress(stage="import", message=f"Reading the tracklist with {provider}.")
    found = await importer.import_(payload, ctx)  # no transaction is open
    candidates = [load_stored(SetlistCandidate, c.model_dump(mode="json")) for c in found]
    if not candidates:
        raise EmptyImportError(
            f"The {provider} setlist provider found no tracklist in this.",
            hint="Check the file, then import it again.",
        )
    if performance_id is None:
        performance_id = await _target(services, request, candidates, library_id, job.created_by)
    async with write_session(services.engine) as db:
        recording_id = await db.scalar(
            select(Recording.id)
            .where(Recording.performance_id == performance_id)
            .order_by(Recording.id)
            .limit(1)
        )
        stored = await store_tracklists(
            db,
            performance_id=performance_id,
            recording_id=recording_id,
            candidates=candidates,
            origin=TracklistOrigin.IMPORT,
            created_by=job.created_by,
            fewer_chapters=request.fewer_chapters,
        )
    republish: JobRecord | None = None
    # An attempt after the first may be one whose predecessor stored the
    # tracklists and stopped before it asked for the republish.
    ours = stored.active_id in stored.tracklist_ids
    if stored.changed or (ours and job.attempts > 1):
        republish = await request_republish(
            services.backend,
            services.engine,
            performance_id=performance_id,
            work_dir=services.work_dir,
            created_by=job.created_by,
        )
    ctx.progress(1.0, stage="import", message="The tracklist is stored.")
    return {
        "performance_id": performance_id,
        "provider": provider,
        "tracklist_ids": list(stored.tracklist_ids),
        "added": stored.added,
        "active_tracklist_id": stored.active_id,
        "republish_job_id": republish.id if republish is not None else None,
    }


# ---------------------------------------------------------------- the source's own tracklists


async def _source_candidates(
    importer: SetlistImporter, metadata: SourceMetadata, ctx: JobContext
) -> list[tuple[str, list[SetlistCandidate]]]:
    """What the provider reads from each part of ``metadata``, by origin. No transaction is open."""
    parts = (
        (TracklistOrigin.SOURCE_CHAPTERS, metadata.model_copy(update={"description": None})),
        (TracklistOrigin.SOURCE_DESCRIPTION, metadata.model_copy(update={"chapters": ()})),
    )
    found: list[tuple[str, list[SetlistCandidate]]] = []
    for origin, part in parts:
        payload = ImportPayload(metadata=part)
        if not _accepts(importer, payload, SOURCE_PROVIDER):
            continue
        try:
            read = await importer.import_(payload, ctx)
            candidates = [load_stored(SetlistCandidate, c.model_dump(mode="json")) for c in read]
        except EmptyImportError:
            continue
        except Exception as exc:  # a provider's failure never fails the download
            detail = exc.message if isinstance(exc, PluginError) else type(exc).__name__
            log.warning("the %s setlist provider failed on %s: %s", SOURCE_PROVIDER, origin, detail)
            part_name = "chapters" if origin == TracklistOrigin.SOURCE_CHAPTERS else "description"
            ctx.emit_warning(
                SOURCE_TRACKLIST_SKIPPED,
                f"The recording's {part_name} could not be read as a tracklist: {detail}",
                hint="Import its tracklist another way.",
            )
            continue
        if candidates:
            found.append((origin, candidates))
    return found


async def import_source_tracklists(
    services: Services,
    *,
    performance_id: int,
    ctx: JobContext,
    created_by: int | None = None,
) -> Stored | None:
    """Store the tracklists in the recording's own metadata (SET-3). See the module docstring.

    Returns what the last store did, or ``None`` when nothing was read. When
    the active tracklist, or the performer with it, changed, a republish is requested
    (``request_republish``): during the performance's chain, that is the plan
    still to come.
    """
    async with AsyncSession(services.engine) as db:
        recording = await db.scalar(
            select(Recording)
            .where(Recording.performance_id == performance_id)
            .order_by(Recording.id)
            .limit(1)
        )
        if (
            recording is None
            or recording.metadata_ is None
            or recording.source not in SOURCE_TRACKLIST_SOURCES
        ):
            return None
        recording_id = recording.id
        metadata = load_stored(SourceMetadata, recording.metadata_)
        if not metadata.chapters and not metadata.description:
            return None
        try:
            importer, _provider = await find_importer(
                services,
                db,
                ImportRequest(payload=ImportPayload(metadata=metadata), importer=SOURCE_PROVIDER),
            )
        except TracklistImporterMissing:
            log.info("no %s setlist provider reads performance %s", SOURCE_PROVIDER, performance_id)
            return None
    found = await _source_candidates(importer, metadata, ctx)  # no transaction is open
    if not found:
        return None
    changed = False
    stored: Stored | None = None
    async with write_session(services.engine) as db:
        for origin, candidates in found:  # the chapters first: the description never outranks them
            stored = await store_tracklists(
                db,
                performance_id=performance_id,
                recording_id=recording_id,
                candidates=candidates,
                origin=origin,
                created_by=created_by,
            )
            changed = changed or stored.changed
    if changed:
        await request_republish(
            services.backend,
            services.engine,
            performance_id=performance_id,
            work_dir=services.work_dir,
            created_by=created_by,
        )
    return stored
