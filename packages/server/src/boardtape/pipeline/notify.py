# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The notify job: tell a library's players what its publications changed (PLY-1, PLY-2).

It is a job kind of its own, ``player.notify``, and not a step of a
performance's state: it carries a library, not a performance, and nothing it
does, fails or leaves behind changes a performance or its publication
(PIPE-2). A failure is recorded on each delivery and on the job, which
Activity shows.

**Deliveries are the queue.** A publish that changed a file (a new key, a
new hash, a rendition added or dropped) records the change, in the
transaction that claims its keys, as one ``deliveries`` row per player target
of the library, *pending*. A publish that changed nothing records none and
queues no notification (REC-5). A row is held until its publication is
published again: ``publications.published_at`` is set after the files are
written, so a row created before it waits, and a publish that crashed
between claiming its keys and writing its files notifies no one until a run
of it has written them. Because the row is recorded with the claim, a
restarted publish, which finds its keys already claimed and so changes
nothing, still notifies.

**Batching and debounce.** Once published, the publish queues the library's
notify job (``queue_notify``) to run ``debounce`` later. Every publish in the
meantime finds that job by its dedupe key and adds its rows to what it will
send, so a burst of publications causes one notification per player. The
window is fixed from the first change, so a long run of publications is
still notified every ``debounce``. A publish that finds the library's notify
job already running queues another behind it, under the dedupe key
``player.notify:library:<id>:after:<running job>``, so a row recorded after
the running job claimed its rows is never left waiting.

**The job.** It claims, in one transaction, the library's held rows that are
due: pending and released, not claimed by another notify job that is still
active, and those of its own that failed with a retry allowed. Then, for
each player, outside any transaction, it calls ``notify`` once with every
change claimed for it, in order, and records the result on its rows before
it moves on to the next player. A player that is disabled, or cannot be
built, fails its rows without a call.

**Retry** (PLY-2) follows the player. A result with ``retryable`` keeps its
rows for the next attempt, and the job fails with a retryable error that
carries the longest ``retry_after_ms`` the players asked for; the worker
waits at least that long. Only the rows that failed are sent again. Once no
retry is left, or a player's failure is not retryable, the job fails for
good, naming the players; their rows stay *failed*, which the performance
page shows as ``notification_failed`` (ARC-5). An operator's retry of the job
sends its failed rows again.

**Restarts** (S4). A notify job whose worker dies runs again under the same
id and claims its own rows again: a player whose result was not yet recorded
is told again, so a notification is delivered at least once. A notify job
that dies on its last attempt fails with ``job.lease_expired``, as any job
does; the job backend's lease-expiry hook is the pipeline's and leaves it
alone. Its rows stay pending and the library's next notify job adopts them,
as it adopts those of a notify job that was cancelled.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, Final, cast

from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import JobContext, NotifyResult, PlayerAdapter, PluginError, PublishedChange

from ..db.models import (
    Delivery,
    DeliveryStatus,
    Job,
    JobStatus,
    PlayerTarget,
    PluginInstance,
    PluginKind,
    Publication,
    utcnow,
)
from ..errors import BoardtapeError
from ..jobs.backend import JobBackend, JobRecord, JobSpec
from ..plugins.instances import PluginInstances
from .core import NOTIFY_DEBOUNCE, write_session

log = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_DEBOUNCE",
    "NOTIFY",
    "NotifyFailed",
    "notify_key",
    "queue_notify",
    "record_change",
    "run_notify",
]

NOTIFY: Final = "player.notify"

#: How long after the first change a library's players are told of it.
DEFAULT_DEBOUNCE: Final = NOTIFY_DEBOUNCE

#: How many follow-up keys ``queue_notify`` tries before it gives up (see there).
_FOLLOW_UPS: Final = 8

#: The longest ``deliveries.detail`` kept from a player's answer.
_DETAIL_LIMIT: Final = 500


class NotifyFailed(BoardtapeError):
    """A player could not be notified. ``retry_after_ms`` is the longest wait a player asked for."""

    code = "player.notify_failed"

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        retryable: bool = False,
        retry_after_ms: int | None = None,
    ) -> None:
        super().__init__(message, hint=hint, retryable=retryable)
        self.retry_after_ms = retry_after_ms


def notify_key(library_id: int, after: int | None = None) -> str:
    """The dedupe key of a library's notify job; ``after`` names the running job it follows."""
    key = f"{NOTIFY}:library:{int(library_id)}"
    return key if after is None else f"{key}:after:{int(after)}"


# ---------------------------------------------------------------- the publish's side


