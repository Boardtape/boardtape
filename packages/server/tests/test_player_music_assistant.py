# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The Music Assistant player (work package 6.3; PLY-5, PLY-6).

The player runs the SDK's player contract suite against a stand-in Music
Assistant that answers from a recorded exchange (``music_assistant_standin``),
in memory or, in a few tests, over a real WebSocket on ``127.0.0.1``. Nothing
reaches beyond the machine. All data is synthetic, the token included.
"""

from __future__ import annotations

import base64
import json
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from music_assistant_standin import StandIn, loopback, sent_in
from pydantic import ValidationError

from boardtape.builtin.player_music_assistant import (
    CLIENT_SCHEMA_VERSION,
    MIN_SCHEMA_VERSION,
    LibrarySource,
    MusicAssistant,
    MusicAssistantConfig,
)
from boardtape_sdk import HealthStatus, NotifyResult, PluginContext, PluginError
from boardtape_sdk.testing import FakeJobContext, FakePluginContext, FakeSecrets
from boardtape_sdk.testing.contracts import PlayerAdapterContract

#: Made for each run, so no fixture holds anything that looks like a credential.
TOKEN = f"synthetic-ma-{secrets.token_hex(12)}"
URL = "http://192.0.2.20:8095"
SOURCE = "filesystem_local--SynthSet1"
SOURCE_NAME = "Filesystem (local disk) [boardtape-sets]"
NOW = 1_797_700_000.0
CHANGES = tuple(PlayerAdapterContract().sample_changes())


def make_player(
    stand_in: StandIn | None = None,
    *,
    token: str = TOKEN,
    url: str = URL,
    library_source: str | None = SOURCE,
    context: FakePluginContext | None = None,
    **config: Any,
) -> MusicAssistant:
    """A player built as the server builds one: validated settings, the token apart."""
    validated = MusicAssistantConfig.model_validate(
        {"url": url, "library_source": library_source, "token": token, **config}
    )
    context = context or FakePluginContext()
    context.secrets = FakeSecrets({"token": token})
    player = MusicAssistant(validated, context)
    if stand_in is not None:
        player.connect = stand_in.connect
    player.clock = lambda: NOW
    player.scan_poll = 0
    return player


@pytest.fixture
def stand_in() -> StandIn:
    return StandIn(TOKEN)


@pytest.fixture
def ctx(tmp_path: Path) -> FakeJobContext:
    return FakeJobContext(workdir=tmp_path)


def jwt(exp: float) -> str:
    """A token shaped like Music Assistant's, a JWT, with this expiry and no real signature."""

    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'HS256'})}.{part({'exp': int(exp), 'sub': 'synthetic'})}.c3ludGhldGlj"


# ---------------------------------------------------------------- the contract


class TestMusicAssistantContract(PlayerAdapterContract):
    async def make_player(self, tmp_path: Path, context: PluginContext) -> MusicAssistant:
        assert isinstance(context, FakePluginContext)
        return make_player(StandIn(TOKEN), context=context)

    async def make_unreachable_player(
        self, tmp_path: Path, context: PluginContext
    ) -> MusicAssistant:
        assert isinstance(context, FakePluginContext)
        down = StandIn(TOKEN)
        down.down = True
        return make_player(down, context=context)


# ---------------------------------------------------------------- a delivery (PLY-5)


async def test_a_delivery_is_the_recorded_exchange(stand_in: StandIn, ctx: FakeJobContext):
    result = await make_player(stand_in).notify(CHANGES, ctx)
    assert result == NotifyResult(
        delivered=True, detail=f"Music Assistant 2.10.16 is rescanning {SOURCE_NAME}."
    )
    # The recording was made before the player looked for a scan that is running.
    assert [
        {k: v for k, v in m.items() if k != "message_id"}
        for m in stand_in.received
        if m["command"] != "tasks/get"
    ] == sent_in("delivery")
    assert stand_in.unrecorded == []
    assert stand_in.urls == ["ws://192.0.2.20:8095/ws"]


async def test_the_rescan_is_scoped_to_the_chosen_source_and_every_media_type(
    stand_in: StandIn, ctx: FakeJobContext
):
    await make_player(stand_in).notify(CHANGES, ctx)
    (sync,) = [m for m in stand_in.received if m["command"] == "music/sync"]
    # No media_types: a Music folder and an Audiobooks folder are both rescanned.
    assert sync["args"] == {"providers": [SOURCE]}


