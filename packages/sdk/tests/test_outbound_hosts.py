# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""A plugin's declared hosts (ADR-0028, PRD-0001 SEC-5): url_host, the fake's check, the suites."""

from __future__ import annotations

import contextlib
import pickle
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar

import httpx
import pytest

from boardtape_sdk import (
    HostNotDeclaredError,
    JobContext,
    NotifyResult,
    PluginContext,
    PluginError,
    PublishedChange,
    url_host,
)
from boardtape_sdk.testing import FAKE_HOST, FakePlayer, FakePluginContext, FakeSource
from boardtape_sdk.testing.contracts import PlayerAdapterContract

DECLARED = "api.example.invalid"

# ------------------------------------------------------------------ url_host


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://API.Example.Invalid./v1", "api.example.invalid"),
        ("http://192.0.2.10:8096/hooks", "192.0.2.10"),
        ("https://[2001:DB8:0::7]:8443/", "2001:db8::7"),
        ("ws://media.example.invalid:8095/ws", "media.example.invalid"),
        ("https://user@h.example.invalid/", "h.example.invalid"),
        ("https://b\u00fccher.example.invalid/", "xn--bcher-kva.example.invalid"),
    ],
)
def test_url_host_gives_the_entry_to_declare(url: str, host: str):
    assert url_host(url) == host


@pytest.mark.parametrize(
    "url",
    ["", "not a url", "mailto:someone@example.invalid", "https:///path", "http://%41.invalid/"],
)
def test_url_host_refuses_a_url_without_a_usable_host(url: str):
    with pytest.raises(ValueError):
        url_host(url)


# ------------------------------------------------------------------ the error


def test_the_refusal_is_a_plugin_error_and_not_a_network_error():
    err = HostNotDeclaredError("other.example.invalid")
    assert isinstance(err, PluginError) and not isinstance(err, httpx.HTTPError)
    assert (err.code, err.retryable, err.host) == (
        "plugin.host_not_declared",
        False,
        "other.example.invalid",
    )
    assert "other.example.invalid" in err.message and "hosts" in err.message
    again = pickle.loads(pickle.dumps(err))
    assert (type(again), again.host, again.message) == (type(err), err.host, err.message)


# ------------------------------------------------------------------ the fake's check


def answering(seen: list[str]) -> httpx.AsyncClient:
    """A client whose server answers every request, and redirects ``/away`` elsewhere."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/away":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest"})
        return httpx.Response(200)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_the_fake_lets_every_host_through_until_it_is_told():
    context = FakePluginContext(http=answering(seen := []))
    response = await context.http.get("https://other.example.invalid/")
    assert response.status_code == 200
    assert context.requested_hosts == ["other.example.invalid"]
    assert context.refused_hosts == [] and len(seen) == 1


async def test_the_fake_refuses_an_undeclared_host_before_it_is_sent():
    context = FakePluginContext(http=answering(seen := []))
    context.hosts = frozenset({DECLARED})
    assert (await context.http.get(f"https://{DECLARED}/ok")).status_code == 200
    with pytest.raises(HostNotDeclaredError) as info:
        await context.http.get("https://other.example.invalid/")
    assert info.value.host == "other.example.invalid"
    assert seen == [f"https://{DECLARED}/ok"], "the refused request was sent"
    assert context.requested_hosts == [DECLARED, "other.example.invalid"]
    assert context.refused_hosts == ["other.example.invalid"]


async def test_the_fake_refuses_a_redirect_to_an_undeclared_host():
    context = FakePluginContext(http=answering(seen := []))
    context.hosts = frozenset({DECLARED})
    with pytest.raises(HostNotDeclaredError) as info:
        await context.http.get(f"https://{DECLARED}/away", follow_redirects=True)
    assert info.value.host == "169.254.169.254"
    assert seen == [f"https://{DECLARED}/away"], "the redirect was followed"


async def test_the_fake_keeps_the_clients_own_hooks():
    calls: list[str] = []

    async def own(request: httpx.Request) -> None:
        calls.append(request.url.host)

    client = answering([])
    client.event_hooks = {"request": [own]}
    context = FakePluginContext(http=client)
    context.hosts = frozenset({DECLARED})
    await context.http.get(f"https://{DECLARED}/")
    assert calls == [DECLARED]


def test_the_fake_source_declares_its_synthetic_host():
    assert FakeSource.hosts == frozenset({FAKE_HOST})


# ------------------------------------------------------------------ the suites


class Undeclared(FakePlayer):
    """Asks for a host it does not declare, and hides the refusal."""

    async def notify(self, changes: Sequence[PublishedChange], ctx: JobContext) -> NotifyResult:
        with contextlib.suppress(PluginError):
            await self.context.http.post("https://undeclared.example.invalid/hook")
        return await super().notify(changes, ctx)


class BadDeclaration(FakePlayer):
    hosts: ClassVar[frozenset[str]] = frozenset({"Not A Host"})  # type: ignore[misc]


class Declared(FakePlayer):
    def __init__(self, context: PluginContext) -> None:
        super().__init__(context=context)
        self.hosts = frozenset({url_host(f"https://{DECLARED}:8443/hook")})

    async def notify(self, changes: Sequence[PublishedChange], ctx: JobContext) -> NotifyResult:
        await self.context.http.post(f"https://{DECLARED}:8443/hook")
        return await super().notify(changes, ctx)


def contract(cls: type[FakePlayer]) -> PlayerAdapterContract:
    class Contract(PlayerAdapterContract):
        async def make_player(self, tmp_path: Path, context: PluginContext) -> FakePlayer:
            return cls(context=context)

        def make_plugin_context(self, tmp_path: Path) -> FakePluginContext:
            return FakePluginContext(http=answering([]))

    return Contract()


async def run_batch(suite: PlayerAdapterContract, tmp_path: Path) -> None:
    fixture = PlayerAdapterContract.player.__wrapped__  # type: ignore[attr-defined]
    players = fixture(suite, tmp_path)
    player = await anext(players)
    await suite.test_notify_delivers_a_batch(player, suite.make_job_context(tmp_path))
    with pytest.raises(StopAsyncIteration):
        await anext(players)


async def test_a_suite_fails_a_request_to_an_undeclared_host(tmp_path: Path):
    with pytest.raises(pytest.fail.Exception, match=r"undeclared\.example\.invalid"):
        await run_batch(contract(Undeclared), tmp_path)


async def test_a_suite_fails_an_invalid_declaration(tmp_path: Path):
    with pytest.raises(pytest.fail.Exception, match="hosts, on the class"):
        await run_batch(contract(BadDeclaration), tmp_path)


async def test_a_suite_passes_a_request_to_a_declared_host(tmp_path: Path):
    await run_batch(contract(Declared), tmp_path)
