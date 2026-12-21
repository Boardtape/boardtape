# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The ingest preview job: what a URL would add, before anything is queued (ING-3, ING-4).

The Ingest screen recognises a URL offline (``claims``), then asks for its
preview, which is a job of its own (``ingest.preview``) so that fetching it is
visible, cancellable and explained like any other job when it fails (ING-3).
Its payload names the library, the source instance and the ref the route
recognised; the job asks that source about the ref and keeps the answer in
its result:

- for a single item, the source's metadata (``SourceMetadata``, with its live
  status, ING-5) and, when the source offers a thumbnail, a small JPEG of it
  for the screen to show (``thumbnail``, base64): the server fetches the image
  so that the browser never contacts the source's image host (SEC-2), and
  fetches it only over ``https`` from a host the source declares in its
  ``thumbnail_hosts``, on the first URL and on every redirect, which it follows
  itself (SEC-5);
- for a playlist or a channel, the items under it, newest first, at most
  ``MAX_LISTING_ITEMS`` of them (``truncated`` says when there were more),
  each with its id, URL, title and live status (ING-4, ING-5); the title is
  what a subscription's title filter reads (SUB-7).

Nothing is queued for the library here: confirming the preview does that
(``boardtape.api.v1.ingest``), and passes the item's metadata on to
``add_item``, so that the ingest job does not ask the source again (ADR-0012).
Which items are already in the library is read when the preview is shown, not
here, so that it is current.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
from typing import Any, Final, cast

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import (
    JobContext,
    SourceItem,
    SourceKind,
    SourceMetadata,
    SourcePlugin,
    SourceRef,
    Thumbnail,
    check_hosts,
    host_declared,
    load_stored,
)

from ..db.models import PluginInstance, PluginKind
from ..jobs.backend import JobRecord, JobSpec
from ..renditions.artwork import ArtworkError, ArtworkPolicy, normalize_artwork
from .core import Services
from .errors import SourceInstanceMissing

__all__ = [
    "MAX_LISTING_ITEMS",
    "PREVIEW",
    "preview_spec",
    "run_preview",
]

PREVIEW: Final = "ingest.preview"

#: The most items a playlist or channel preview lists; the newest are kept.
MAX_LISTING_ITEMS: Final = 5000
#: A preview is something a person waits for: one retry, not five.
MAX_ATTEMPTS: Final = 2

#: The thumbnail the preview shows: at most this many bytes fetched, and at most
#: this many pixels on its longer edge once re-encoded.
THUMBNAIL_MAX_BYTES: Final = 5 * 1024 * 1024
THUMBNAIL_EDGE: Final = 480
#: The width a thumbnail should have, at least, to be worth showing at that size.
THUMBNAIL_WANTED_WIDTH: Final = 320
THUMBNAIL_TIMEOUT: Final = httpx.Timeout(10.0)
#: The most redirects a thumbnail fetch follows, each one checked like the first URL.
THUMBNAIL_MAX_REDIRECTS: Final = 5


def preview_spec(
    *,
    library_id: int,
    source_instance_id: int,
    ref: SourceRef,
    url: str,
    created_by: int | None,
) -> JobSpec:
    """The preview job of ``ref`` for one library.

    Asking again while one is queued or running returns that job (its dedupe
    key); once it has finished, asking again fetches a fresh preview.
    """
    identity = "\0".join((str(source_instance_id), ref.source, ref.kind, ref.id))
    digest = hashlib.sha256(identity.encode()).hexdigest()[:32]
    return JobSpec(
        kind=PREVIEW,
        library_id=library_id,
        payload={
            "url": url,
            "source_instance_id": source_instance_id,
            "ref": ref.model_dump(mode="json"),
        },
        dedupe_key=f"{PREVIEW}:library:{int(library_id)}:{digest}",
        max_attempts=MAX_ATTEMPTS,
        created_by=created_by,
    )


async def _source(services: Services, instance_id: object) -> tuple[int, SourcePlugin]:
    async with AsyncSession(services.engine) as db:
        row = await db.get(PluginInstance, instance_id) if isinstance(instance_id, int) else None
        if row is None or row.kind != PluginKind.SOURCE:
            raise SourceInstanceMissing(
                "The source instance that recognised this address was deleted.",
                hint="Paste the address again.",
            )
        live = await services.instances.get(db, row)
        return row.id, cast(SourcePlugin, live)


