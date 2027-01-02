# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The Add screen's preview's thumbnail fetch stays on the source's hosts (PRD-0001 SEC-5, SEC-2).

The image host is an ``httpx.MockTransport`` that records every request it is
sent, so nothing here uses the network, and a refused URL is shown never to
have been requested. All hosts and data are synthetic.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from pipeline_harness import thumbnail_png

from boardtape.pipeline.preview import (
    THUMBNAIL_MAX_REDIRECTS,
    fetch_thumbnail,
    thumbnail_hosts,
)
from boardtape_sdk import SourceMetadata, Thumbnail
from boardtape_sdk.testing import FakeJobContext, FakeSource, FakeSourceConfig

HOSTS = frozenset({"img.example.invalid", "*.cdn.example.invalid"})
IMAGE = "https://img.example.invalid/SyntheticA1.png"
LOGGER = "boardtape.test"

Handler = Callable[[httpx.Request], httpx.Response]


class ImageHost:
    """The mock transport's handler: serves ``routes``, 404 for anything else."""

    def __init__(self, routes: dict[str, Handler] | None = None) -> None:
        self.routes = routes or {}
        self.requested: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requested.append(url)
        handler = self.routes.get(url)
        return handler(request) if handler is not None else httpx.Response(404)


def image(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=thumbnail_png(), headers={"content-type": "image/png"})


def redirect(location: str, status: int = 302) -> Handler:
    return lambda _: httpx.Response(status, headers={"location": location})


def metadata(*urls: str) -> SourceMetadata:
    return SourceMetadata(
        id="SyntheticA1",
        thumbnails=tuple(Thumbnail(url=url, width=640, height=360) for url in urls),
    )


async def fetch(
    host: ImageHost, tmp_path: Path, meta: SourceMetadata, hosts: frozenset[str] = HOSTS
) -> str | None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(host)) as http:
        ctx = FakeJobContext(workdir=tmp_path)
        return await fetch_thumbnail(http, ctx, meta, hosts)


def is_jpeg(value: str | None) -> bool:
    return value is not None and base64.b64decode(value).startswith(b"\xff\xd8")


def warned(caplog: pytest.LogCaptureFixture, text: str) -> bool:
    return any(
        r.levelno == logging.WARNING and text in r.getMessage()
        for r in caplog.records
        if r.name == LOGGER
    )


@pytest.fixture(autouse=True)
def _capture(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER)


# ------------------------------------------------------------------ allowed


