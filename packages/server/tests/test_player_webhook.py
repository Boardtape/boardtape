# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The webhook player (work package 6.2; PLY-3, PLY-4, PLY-7, SEC-5).

The player runs the SDK's player contract suite in both its modes, and its
signed deliveries are checked by the test receiver in ``webhook_receiver``,
which verifies them as docs/webhook-player.md says one should. Requests go to an
``httpx.MockTransport`` or, once, to that receiver on ``127.0.0.1``: nothing
reaches beyond the machine. All data is synthetic.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Callable, Sequence
from email.utils import formatdate
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from webhook_receiver import Receiver, Rejected, loopback

from boardtape.builtin.player_webhook import (
    HEADER_DELIVERY,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    TYPE_CHANGED,
    TYPE_TEST,
    Webhook,
    WebhookConfig,
)
from boardtape_sdk import NotifyResult, PluginContext, PublishedChange
from boardtape_sdk.testing import FakeJobContext, FakePluginContext, FakeSecrets
from boardtape_sdk.testing.contracts import PlayerAdapterContract

#: Made for each run, so no fixture holds anything that looks like a credential.
SECRET = f"synthetic-signing-{secrets.token_hex(12)}"
URL = "http://192.0.2.10:8096/hooks/boardtape"
DOWN = "http://down.example.test/hooks/boardtape"
NOW = 1_797_700_000.0
CHANGES = tuple(PlayerAdapterContract().sample_changes())

type Handler = Callable[[httpx.Request], httpx.Response]


def make_webhook(
    secret: str | None = SECRET, *, context: FakePluginContext | None = None, **config: Any
) -> Webhook:
    """A webhook player built as the server builds one: validated settings, secrets apart."""
    settings = {"url": URL, **config}
    values = {"secret": secret} if secret is not None else {}
    validated = WebhookConfig.model_validate({**settings, **values})
    context = context or FakePluginContext()
    context.secrets = FakeSecrets(dict(values))
    webhook = Webhook(validated, context)
    webhook.clock = lambda: NOW
    return webhook