async def test_a_test_notification_sends_the_same_rescan(stand_in: StandIn, ctx: FakeJobContext):
    result = await make_player(stand_in).notify((), ctx)
    assert result.delivered
    assert stand_in.commands() == ["auth", "music/sync", "providers"]


def scan_of(media_type: str) -> str:
    return f"music_sync_{SOURCE}_{media_type}"


@pytest.mark.parametrize(
    "scans",
    [
        pytest.param({"audiobook": 3}, id="audiobooks"),
        pytest.param({"track": 3}, id="music without playlists"),
    ],
)
async def test_a_rescan_waits_for_the_scan_that_is_running(
    stand_in: StandIn, ctx: FakeJobContext, scans: dict[str, int]
):
    """Music Assistant drops a rescan sent during a scan, and answers it as usual."""
    stand_in.scans = {scan_of(media_type): looks for media_type, looks in scans.items()}
    result = await make_player(stand_in).notify(CHANGES, ctx)
    assert result.delivered, result.detail
    assert stand_in.commands().count("music/sync") == 1
    assert stand_in.rescans == 1, "the rescan was sent during the scan, and dropped"


@pytest.mark.parametrize("running", ["track", "playlist"])
async def test_a_source_with_another_scan_to_come_is_not_waited_for(
    stand_in: StandIn, ctx: FakeJobContext, running: str
):
    """A Music folder is scanned twice, one scan at a time: the later one finds the files."""
    stand_in.scans = {scan_of("track"): 0, scan_of("playlist"): 0, scan_of(running): 1_000_000}
    player = make_player(stand_in)
    player.scan_wait = 0
    result = await player.notify(CHANGES, ctx)
    assert result.delivered, result.detail
    assert stand_in.rescans == 1


async def test_a_scan_that_outlasts_the_wait_is_retryable(stand_in: StandIn, ctx: FakeJobContext):
    stand_in.scans = {scan_of("audiobook"): 1_000_000}
    player = make_player(stand_in)
    player.scan_wait = 0
    result = await player.notify(CHANGES, ctx)
    assert not result.delivered and result.retryable
    assert f"Music Assistant 2.10.16 is still scanning {SOURCE_NAME}" in (result.detail or "")
    assert "music/sync" not in stand_in.commands()


async def test_a_scan_that_cannot_be_looked_up_does_not_stop_the_rescan(
    stand_in: StandIn, ctx: FakeJobContext
):
    stand_in.errors["tasks/get"] = (22, "This command requires the system.read scope")
    assert (await make_player(stand_in).notify(CHANGES, ctx)).delivered
    assert stand_in.rescans == 1


async def test_a_test_notification_does_not_wait_for_a_scan(stand_in: StandIn, ctx: FakeJobContext):
    """Nothing was published, and whoever asked for it waits for the answer (PLY-7)."""
    stand_in.scans = {scan_of("audiobook"): 1_000_000}
    player = make_player(stand_in)
    player.scan_wait = 0
    assert (await player.notify((), ctx)).delivered


async def test_each_delivery_opens_its_own_connection(stand_in: StandIn, ctx: FakeJobContext):
    player = make_player(stand_in)
    for change in CHANGES[:2]:
        assert (await player.notify((change,), ctx)).delivered
    assert len(stand_in.urls) == 2


async def test_partial_answers_are_put_together(stand_in: StandIn, ctx: FakeJobContext):
    stand_in.partial = True
    result = await make_player(stand_in).notify(CHANGES, ctx)
    assert result.detail == f"Music Assistant 2.10.16 is rescanning {SOURCE_NAME}."


async def test_no_source_chosen_rescans_nothing(stand_in: StandIn, ctx: FakeJobContext):
    result = await make_player(stand_in, library_source=None).notify(CHANGES, ctx)
    assert not result.delivered and not result.retryable
    assert "No Music Assistant library source is chosen" in (result.detail or "")
    assert stand_in.urls == []


# ---------------------------------------------------------------- failures


Setup = Callable[[StandIn], None]


def _wrong_role(s: StandIn) -> None:
    s.errors["music/sync"] = (22, "This command requires the library.manage scope")


def _gone(s: StandIn) -> None:
    s.providers = [p for p in s.providers if p["instance_id"] != SOURCE]


def _busy(s: StandIn) -> None:
    s.errors["music/sync"] = (24, "Resource busy")