async def test_a_thumbnail_on_a_declared_host_is_fetched(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    host = ImageHost({IMAGE: image})
    assert is_jpeg(await fetch(host, tmp_path, metadata(IMAGE)))
    assert host.requested == [IMAGE]
    assert not caplog.records


async def test_a_wildcard_host_allows_its_subdomains(tmp_path: Path):
    url = "https://eu.edge.cdn.example.invalid/SyntheticA1.png"
    host = ImageHost({url: image})
    assert is_jpeg(await fetch(host, tmp_path, metadata(url)))
    assert host.requested == [url]


async def test_redirects_on_declared_hosts_are_followed(tmp_path: Path):
    """A relative redirect, then one to a wildcard subdomain: each is checked and fetched."""
    moved = "https://img.example.invalid/moved/SyntheticA1.png"
    final = "https://a.cdn.example.invalid/SyntheticA1.png"
    host = ImageHost(
        {IMAGE: redirect("/moved/SyntheticA1.png", 301), moved: redirect(final, 307), final: image}
    )
    assert is_jpeg(await fetch(host, tmp_path, metadata(IMAGE)))
    assert host.requested == [IMAGE, moved, final]


async def test_a_declared_thumbnail_is_chosen_over_an_undeclared_one(tmp_path: Path):
    host = ImageHost({IMAGE: image})
    meta = SourceMetadata(
        id="SyntheticA1",
        thumbnails=(
            Thumbnail(url="https://elsewhere.invalid/best.png", width=320),
            Thumbnail(url=IMAGE, width=1280),
        ),
    )
    assert is_jpeg(await fetch(host, tmp_path, meta))
    assert host.requested == [IMAGE]


# ------------------------------------------------------------------ refused first URLs


@pytest.mark.parametrize(
    "url",
    [
        "http://img.example.invalid/SyntheticA1.png",
        "https://elsewhere.invalid/SyntheticA1.png",
        "https://img.example.invalid.elsewhere.invalid/SyntheticA1.png",
        "https://cdn.example.invalid/SyntheticA1.png",
        "https://127.0.0.1/SyntheticA1.png",
        "https://[::1]/SyntheticA1.png",
    ],
)
async def test_a_thumbnail_elsewhere_is_never_requested(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, url: str
):
    host = ImageHost({url: image})
    assert await fetch(host, tmp_path, metadata(url)) is None
    assert host.requested == []
    assert warned(caplog, "on a host it declares; the preview has none")


async def test_a_source_that_declares_no_hosts_gets_no_thumbnail(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    host = ImageHost({IMAGE: image})
    assert await fetch(host, tmp_path, metadata(IMAGE), frozenset()) is None
    assert host.requested == []
    assert warned(caplog, "the preview has none")


async def test_no_thumbnail_needs_no_request_and_no_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    host = ImageHost()
    assert await fetch(host, tmp_path, metadata()) is None
    assert host.requested == []
    assert not caplog.records


# ------------------------------------------------------------------ refused redirects


@pytest.mark.parametrize(
    ("location", "reason"),
    [
        ("https://elsewhere.invalid/SyntheticA1.png", "'elsewhere.invalid', which the source"),
        ("//elsewhere.invalid/SyntheticA1.png", "'elsewhere.invalid', which the source"),
        ("http://img.example.invalid/SyntheticA1.png", "a URL that is not https"),
        ("https://10.0.0.5/SyntheticA1.png", "'10.0.0.5', which the source"),
        ("https://192.168.1.20/SyntheticA1.png", "'192.168.1.20', which the source"),
        ("https://127.0.0.1:8080/SyntheticA1.png", "'127.0.0.1', which the source"),
        ("https://169.254.169.254/latest/meta-data", "'169.254.169.254', which the source"),
        ("https://[::1]/SyntheticA1.png", "'::1', which the source"),
        ("https://[fd00::5]/SyntheticA1.png", "'fd00::5', which the source"),
        ("https://localhost/SyntheticA1.png", "'localhost', which the source"),
        ("file:///etc/passwd", "a URL that is not https"),
    ],
)
async def test_a_redirect_elsewhere_is_never_followed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, location: str, reason: str
):
    host = ImageHost({IMAGE: redirect(location)})
    assert await fetch(host, tmp_path, metadata(IMAGE)) is None
    assert host.requested == [IMAGE]
    assert warned(caplog, f"not fetched (a redirect to {reason}")


async def test_a_later_redirect_elsewhere_is_never_followed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    """Every hop is checked, not only the first redirect."""
    hop = "https://a.cdn.example.invalid/SyntheticA1.png"
    host = ImageHost({IMAGE: redirect(hop), hop: redirect("https://10.0.0.5/x.png")})
    assert await fetch(host, tmp_path, metadata(IMAGE)) is None
    assert host.requested == [IMAGE, hop]
    assert warned(caplog, "a redirect to '10.0.0.5'")


async def test_endless_redirects_stop(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    host = ImageHost({IMAGE: redirect(IMAGE)})
    assert await fetch(host, tmp_path, metadata(IMAGE)) is None
    assert len(host.requested) == THUMBNAIL_MAX_REDIRECTS + 1
    assert warned(caplog, f"more than {THUMBNAIL_MAX_REDIRECTS} redirects")


async def test_a_failed_fetch_still_warns(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    host = ImageHost({IMAGE: lambda _: httpx.Response(503)})
    assert await fetch(host, tmp_path, metadata(IMAGE)) is None
    assert host.requested == [IMAGE]
    assert warned(caplog, "could not be fetched")


# ------------------------------------------------------------------ the source's declaration


def test_the_hosts_come_from_the_source_instance():
    assert thumbnail_hosts(FakeSource()) == {"fake.invalid"}
    configured = FakeSource(FakeSourceConfig(thumbnail_hosts=HOSTS))
    assert thumbnail_hosts(configured) == HOSTS


def test_a_source_without_a_valid_declaration_has_no_hosts():
    class Undeclared:
        pass

    class Malformed:
        thumbnail_hosts = ("img.example.invalid",)

    assert thumbnail_hosts(Undeclared()) == frozenset()  # pyright: ignore[reportArgumentType]
    assert thumbnail_hosts(Malformed()) == frozenset()  # pyright: ignore[reportArgumentType]