def receiving(handler: Handler) -> FakePluginContext:
    """A plugin context whose HTTP client reaches ``handler`` only."""
    return FakePluginContext(http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def connect(webhook: Webhook, tmp_path: Path, handler: Handler) -> FakeJobContext:
    """Point ``webhook``'s own client at ``handler``, checked against its hosts as the core does.

    Returns the job context to call ``notify`` with.
    """
    context = receiving(handler)
    context.secrets = webhook.context.secrets  # type: ignore[assignment]  # a FakeSecrets
    context.hosts = webhook.hosts
    webhook.context = context
    workdir = tmp_path / "job"
    workdir.mkdir(exist_ok=True)
    return FakeJobContext(workdir=workdir)


async def deliver(
    webhook: Webhook, changes: Sequence[PublishedChange], tmp_path: Path, handler: Handler
) -> NotifyResult:
    """What ``webhook`` reports after telling ``handler`` about ``changes``."""
    return await webhook.notify(changes, connect(webhook, tmp_path, handler))


def down_or(receiver: Handler) -> Handler:
    """``receiver``, except that ``down.example.test`` refuses every connection."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "down.example.test":
            raise httpx.ConnectError("connection refused", request=request)
        return receiver(request)

    return handler


# ---------------------------------------------------------------- the contract


class TestSignedWebhookContract(PlayerAdapterContract):
    async def make_player(self, tmp_path: Path, context: PluginContext) -> Webhook:
        assert isinstance(context, FakePluginContext)
        return make_webhook(context=context)

    async def make_unreachable_player(self, tmp_path: Path, context: PluginContext) -> Webhook:
        assert isinstance(context, FakePluginContext)
        return make_webhook(url=DOWN, context=context)

    def make_plugin_context(self, tmp_path: Path) -> FakePluginContext:
        return receiving(down_or(Receiver(SECRET, clock=lambda: NOW)))


class TestTemplatedWebhookContract(PlayerAdapterContract):
    async def make_player(self, tmp_path: Path, context: PluginContext) -> Webhook:
        assert isinstance(context, FakePluginContext)
        return make_webhook(mode="template", headers={"X-Token": "${secret}"}, context=context)

    async def make_unreachable_player(self, tmp_path: Path, context: PluginContext) -> Webhook:
        assert isinstance(context, FakePluginContext)
        return make_webhook(mode="template", url=DOWN, context=context)

    def make_plugin_context(self, tmp_path: Path) -> FakePluginContext:
        return receiving(down_or(lambda request: httpx.Response(204)))


# ---------------------------------------------------------------- signed JSON


async def test_a_signed_delivery_passes_the_receivers_checks(tmp_path: Path):
    receiver = Receiver(SECRET, clock=lambda: NOW)
    webhook = make_webhook()
    result = await deliver(webhook, CHANGES, tmp_path, receiver)
    assert result == NotifyResult(
        delivered=True, detail="http://192.0.2.10:8096 answered HTTP 204."
    )
    (request,) = receiver.requests
    assert request.method == "POST" and str(request.url) == URL
    assert request.headers["content-type"] == "application/json"
    assert request.headers[HEADER_TIMESTAMP] == str(int(NOW))
    assert request.headers[HEADER_SIGNATURE].startswith("v1=")
    (document,) = receiver.accepted
    assert document["id"] == request.headers[HEADER_DELIVERY]
    assert document["type"] == TYPE_CHANGED
    assert document["timestamp"] == int(NOW)
    assert [PublishedChange.model_validate(c) for c in document["changes"]] == list(CHANGES)


async def test_a_test_notification_is_signed_and_says_it_is_a_test(tmp_path: Path):
    receiver = Receiver(SECRET, clock=lambda: NOW)
    result = await deliver(make_webhook(), (), tmp_path, receiver)
    assert result.delivered
    (document,) = receiver.accepted
    assert document["type"] == TYPE_TEST and document["changes"] == []


async def test_the_signature_covers_the_body_the_timestamp_and_the_secret(tmp_path: Path):
    receiver = Receiver(SECRET, clock=lambda: NOW)
    await deliver(make_webhook(), CHANGES, tmp_path, receiver)
    (request,) = receiver.requests
    headers, body = dict(request.headers), request.content
    receiver.seen.clear()
    assert receiver.verify(headers, body)  # as sent, it passes
    receiver.seen.clear()

    altered = body.replace(b"Opening Set", b"Altered Set")
    assert altered != body
    with pytest.raises(Rejected, match="bad signature"):
        receiver.verify(headers, altered)
    with pytest.raises(Rejected, match="bad signature"):
        receiver.verify(headers | {HEADER_TIMESTAMP: str(int(NOW) + 1)}, body)
    with pytest.raises(Rejected, match="bad signature"):
        Receiver(f"synthetic-other-{secrets.token_hex(12)}", clock=lambda: NOW).verify(
            headers, body
        )
    with pytest.raises(Rejected, match="bad signature"):
        receiver.verify(headers | {HEADER_SIGNATURE: "v1=" + "0" * 64}, body)


async def test_a_replayed_delivery_is_rejected(tmp_path: Path):
    receiver = Receiver(SECRET, clock=lambda: NOW)
    await deliver(make_webhook(), CHANGES, tmp_path, receiver)
    (request,) = receiver.requests
    # The same request, captured and sent again, while its timestamp is fresh...
    async with httpx.AsyncClient(transport=httpx.MockTransport(receiver)) as http:
        again = await http.post(URL, headers=dict(request.headers), content=request.content)
    assert again.status_code == 401
    assert receiver.rejected == ["replayed delivery"]
    # ...and once its timestamp is stale, even to a receiver that never saw it.
    later = Receiver(SECRET, clock=lambda: NOW + 301)
    with pytest.raises(Rejected, match="stale timestamp"):
        later.verify(dict(request.headers), request.content)


async def test_every_delivery_has_its_own_id_and_timestamp(tmp_path: Path):
    clock = [NOW]
    receiver = Receiver(SECRET, clock=lambda: clock[0])
    webhook = make_webhook()
    webhook.clock = lambda: clock[0]
    ctx = connect(webhook, tmp_path, receiver)
    assert (await webhook.notify(CHANGES[:1], ctx)).delivered
    clock[0] += 1
    assert (await webhook.notify(CHANGES[:1], ctx)).delivered  # a retry of the same batch
    first, second = receiver.accepted
    assert first["id"] != second["id"]
    assert second["timestamp"] == first["timestamp"] + 1
    assert receiver.rejected == []


async def test_a_delivery_over_a_real_socket_verifies(tmp_path: Path):
    """The bytes on the wire, not only what the mock transport saw (127.0.0.1 only)."""
    receiver = Receiver(SECRET)
    with loopback(receiver) as url:
        context = FakePluginContext(http=httpx.AsyncClient())
        webhook = make_webhook(url=url, context=context)
        context.hosts = webhook.hosts  # 127.0.0.1, the one host it may contact
        async with context.http:
            webhook.clock = time.time
            result = await webhook.notify(CHANGES, FakeJobContext(workdir=tmp_path))
    assert result.delivered, result.detail
    assert receiver.rejected == []
    (document,) = receiver.accepted
    assert len(document["changes"]) == len(CHANGES)


async def test_without_its_secret_nothing_is_sent(tmp_path: Path):
    receiver = Receiver(SECRET, clock=lambda: NOW)
    webhook = make_webhook()
    webhook.context = FakePluginContext()  # the secret could not be read
    result = await deliver(webhook, CHANGES, tmp_path, receiver)
    assert not result.delivered and not result.retryable
    assert "No secret" in (result.detail or "")
    assert receiver.requests == []


# ---------------------------------------------------------------- templated requests


async def test_a_templated_request_fills_in_its_variables(tmp_path: Path):
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    token = "synthetic token&key=1/2"
    webhook = make_webhook(
        token,
        mode="template",
        method="PUT",
        url="http://192.0.2.10:8096/refresh?token=${secret}&n=${count}&cost=$$5",
        headers={"Authorization": 'MediaBrowser Token="${secret}"', "X-Count": "${count}"},
        body="${payload}",
    )
    result = await deliver(webhook, CHANGES, tmp_path, server)
    assert result.delivered, result.detail
    (request,) = seen
    assert request.method == "PUT"
    assert request.url.host == "192.0.2.10" and request.url.path == "/refresh"
    assert request.url.params["token"] == token  # percent-encoded, so it stays one value
    assert request.url.params["n"] == str(len(CHANGES))
    assert request.url.params["cost"] == "$5"
    assert "key" not in request.url.params
    assert request.headers["authorization"] == f'MediaBrowser Token="{token}"'
    assert request.headers["x-count"] == str(len(CHANGES))
    assert request.headers["content-type"] == "application/json"
    document = json.loads(request.content)
    assert document["type"] == TYPE_CHANGED and len(document["changes"]) == len(CHANGES)
    assert HEADER_SIGNATURE not in request.headers


#: The documented examples (PLY-3, PLY-4), read from the page itself.
PAGE = Path(__file__).resolve().parents[3] / "docs" / "webhook-player.md"


def documented_example(server: str) -> dict[str, Any]:
    """The settings in the ```json block that follows the page's bullet for ``server``."""
    text = PAGE.read_text(encoding="utf-8")
    found = re.search(rf"^- \*\*{server}\*\*.*?```json\n(.*?)```", text, re.M | re.S)
    assert found, f"the page has no {server} example"
    return json.loads(found.group(1))


@pytest.mark.parametrize(
    ("server", "method", "path", "check"),
    [
        (
            "Jellyfin",
            "POST",
            "/Library/Refresh",
            lambda r, s: r.headers["authorization"] == f'MediaBrowser Token="{s}"',
        ),
        (
            "Plex",
            "GET",
            "/library/sections/3/refresh",
            lambda r, s: r.headers["x-plex-token"] == s,
        ),
        (
            "Navidrome",
            "GET",
            "/rest/startScan",
            lambda r, s: (
                dict(r.url.params)
                == {"u": "admin", "p": s, "v": "1.16.1", "c": "boardtape", "f": "json"}
            ),
        ),
    ],
)
async def test_the_documented_media_server_examples_send_what_each_server_reads(
    tmp_path: Path,
    server: str,
    method: str,
    path: str,
    check: Callable[[httpx.Request, str], bool],
):
    """PLY-4: the page's Jellyfin, Plex and Navidrome settings, as written, are valid
    and send each server's refresh request with the secret where that server reads it."""
    seen: list[httpx.Request] = []

    def media_server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    secret = f"synthetic {server} key&x=1/2"  # characters that must not break the request
    example = documented_example(server)
    assert example["mode"] == "template"
    webhook = make_webhook(secret, **example)
    result = await deliver(webhook, CHANGES, tmp_path, media_server)
    assert result.delivered, result.detail
    (request,) = seen
    assert request.method == method
    assert (request.url.host, request.url.path) == ("192.168.1.20", path)
    assert check(request, secret), request
    assert request.content == b""
    assert HEADER_SIGNATURE not in request.headers


async def test_a_templated_request_without_a_body_sends_none(tmp_path: Path):
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204)

    webhook = make_webhook(None, mode="template", method="GET", url="http://media.lan/scan")
    assert (await deliver(webhook, (), tmp_path, server)).delivered
    (request,) = seen
    assert request.method == "GET" and request.content == b""
    assert "content-type" not in request.headers


async def test_a_secret_with_a_line_break_is_never_put_in_a_header(tmp_path: Path):
    seen: list[httpx.Request] = []
    webhook = make_webhook(
        "synthetic\r\nX-Injected: yes", mode="template", headers={"X-Token": "${secret}"}
    )
    result = await deliver(webhook, (), tmp_path, lambda r: seen.append(r) or httpx.Response(200))
    assert not result.delivered and not result.retryable
    assert "line break" in (result.detail or "")
    assert seen == []


# ---------------------------------------------------------------- answers


@pytest.mark.parametrize(
    ("status", "headers", "delivered", "retryable", "retry_after_ms"),
    [
        (200, {}, True, False, None),
        (202, {}, True, False, None),
        (302, {"location": "http://elsewhere.example.test/"}, False, False, None),
        (400, {}, False, False, None),
        (401, {}, False, False, None),
        (404, {}, False, False, None),
        (408, {}, False, True, None),
        (429, {"retry-after": "30"}, False, True, 30_000),
        (429, {"retry-after": "999999"}, False, True, 3_600_000),
        (500, {}, False, True, None),
        (503, {"retry-after": formatdate(NOW + 120, usegmt=True)}, False, True, 120_000),
        (503, {"retry-after": "soon"}, False, True, None),
    ],
)
async def test_each_answer_is_reported(
    tmp_path: Path,
    status: int,
    headers: dict[str, str],
    delivered: bool,
    retryable: bool,
    retry_after_ms: int | None,
):
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, headers=headers)

    webhook = make_webhook()
    result = await deliver(webhook, CHANGES, tmp_path, server)
    assert (result.delivered, result.retryable) == (delivered, retryable)
    assert result.retry_after_ms == retry_after_ms
    assert len(seen) == 1  # a redirect is never followed (SEC-5)
    assert f"HTTP {status}" in (result.detail or "")


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize(
    ("secret", "config", "says"),
    [
        (SECRET, {}, "check the secret."),
        (
            SECRET,
            {"mode": "template", "headers": {"X-Token": "${secret}"}},
            "check the secret.",
        ),
        (
            None,
            {"mode": "template", "url": f"{URL}?key=synthetic-key"},
            "the request uses no secret",
        ),
        # One is set, but nothing sends it.
        (SECRET, {"mode": "template"}, "the request uses no secret"),
    ],
    # SECRET is random, and a test's name must be the same in every process.
    ids=["signed", "template-sends-it", "template-without-one", "template-does-not-send-it"],
)
async def test_a_refused_request_blames_the_secret_only_if_it_sent_one(
    tmp_path: Path, status: int, secret: str | None, config: dict[str, Any], says: str
):
    """CFG-11, #619: an unset or unused secret is not something to check."""
    result = await deliver(
        make_webhook(secret, **config), CHANGES, tmp_path, lambda _: httpx.Response(status)
    )
    assert not result.delivered and not result.retryable
    assert f"answered HTTP {status}" in (result.detail or "")
    assert says in (result.detail or "")
    assert "synthetic-key" not in (result.detail or "")


async def test_a_timeout_is_retryable(tmp_path: Path):
    def server(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    result = await deliver(make_webhook(timeout_seconds=2), CHANGES, tmp_path, server)
    assert not result.delivered and result.retryable
    assert result.detail == "http://192.0.2.10:8096 did not answer within 2 seconds."


async def test_a_detail_never_names_the_path_or_the_query(tmp_path: Path):
    """A template's path or query can hold the secret: a detail names the origin only."""
    secret = f"synthetic-query-{secrets.token_hex(12)}"

    def server(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)

    webhook = make_webhook(
        secret, mode="template", url="https://media.example.test/hooks/abc?api_key=${secret}"
    )
    result = await deliver(webhook, CHANGES, tmp_path, server)
    assert result.retryable
    assert result.detail == "https://media.example.test could not be reached (ConnectError)."


async def test_health_sends_nothing():
    webhook = make_webhook()
    health = await webhook.health()
    assert health.status == "ok"
    assert health.message == "Sends signed JSON to http://192.0.2.10:8096."
    template = make_webhook(None, mode="template", method="GET", url="https://[fd00::7]/scan")
    assert (
        await template.health()
    ).message == "Sends a templated GET request to https://[fd00::7]."


# ---------------------------------------------------------------- settings (SEC-5)


def refused(**config: Any) -> str:
    with pytest.raises(ValidationError) as caught:
        WebhookConfig.model_validate(config)
    return str(caught.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.20:4533/hook",
        "http://10.0.0.5/hook",
        "http://[fd00::7]:8096/hook",
        "http://jellyfin.local/hook",
        "http://localhost:8123/api/webhook/synthetic",
        "https://media.example.test/hooks/boardtape?source=boardtape",
    ],
)
def test_private_and_public_addresses_are_accepted(url: str):
    assert WebhookConfig.model_validate({"url": url, "secret": SECRET}).url == url


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"url": "ftp://192.0.2.10/hook"}, "http or https"),
        ({"url": "192.0.2.10/hook"}, "absolute http or https URL"),
        ({"url": "http:///hook"}, "must name a host"),
        ({"url": "http://user:pass@192.0.2.10/hook"}, "user name or password"),
        ({"url": "http://192.0.2.10/hook#part"}, "fragment"),
        ({"url": "http://bad_host!/hook"}, "not a host name"),
        ({"url": "http://192.0.2.10:99999/hook"}, "not valid"),
        ({"url": URL, "secret": "too short"}, "at least 16 characters"),
        ({"url": URL}, "at least 16 characters"),
        ({"mode": "template", "url": "http://${secret}.example.test/"}, "only in its path"),
        ({"mode": "template", "url": "http://192.0.2.10:${count}/"}, "only in its path"),
        ({"mode": "template", "url": "http://192.0.2.10/${unknown}"}, "unknown variable"),
        ({"mode": "template", "url": "http://192.0.2.10/$"}, "'$$'"),
        ({"mode": "template", "url": URL, "body": "${nope}"}, "unknown variable"),
        ({"mode": "template", "url": URL, "headers": {"Bad Name": "x"}}, "not a header name"),
        ({"mode": "template", "url": URL, "headers": {"Host": "x"}}, "set by Boardtape"),
        ({"mode": "template", "url": URL, "headers": {"X-A": "a\r\nb"}}, "line break"),
        ({"mode": "template", "url": URL, "headers": {"X-A": "1", "x-a": "2"}}, "given twice"),
        ({"mode": "template", "url": URL, "headers": {"X-T": "${secret}"}}, "must be set"),
        ({"mode": "template", "url": "http://192.0.2.10/?k=${secret}"}, "must be set"),
        ({"mode": "template", "url": URL, "method": "DELETE"}, "method"),
        ({"url": URL, "secret": SECRET, "timeout_seconds": 0}, "greater than 0"),
        ({"url": URL, "secret": SECRET, "extra": 1}, "Extra inputs"),
    ],
)
def test_settings_that_would_reach_elsewhere_or_fail_are_refused(
    config: dict[str, Any], message: str
):
    assert message in refused(**config)


def test_the_secret_is_a_secret_field():
    """It is stored encrypted and never shown (CFG-6), in either mode."""
    from boardtape.plugins.instances import secret_fields

    assert secret_fields(WebhookConfig) == ("secret",)
    config = WebhookConfig.model_validate({"url": URL, "secret": SECRET})
    assert isinstance(config.secret, SecretStr)
    assert SECRET not in repr(config)
    template = WebhookConfig.model_validate({"mode": "template", "url": URL})
    assert template.secret is None


# ------------------------------------------------- the documented receiver


async def test_the_documented_receiver_accepts_a_delivery_and_refuses_a_replay(tmp_path: Path):
    """PLY-3: the documentation says how to verify a delivery, and what it says works."""
    blocks = re.findall(r"```python\n(.*?)```", PAGE.read_text("utf-8"), re.S)
    (code,) = [block for block in blocks if "def accept(" in block]
    namespace: dict[str, Any] = {}
    exec(compile(code, PAGE.name, "exec"), namespace)
    accept = namespace["accept"]

    sent: list[httpx.Request] = []
    webhook = make_webhook()
    webhook.clock = time.time
    ctx = connect(webhook, tmp_path, lambda request: sent.append(request) or httpx.Response(204))
    assert (await webhook.notify(CHANGES, ctx)).delivered
    (request,) = sent
    assert len(accept(request.headers, request.content, SECRET)["changes"]) == len(CHANGES)
    with pytest.raises(ValueError, match="replayed"):
        accept(request.headers, request.content, SECRET)
    with pytest.raises(ValueError, match="bad signature"):
        accept(request.headers, request.content + b" ", SECRET)