async def run_preview(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The preview job: ask the source about the ref, and keep what it says."""
    ref = load_stored(SourceRef, job.payload["ref"])
    instance_id, source = await _source(services, job.payload.get("source_instance_id"))
    await services.limiter.pace(instance_id, source.rate_limit, ctx)
    if ref.kind == SourceKind.ITEM:
        ctx.progress(stage="metadata", message="Asking the source about the recording.")
        metadata = await source.metadata(SourceItem(ref=ref), ctx)
        thumbnail = await fetch_thumbnail(
            services.instances.http, ctx, metadata, thumbnail_hosts(source)
        )
        ctx.progress(1.0, stage="metadata", message="The preview is ready.")
        return {
            "kind": SourceKind.ITEM,
            "ref": ref.model_dump(mode="json"),
            "metadata": metadata.model_dump(mode="json"),
            "thumbnail": thumbnail,
        }
    ctx.progress(stage="discover", message="Asking the source what this holds.")
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    truncated = False
    async for item in source.discover(ref, ctx):
        if item.ref.kind != SourceKind.ITEM or item.ref.id in seen:
            continue
        if len(items) >= MAX_LISTING_ITEMS:
            truncated = True
            break
        seen.add(item.ref.id)
        items.append(
            {
                "id": item.ref.id,
                "url": item.ref.url,
                "title": item.title,
                "live_status": item.live_status,
            }
        )
        ctx.progress(stage="discover", done=len(items))
    ctx.progress(1.0, stage="discover", done=len(items), message="The preview is ready.")
    return {
        "kind": ref.kind,
        "ref": ref.model_dump(mode="json"),
        "items": items,
        "truncated": truncated,
    }


def thumbnail_hosts(source: SourcePlugin) -> frozenset[str]:
    """The hosts ``source`` declares for its thumbnails; none if it declares none or bad ones."""
    try:
        return check_hosts(getattr(source, "thumbnail_hosts", frozenset()))
    except ValueError:
        return frozenset()


class ThumbnailRefused(Exception):
    """A thumbnail URL, or a redirect, that the core will not fetch (SEC-5)."""


def _refusal(url: httpx.URL, hosts: frozenset[str]) -> str | None:
    """Why ``url`` may not be fetched, or None if it may."""
    if url.scheme != "https":
        return "a URL that is not https"
    host = url.raw_host.decode("ascii", "replace")
    if not host_declared(host, hosts):
        return f"{host!r}, which the source does not declare"
    return None


def _usable(thumbnail: Thumbnail, hosts: frozenset[str]) -> bool:
    try:
        return _refusal(httpx.URL(thumbnail.url), hosts) is None
    except httpx.InvalidURL:
        return False


def _choose(thumbnails: tuple[Thumbnail, ...]) -> Thumbnail | None:
    """The smallest thumbnail wide enough to show, else the source's last (its best)."""
    wide = [t for t in thumbnails if t.width is not None and t.width >= THUMBNAIL_WANTED_WIDTH]
    if wide:
        return min(wide, key=lambda t: t.width or 0)
    return thumbnails[-1] if thumbnails else None


async def _download(http: httpx.AsyncClient, url: str, hosts: frozenset[str]) -> bytes | None:
    """The image at ``url``, following redirects itself and checking each one first.

    The shared client is never asked to follow a redirect: each hop is checked
    against ``hosts`` before it is requested, and one that fails the check
    raises :class:`ThumbnailRefused`.
    """
    target = httpx.URL(url)
    for _ in range(THUMBNAIL_MAX_REDIRECTS + 1):
        refused = _refusal(target, hosts)
        if refused is not None:
            raise ThumbnailRefused(f"a redirect to {refused}")
        async with http.stream(
            "GET", target, timeout=THUMBNAIL_TIMEOUT, follow_redirects=False
        ) as response:
            if response.next_request is not None:
                target = response.next_request.url
                continue
            if response.status_code != httpx.codes.OK:
                return None
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data += chunk
                if len(data) > THUMBNAIL_MAX_BYTES:
                    return None
            return bytes(data)
    raise ThumbnailRefused(f"more than {THUMBNAIL_MAX_REDIRECTS} redirects")


async def fetch_thumbnail(
    http: httpx.AsyncClient, ctx: JobContext, metadata: SourceMetadata, hosts: frozenset[str]
) -> str | None:
    """The item's thumbnail as a small JPEG, base64; None if there is none or it fails.

    ``http`` is the core's own client, not the source's (ADR-0028 decision 4):
    the core fetches the image on the source's word. Only a thumbnail at an
    ``https`` URL on one of ``hosts`` (the source's ``thumbnail_hosts``) is
    fetched, and only redirects that stay on them are followed (SEC-5). A
    thumbnail that is refused, cannot be fetched or cannot be read leaves the
    preview without one, with a warning in the job's log: it is only there to
    recognise the recording by.
    """
    if not metadata.thumbnails:
        return None
    choice = _choose(tuple(t for t in metadata.thumbnails if _usable(t, hosts)))
    if choice is None:
        ctx.log.warning(
            "None of the source's thumbnails is an https URL on a host it declares; "
            "the preview has none."
        )
        return None
    try:
        data = await _download(http, choice.url, hosts)
        if data is None:
            ctx.log.warning("The source's thumbnail could not be fetched; the preview has none.")
            return None
        image = await asyncio.to_thread(
            normalize_artwork, data, ArtworkPolicy(square_crop=False, max_edge=THUMBNAIL_EDGE)
        )
    except ThumbnailRefused as exc:
        ctx.log.warning("The source's thumbnail was not fetched (%s); the preview has none.", exc)
        return None
    except (httpx.HTTPError, httpx.InvalidURL, ArtworkError) as exc:
        ctx.log.warning(
            "The source's thumbnail could not be used (%s); the preview has none.",
            type(exc).__name__,
        )
        return None
    return base64.b64encode(image.data).decode("ascii")