def _unavailable(s: StandIn) -> None:
    for p in s.providers:
        if p["instance_id"] == SOURCE:
            p["available"] = False


def _old(s: StandIn) -> None:
    s.server_info["schema_version"] = MIN_SCHEMA_VERSION - 1
    s.server_info["server_version"] = "2.9.0"


def _too_new(s: StandIn) -> None:
    s.server_info["min_supported_schema_version"] = CLIENT_SCHEMA_VERSION + 1
    s.server_info["server_version"] = "3.0.0"


def _not_music_assistant(s: StandIn) -> None:
    s.server_info = {"type": "auth_required", "ha_version": "2026.12.2"}


def _setup_required(s: StandIn) -> None:
    s.server_info = {"message_id": "connection", "error_code": 503, "details": "Setup required"}


def _unknown_command(s: StandIn) -> None:
    s.errors["music/sync"] = (12, "Invalid command: music/sync")


def _closes(s: StandIn) -> None:
    s.close_on = "music/sync"


def _down(s: StandIn) -> None:
    s.down = True


def _case_id(value: object) -> str | None:
    """Name the token in a test's id: it is random, and ``pytest -n`` needs stable ids."""
    return "TOKEN" if value == TOKEN else None


@pytest.mark.parametrize(
    ("setup", "token", "retryable", "says"),
    [
        (_down, TOKEN, True, "could not be reached (ConnectionRefusedError)"),
        (_closes, TOKEN, True, "closed the connection"),
        (_busy, TOKEN, True, "refused music/sync with error 24 (Resource busy)"),
        (_unavailable, TOKEN, True, f"library source {SOURCE_NAME} is not available"),
        (None, "synthetic-not-the-token", False, "token is invalid or has expired"),
        (_wrong_role, TOKEN, False, "not an administrator"),
        (_gone, TOKEN, False, f"has no library source {SOURCE}"),
        (_old, TOKEN, False, "2.9.0 is older than the oldest version Boardtape supports"),
        (_too_new, TOKEN, False, "3.0.0 no longer supports this version"),
        (_not_music_assistant, TOKEN, False, "did not introduce itself as Music Assistant"),
        (_setup_required, TOKEN, False, "refused the connection (Setup required)"),
        (_unknown_command, TOKEN, False, "does not know the command music/sync"),
    ],
    ids=_case_id,
)
async def test_a_delivery_that_fails_says_why(
    stand_in: StandIn,
    ctx: FakeJobContext,
    setup: Setup | None,
    token: str,
    retryable: bool,
    says: str,
):
    if setup is not None:
        setup(stand_in)
    player = make_player(stand_in)
    player.context = FakePluginContext(secrets=FakeSecrets({"token": token}))
    result = await player.notify(CHANGES, ctx)
    assert not result.delivered
    assert result.retryable is retryable, result.detail
    assert says in (result.detail or "")
    assert TOKEN not in (result.detail or "") and token not in (result.detail or "")


async def test_a_refused_token_says_which_token_to_make(stand_in: StandIn, ctx: FakeJobContext):
    player = make_player(stand_in)
    player.context = FakePluginContext(secrets=FakeSecrets({"token": "synthetic-other"}))
    result = await player.notify(CHANGES, ctx)
    detail = result.detail or ""
    assert "Music Assistant's own interface" in detail
    assert "A Home Assistant token does not work" in detail
    assert stand_in.commands() == ["auth"]  # nothing is sent after a refused token


async def test_a_server_that_does_not_answer_times_out(stand_in: StandIn, ctx: FakeJobContext):
    stand_in.silent = True
    result = await make_player(stand_in, timeout_seconds=0.05).notify(CHANGES, ctx)
    assert not result.delivered and result.retryable
    assert result.detail == (
        "Music Assistant at ws://192.0.2.20:8095 did not answer within 0.05 seconds. "
        "Check that it is running and reachable from Boardtape."
    )


# ---------------------------------------------------------------- the sources (PLY-6)