async def record_change(
    db: AsyncSession, *, library_id: int, publication_id: int, change: PublishedChange
) -> int:
    """Record ``change`` as a pending delivery to each of the library's players.

    Called inside the publish's transaction that claims its keys. Returns how
    many rows it added: none when the library has no player targets.
    """
    players = (
        await db.scalars(
            select(PlayerTarget.player_instance_id)
            .where(PlayerTarget.library_id == library_id)
            .order_by(PlayerTarget.id)
        )
    ).all()
    stored = change.model_dump(mode="json")
    now = utcnow()
    for player_instance_id in players:
        db.add(
            Delivery(
                library_id=library_id,
                publication_id=publication_id,
                player_instance_id=player_instance_id,
                event=change.event,
                change=stored,
                status=DeliveryStatus.PENDING,
                created_at=now,
            )
        )
    await db.flush()
    return len(players)


async def has_unclaimed(engine: AsyncEngine, publication_id: int) -> bool:
    """Whether ``publication_id`` has a pending delivery that no notify job has claimed."""
    async with AsyncSession(engine) as db:
        found = await db.scalar(
            select(Delivery.id)
            .where(
                Delivery.publication_id == publication_id,
                Delivery.status == DeliveryStatus.PENDING,
                Delivery.job_id.is_(None),
            )
            .limit(1)
        )
    return found is not None


async def queue_notify(
    backend: JobBackend,
    *,
    library_id: int,
    debounce: dt.timedelta = DEFAULT_DEBOUNCE,
    created_by: int | None = None,
) -> JobRecord:
    """The library's queued notify job: the one already waiting, or a new one.

    A new job runs ``debounce`` from now. When the job that holds the
    library's key is already running, it may have claimed its rows before the
    caller's were recorded, so a follow-up is queued under a key that names
    it; and so on, should that one be running too. The caller records its
    rows before it calls this, so a job that is still queued when this reads
    it will see them.
    """
    after: int | None = None
    run_after = utcnow() + debounce
    job: JobRecord | None = None
    for _ in range(_FOLLOW_UPS):
        enqueued = await backend.enqueue(
            JobSpec(
                kind=NOTIFY,
                library_id=library_id,
                dedupe_key=notify_key(library_id, after),
                run_after=run_after,
                created_by=created_by,
            )
        )
        job = enqueued.job
        if job.status == JobStatus.QUEUED:
            return job
        after = job.id
    # Eight notify jobs of one library running at once: the rows wait for the
    # next notify job of the library, which adopts every released row.
    log.warning("library %s: no notify job could be queued behind the running ones", library_id)
    assert job is not None
    return job


# ---------------------------------------------------------------- the job


@dataclass(frozen=True)
class _Batch:
    player_instance_id: int
    delivery_ids: tuple[int, ...]
    changes: tuple[PublishedChange, ...]


def _claimable(library_id: int, job_id: int) -> Any:
    """The rows the notify job ``job_id`` may send: see the module docstring."""
    finished_notify = select(Job.id).where(Job.kind == NOTIFY, Job.finished_at.is_not(None))
    released = or_(
        Delivery.publication_id.is_(None),
        exists().where(
            Publication.id == Delivery.publication_id,
            Publication.published_at.is_not(None),
            Publication.published_at >= Delivery.created_at,
        ),
    )
    return and_(
        Delivery.library_id == library_id,
        # A deleted player's rows are kept, and never sent (CFG-12).
        Delivery.player_instance_id.is_not(None),
        or_(
            and_(
                Delivery.status == DeliveryStatus.PENDING,
                or_(
                    Delivery.job_id.is_(None),
                    Delivery.job_id == job_id,
                    Delivery.job_id.in_(finished_notify),
                ),
            ),
            and_(
                Delivery.status == DeliveryStatus.FAILED,
                Delivery.retryable.is_(True),
                Delivery.job_id == job_id,
            ),
        ),
        released,
    )


async def _claim(engine: AsyncEngine, library_id: int, job_id: int) -> list[_Batch]:
    """Claim this job's rows, and group them by player, each in the order recorded."""
    async with write_session(engine) as db:
        await db.execute(
            update(Delivery)
            .where(_claimable(library_id, job_id))
            .values(job_id=job_id)
            .execution_options(synchronize_session=False)
        )
    async with AsyncSession(engine) as db:
        rows = (
            await db.scalars(
                select(Delivery)
                .where(
                    Delivery.job_id == job_id,
                    Delivery.player_instance_id.is_not(None),
                    or_(
                        Delivery.status == DeliveryStatus.PENDING,
                        and_(
                            Delivery.status == DeliveryStatus.FAILED,
                            Delivery.retryable.is_(True),
                        ),
                    ),
                )
                .order_by(Delivery.created_at, Delivery.id)
            )
        ).all()
    grouped: dict[int, list[Delivery]] = {}
    for row in rows:
        if row.player_instance_id is not None:
            grouped.setdefault(row.player_instance_id, []).append(row)
    return [
        _Batch(
            player_instance_id,
            tuple(row.id for row in group),
            tuple(PublishedChange.model_validate(row.change) for row in group),
        )
        for player_instance_id, group in sorted(grouped.items())
    ]