async def test_the_library_sources_are_the_file_based_ones(stand_in: StandIn):
    sources = await make_player(stand_in).library_sources()
    assert sources == [
        LibrarySource(
            id="filesystem_local--SynthBk03",
            name="Filesystem (local disk) [boardtape-books]",
            domain="filesystem_local",
            available=True,
            content_type="audiobooks",
            folders=[],
            chosen=False,
        ),
        LibrarySource(
            id="filesystem_local--SynthOth2",
            name="Filesystem (local disk) [boardtape-other]",
            domain="filesystem_local",
            available=True,
            content_type="music",
            folders=["Synthetic Album 001"],
            chosen=False,
        ),
        LibrarySource(
            id=SOURCE,
            name=SOURCE_NAME,
            domain="filesystem_local",
            available=True,
            content_type="music",
            folders=["Synthetic Performer Alpha", "Synthetic Performer Beta", "Unknown Artist"],
            chosen=True,
        ),
    ]
    assert stand_in.unrecorded == []
    assert [{k: v for k, v in m.items() if k != "message_id"} for m in stand_in.received] == (
        sent_in("sources")
    )


async def test_the_sources_can_be_listed_before_one_is_chosen(stand_in: StandIn):
    sources = await make_player(stand_in, library_source=None).library_sources()
    assert len(sources) == 3 and not any(s.chosen for s in sources)


async def test_a_source_without_its_details_is_still_listed(stand_in: StandIn):
    stand_in.errors["config/providers/get_value"] = (999, "no such value")
    stand_in.errors["music/browse"] = (15, "Invalid provider ID")
    sources = await make_player(stand_in).library_sources()
    assert [(s.content_type, s.folders) for s in sources] == [(None, [])] * 3


@pytest.mark.parametrize(
    ("setup", "token", "retryable", "says"),
    [
        (_down, TOKEN, True, "could not be reached"),
        (None, "synthetic-not-the-token", False, "token is invalid or has expired"),
        (_old, TOKEN, False, "older than the oldest version"),
    ],
    ids=_case_id,
)
async def test_sources_that_cannot_be_listed_raise_a_plugin_error(
    stand_in: StandIn, setup: Setup | None, token: str, retryable: bool, says: str
):
    if setup is not None:
        setup(stand_in)
    player = make_player(stand_in)
    player.context = FakePluginContext(secrets=FakeSecrets({"token": token}))
    with pytest.raises(PluginError) as raised:
        await player.library_sources()
    assert raised.value.code == "music_assistant.unavailable"
    assert raised.value.retryable is retryable
    assert says in raised.value.message and raised.value.hint


# ---------------------------------------------------------------- health


async def test_health_names_the_source_and_when_the_token_expires():
    token = jwt(NOW + 200 * 86400)
    stand_in = StandIn(token)
    health = await make_player(stand_in, token=token).health()
    assert health.status == HealthStatus.OK
    assert health.message == (
        "Connected to Music Assistant 2.10.16 at ws://192.0.2.20:8095. It rescans "
        f"{SOURCE_NAME} when Boardtape publishes. Its token expires on 2027-07-07."
    )


async def test_health_warns_of_a_token_about_to_expire():
    token = jwt(NOW + 5 * 86400)
    health = await make_player(StandIn(token), token=token).health()
    assert health.status == HealthStatus.WARN
    assert "expires on 2026-12-24: replace it before then" in (health.message or "")
    assert "Long-lived access tokens" in (health.hint or "")


async def test_health_says_when_a_refused_token_expired():
    token = jwt(NOW - 86400)
    player = make_player(StandIn("synthetic-the-servers-token"), token=token)
    health = await player.health()
    assert health.status == HealthStatus.FAIL
    assert health.message == (
        "The Music Assistant token is invalid or has expired. Its token expired on 2026-12-18."
    )


@pytest.mark.parametrize(
    ("setup", "library_source", "status", "says"),
    [
        (None, None, HealthStatus.WARN, "No library source is chosen"),
        (_gone, SOURCE, HealthStatus.FAIL, f"It has no library source {SOURCE}"),
        (_unavailable, SOURCE, HealthStatus.WARN, "is not available"),
        (_down, SOURCE, HealthStatus.FAIL, "could not be reached"),
    ],
)
async def test_health_reports_what_is_wrong(
    stand_in: StandIn, setup: Setup | None, library_source: str | None, status: str, says: str
):
    if setup is not None:
        setup(stand_in)
    health = await make_player(stand_in, library_source=library_source).health()
    assert health.status == status
    assert says in (health.message or "") and health.hint


async def test_health_is_not_a_delivery(stand_in: StandIn):
    await make_player(stand_in).health()
    assert "music/sync" not in stand_in.commands()


# ---------------------------------------------------------------- the settings


@pytest.mark.parametrize(
    ("url", "ws_url"),
    [
        ("http://192.0.2.20:8095", "ws://192.0.2.20:8095/ws"),
        ("http://192.0.2.20:8095/", "ws://192.0.2.20:8095/ws"),
        ("https://music.example.test", "wss://music.example.test/ws"),
        ("https://proxy.example.test/music/", "wss://proxy.example.test/music/ws"),
        ("ws://192.0.2.20:8095/ws", "ws://192.0.2.20:8095/ws"),
        ("wss://music.example.test", "wss://music.example.test/ws"),
        ("http://[2001:db8::20]:8095", "ws://[2001:db8::20]:8095/ws"),
        ("HTTP://Music.Example.Test.:8095", "ws://music.example.test:8095/ws"),
    ],
)
def test_the_address_becomes_the_websocket_address(url: str, ws_url: str):
    assert make_player(url=url).ws_url == ws_url


@pytest.mark.parametrize(
    ("config", "field", "says"),
    [
        ({"url": "ftp://192.0.2.20"}, "url", "http, https, ws or wss"),
        ({"url": "http://admin:pw@192.0.2.20:8095"}, "url", "user name or password"),
        ({"url": "http://192.0.2.20:8095/?token=x"}, "url", "query"),
        ({"url": "http://192.0.2.20:99999"}, "url", "not a valid address"),
        ({"url": "http:///ws"}, "url", "must name a host"),
        ({"url": "http://bad_host!:8095"}, "url", "not a host name"),
        ({"token": "  "}, "token", "blank"),
        ({"token": "two words"}, "token", "spaces"),
        ({"library_source": "   "}, "library_source", "blank"),
        ({"library_source": "filesystem_local--\x00"}, "library_source", "control"),
        ({"timeout_seconds": 0}, "timeout_seconds", "greater than 0"),
    ],
)
def test_settings_that_cannot_work_are_refused(config: dict[str, Any], field: str, says: str):
    values = {"url": URL, "token": TOKEN, **config}
    with pytest.raises(ValidationError) as raised:
        MusicAssistantConfig.model_validate(values)
    (error,) = raised.value.errors()
    assert error["loc"] == (field,) and says in error["msg"]
    assert TOKEN not in str(raised.value)


def test_the_token_is_required_and_secret():
    with pytest.raises(ValidationError) as raised:
        MusicAssistantConfig.model_validate({"url": URL})
    assert [e["loc"] for e in raised.value.errors()] == [("token",)]
    schema = MusicAssistantConfig.model_json_schema()
    assert schema["properties"]["token"]["writeOnly"] is True
    assert schema["required"] == ["url", "token"]


def test_wants_the_default_conventions():
    # A CUE sidecar beside the audio is what shows a set's tracks in a Music folder (PD-15).
    assert "cue_sidecar" in make_player().wants().renditions


# ---------------------------------------------------------------- a real WebSocket


async def test_a_delivery_over_a_real_websocket(stand_in: StandIn, ctx: FakeJobContext):
    async with loopback(stand_in) as address:
        player = make_player(url=address)  # the real open_connection
        result = await player.notify(CHANGES, ctx)
        sources = await player.library_sources()
    assert result.delivered, result.detail
    looks = ["tasks/get"] * 3
    assert stand_in.commands()[:6] == ["auth", *looks, "music/sync", "providers"]
    assert [s.id for s in sources if s.chosen] == [SOURCE]


async def test_an_address_that_is_not_music_assistants_is_not_retried(
    stand_in: StandIn, ctx: FakeJobContext
):
    async with loopback(stand_in) as address:
        result = await make_player(url=f"ws{address.removeprefix('http')}/api/websocket").notify(
            CHANGES, ctx
        )
    assert not result.delivered and not result.retryable
    assert "answered HTTP 404 instead of opening Music Assistant's WebSocket" in (
        result.detail or ""
    )
    assert "port 8095" in (result.detail or "")


async def test_a_closed_port_is_retryable(ctx: FakeJobContext):
    stand_in = StandIn(TOKEN)
    async with loopback(stand_in) as address:
        pass  # the server is gone once the block ends
    result = await make_player(url=address, timeout_seconds=2).notify(CHANGES, ctx)
    assert not result.delivered and result.retryable
    assert "could not be reached" in (result.detail or "")