def _detail(text: str | None) -> str | None:
    if text is None:
        return None
    return text if len(text) <= _DETAIL_LIMIT else text[: _DETAIL_LIMIT - 1] + "\u2026"


async def _player(
    engine: AsyncEngine, instances: PluginInstances, player_instance_id: int
) -> PlayerAdapter | NotifyResult:
    """The live player, or the result to record when it cannot be called."""
    async with AsyncSession(engine) as db:
        row = await db.get(PluginInstance, player_instance_id)
        if row is None or row.kind != PluginKind.PLAYER:
            return NotifyResult(delivered=False, detail="The player instance no longer exists.")
        try:
            live = await instances.get(db, row)
        except BoardtapeError as exc:
            return NotifyResult(delivered=False, detail=exc.message, retryable=exc.retryable)
        except Exception:
            log.exception("player instance %s could not be built", player_instance_id)
            return NotifyResult(delivered=False, detail="The player could not be started.")
    return cast(PlayerAdapter, live)


async def call_player(
    player: PlayerAdapter, changes: Sequence[PublishedChange], ctx: JobContext
) -> NotifyResult:
    """One ``notify`` call; an error the player raises is a result like any other."""
    try:
        return await player.notify(changes, ctx)
    except PluginError as exc:
        retry_after = getattr(exc, "retry_after_ms", None)
        return NotifyResult(
            delivered=False,
            detail=exc.message,
            retryable=exc.retryable,
            retry_after_ms=retry_after if isinstance(retry_after, int) else None,
        )


async def record_results(
    engine: AsyncEngine, job_id: int, delivery_ids: Collection[int], result: NotifyResult
) -> None:
    """Record one player's result on the rows it was sent, while this job still holds them."""
    status = DeliveryStatus.DELIVERED if result.delivered else DeliveryStatus.FAILED
    async with write_session(engine) as db:
        await db.execute(
            update(Delivery)
            .where(Delivery.id.in_(list(delivery_ids)), Delivery.job_id == job_id)
            .values(
                status=status,
                detail=_detail(result.detail),
                retryable=None if result.delivered else result.retryable,
                attempted_at=utcnow(),
            )
            .execution_options(synchronize_session=False)
        )


async def _outcome(engine: AsyncEngine, job_id: int) -> tuple[int, dict[int, bool]]:
    """How many of this job's rows were delivered, and each failed player: retryable or not."""
    async with AsyncSession(engine) as db:
        rows = (
            await db.execute(
                select(Delivery.player_instance_id, Delivery.status, Delivery.retryable).where(
                    Delivery.job_id == job_id
                )
            )
        ).all()
    delivered = sum(1 for _, status, _ in rows if status == DeliveryStatus.DELIVERED)
    failed: dict[int, bool] = {}
    for player_instance_id, status, retryable in rows:
        # A player deleted while the job ran fails nothing: there is no one to retry.
        if status == DeliveryStatus.FAILED and player_instance_id is not None:
            failed[player_instance_id] = failed.get(player_instance_id, True) and bool(retryable)
    return delivered, failed


async def _names(engine: AsyncEngine, ids: Collection[int]) -> list[str]:
    async with AsyncSession(engine) as db:
        names = (
            await db.scalars(
                select(PluginInstance.name)
                .where(PluginInstance.id.in_(list(ids)))
                .order_by(PluginInstance.id)
            )
        ).all()
    return list(names)


async def run_notify(
    engine: AsyncEngine, instances: PluginInstances, job: JobRecord, ctx: JobContext
) -> dict[str, Any]:
    """The notify job. See the module docstring."""
    if job.library_id is None:
        return {"delivered": 0, "players": 0}
    batches = await _claim(engine, job.library_id, job.id)
    retry_after: list[int] = []
    for done, batch in enumerate(batches):
        ctx.progress(
            done / len(batches),
            stage="notify",
            message="Telling the library's players what changed.",
            done=done,
            total=len(batches),
        )
        player = await _player(engine, instances, batch.player_instance_id)
        if isinstance(player, NotifyResult):
            result = player
        else:
            result = await call_player(player, batch.changes, ctx)
        if not result.delivered and result.retryable and result.retry_after_ms is not None:
            retry_after.append(result.retry_after_ms)
        await record_results(engine, job.id, batch.delivery_ids, result)

    delivered, failed = await _outcome(engine, job.id)
    if failed:
        names = await _names(engine, failed)
        count = len(failed)
        players = "player" if count == 1 else "players"
        raise NotifyFailed(
            f"{count} {players} could not be notified: {', '.join(names)}.",
            hint=(
                "Each publication's page shows the player's answer. Its files are "
                "published all the same; retry this job once the player is reachable."
            ),
            retryable=all(failed.values()),
            retry_after_ms=max(retry_after) if retry_after else None,
        )
    ctx.progress(1.0, stage="notify", message="Notified.", done=len(batches), total=len(batches))
    return {"delivered": delivered, "players": len(batches)}
