# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Music Assistant: a rescan of one library source, over its WebSocket API (PLY-5, PLY-6).

The protocol is the one the Music Assistant spike
(``docs/spikes/2026-12-music-assistant-sync.md``) found on Music Assistant
2.10.16. An instance holds the server's address (``url``), an administrator's
long-lived Music Assistant token (``token``, a secret) and the id of the
library source Boardtape publishes to (``library_source``, a provider instance
id such as ``filesystem_local--oyFC2Uu2``).

**A delivery** opens a WebSocket to ``<url>/ws``, reads the server's
information, which it sends unprompted, authenticates with the token, and
sends::

    {"message_id": "2", "command": "music/sync", "args": {"providers": ["<library_source>"]}}

with no ``media_types``, so that the rescan works whether the folder's content
type is *Music* or *Audiobooks*. Music Assistant answers at once with the
background tasks it started; Boardtape does not wait for the scan. A batch of
changes and a test notification (an empty batch, PLY-7) send the same rescan:
Music Assistant scans the whole source, not single files, and skips the files
that did not change.

**A scan that is already running.** Music Assistant starts no task that is
running already, and answers as usual. A *Music* folder has two tasks that each
scan all of it, tracks and playlists, and only one scan runs at a time, so one of
them is always still to come and finds the new files. An *Audiobooks* folder has
one, as has a *Music* folder with the import of playlists or tracks turned off: a
file published during its scan could stay unlisted until the next one, up to 12
hours later (seen on 2.11.2; 2.10.16 has the same code). Before a delivery the
player therefore asks for the source's scanning tasks (``tasks/get``) and, if there
is only one and it is running, waits for it to end, for at most :data:`SCAN_WAIT`
seconds. After that the delivery fails as retryable, and nothing is sent. A test
notification does not wait: nothing was published, and a person waits for its
answer.

Music Assistant starts nothing, without an error, for a source it does not
have. An answer with no tasks is therefore checked against its list of
sources, and reported as a source that is gone or not available.

**The sources** (PLY-6). :meth:`MusicAssistant.library_sources` lists the
file-based music sources (``filesystem_*``) from ``providers``, each with its
folder's content type and the names of its top-level folders, so that a person
can tell them apart: Music Assistant does not say which path a source reads.
``GET /api/v1/plugins/instances/{id}/library-sources`` serves it. Inside
Home Assistant, :mod:`.discovery` finds the Music Assistant app, so that its
address need not be typed either.

**Versions.** The server announces its API schema on connect. A server older
than :data:`MIN_SCHEMA_VERSION` (the schema of 2.10, the version the protocol
was checked on), or one that no longer supports a client of
:data:`CLIENT_SCHEMA_VERSION`, is refused with a message that says so.

**Results.** A connection that fails or times out, a closed connection, and
Music Assistant's "busy" and "unavailable" errors may succeed later, so they
are retryable. A token that is refused (error 23: it is invalid, has expired,
or is a Home Assistant token), a token without the administrator's
``library.manage`` scope (error 22), an address that is not Music Assistant's,
and a source that is gone are not: the settings need changing.

**Only the configured address.** Every connection goes to ``url``'s host and
port, never through a proxy from the environment, and never follows a
redirect. A private address is allowed, as for the webhook player.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import itertools
import json
import time
import unicodedata
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, ClassVar, Final, Protocol, cast
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus, InvalidURI

from boardtape_sdk import (
    DeliveryConventions,
    HealthStatus,
    JobContext,
    NotifyResult,
    PluginContext,
    PluginError,
    PluginHealth,
    PublishedChange,
    url_host,
)

from .._skeleton import BuiltinPlugin

__all__ = [
    "CLIENT_SCHEMA_VERSION",
    "MIN_SCHEMA_VERSION",
    "Connection",
    "Connector",
    "LibrarySource",
    "MusicAssistant",
    "MusicAssistantConfig",
    "open_connection",
]

#: The API schema this client was written for: Music Assistant 2.10.16's.
CLIENT_SCHEMA_VERSION: Final = 65
#: The oldest server schema accepted: the one the protocol was checked on.
MIN_SCHEMA_VERSION: Final = 65
#: Music Assistant's error codes this player tells apart (``music_assistant_models.errors``).
ERROR_PROVIDER_UNAVAILABLE: Final = 1
ERROR_INVALID_COMMAND: Final = 12
ERROR_RESOURCE_UNAVAILABLE: Final = 17
ERROR_AUTHENTICATION_REQUIRED: Final = 20
ERROR_AUTHENTICATION_FAILED: Final = 21
ERROR_INSUFFICIENT_PERMISSIONS: Final = 22
ERROR_INVALID_TOKEN: Final = 23
ERROR_RESOURCE_BUSY: Final = 24
ERROR_RATE_LIMITED: Final = 25
#: Errors after which the same command may succeed later.
RETRYABLE_ERRORS: Final = frozenset(
    {
        ERROR_PROVIDER_UNAVAILABLE,
        ERROR_RESOURCE_UNAVAILABLE,
        ERROR_RESOURCE_BUSY,
        ERROR_RATE_LIMITED,
    }
)
#: The media types whose sync task scans a folder: the first two each scan a *Music*
#: folder, the third an *Audiobooks* folder. The other tasks of a folder do nothing.
SCANNING_MEDIA_TYPES: Final = ("track", "playlist", "audiobook")
#: The longest a delivery waits for a scan that is already running, in seconds.
SCAN_WAIT: Final = 60.0
#: How long it waits between two looks at that scan, in seconds.
SCAN_POLL: Final = 1.0
#: The provider domains that read files, and so can hold Boardtape's library.
FILE_DOMAIN_PREFIX: Final = "filesystem_"
#: The most top-level folder names listed for one source.
MAX_FOLDERS: Final = 5
#: The largest message accepted from the server, in bytes.
MAX_MESSAGE: Final = 8 * 1024 * 1024
#: The longest stretch of Music Assistant's own error text passed on.
MAX_DETAILS: Final = 200
#: A health check warns when the token expires within this many days.
EXPIRY_WARNING_DAYS: Final = 30
#: Where Music Assistant listens unless the address says otherwise.
DEFAULT_PORT: Final = 8095
TOKEN_ADVICE: Final = (
    "Create a long-lived token in Music Assistant's own interface, as an administrator: "
    "Profile, Security, Long-lived access tokens. A Home Assistant token does not work."
)


# ------------------------------------------------------------------ the transport


class Connection(Protocol):
    """One WebSocket connection: what this player needs of ``websockets``' client."""

    async def send(self, message: str, /) -> None: ...

    async def recv(self) -> str | bytes: ...


#: Opens a connection to a URL, waiting at most the given seconds for the handshake.
type Connector = Callable[[str, float], AbstractAsyncContextManager[Connection]]


def open_connection(url: str, timeout: float) -> AbstractAsyncContextManager[Connection]:
    """A WebSocket to ``url``: no proxy from the environment, no redirect, no compression."""
    return cast(
        AbstractAsyncContextManager[Connection],
        connect(
            url,
            open_timeout=timeout,
            close_timeout=min(timeout, 5),
            proxy=None,
            compression=None,
            max_size=MAX_MESSAGE,
            user_agent_header=f"Boardtape/{MusicAssistant.version}",
        ),
    )


# ------------------------------------------------------------------ the settings


def _ws_url(url: str) -> str:
    """The WebSocket address for a Music Assistant address, which ``url`` must be.

    ``http://host:8095`` becomes ``ws://host:8095/ws``; a path is kept, for a
    server behind a reverse proxy, with ``ws`` appended. A ``ws`` or ``wss``
    URL with a path is used as it is. Raises ``ValueError`` for people.
    """
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"is not a valid address ({exc})") from None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https", "ws", "wss"):
        raise ValueError(
            "must be an http, https, ws or wss address, such as http://192.0.2.20:8095"
        )
    if parts.username is not None or parts.password is not None:
        raise ValueError("must not hold a user name or password: the token goes in its own field")
    if parts.query or parts.fragment:
        raise ValueError("must not have a query (?...) or a fragment (#...)")
    shown = (parts.hostname or "").removesuffix(".")
    if not shown:
        raise ValueError("must name a host")
    try:
        host = url_host(url.strip())
    except ValueError:
        raise ValueError(
            f"has a host that is not a host name or an IP address: {shown!r}"
        ) from None
    ws_scheme = {"http": "ws", "https": "wss"}.get(scheme, scheme)
    path = parts.path
    if scheme in ("http", "https") or path in ("", "/"):
        path = path.rstrip("/") + "/ws"
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    return urlunsplit((ws_scheme, netloc, path, "", ""))


def _plain(value: str, what: str) -> str:
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in value):
        raise ValueError(f"{what} must not hold control characters")
    return value


class MusicAssistantConfig(BaseModel):
    """The settings of a Music Assistant player instance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str = Field(
        title="Address",
        description=(
            "Music Assistant's address, as you open its interface: normally "
            f"http://<host>:{DEFAULT_PORT}. Boardtape connects to its WebSocket API at /ws."
        ),
        max_length=2048,
    )
    token: SecretStr = Field(
        description=(
            "A long-lived token of a Music Assistant administrator, created in Music "
            "Assistant's interface under Profile, Security. A Home Assistant token is not a "
            "Music Assistant token. Music Assistant's tokens expire after a year."
        ),
    )
    library_source: str | None = Field(
        title="Library source",
        default=None,
        description=(
            "The Music Assistant library source that reads the folder Boardtape publishes "
            "to: the id of one of the sources the library-sources route lists, such as "
            "filesystem_local--oyFC2Uu2. Until one is chosen, nothing is rescanned."
        ),
        min_length=1,
        max_length=255,
    )
    timeout_seconds: float = Field(
        title="Time limit in seconds",
        default=10,
        gt=0,
        le=60,
        description="How long to wait for each answer, in seconds.",
    )

    @field_validator("url")
    @classmethod
    def _check_url(cls, url: str) -> str:
        _ws_url(_plain(url, "the address"))
        return url

    @field_validator("library_source")
    @classmethod
    def _check_source(cls, value: str | None) -> str | None:
        if value is not None:
            value = _plain(value.strip(), "the library source")
            if not value:
                raise ValueError("must not be blank")
        return value

    @field_validator("token")
    @classmethod
    def _check_token(cls, token: SecretStr) -> SecretStr:
        value = token.get_secret_value()
        if not value.strip():
            raise ValueError("must not be blank")
        if any(ch.isspace() for ch in value):
            raise ValueError("must not hold spaces or line breaks: paste the token alone")
        return token


# ------------------------------------------------------------------ the results


class LibrarySource(BaseModel):
    """A Music Assistant library source that Boardtape can publish to (PLY-6)."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(description="Music Assistant's id for it: the value of ``library_source``.")
    name: str = Field(
        description="Its name in Music Assistant. With several folders, it ends with the "
        "folder's name in brackets."
    )
    domain: str = Field(description="The kind of source, such as filesystem_local.")
    available: bool = Field(description="Whether Music Assistant has it loaded and working.")
    content_type: str | None = Field(
        description="What Music Assistant files it as: music, audiobooks, podcasts or "
        "sound_effects; null when it does not say. Boardtape recommends music."
    )
    folders: list[str] = Field(
        description=f"The names of its first {MAX_FOLDERS} top-level folders, to tell it "
        "from the others."
    )
    chosen: bool = Field(description="Whether this instance rescans it.")


class _Failure(Exception):
    """A step that failed; the message and hint are for people."""

    def __init__(self, message: str, hint: str | None = None, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.retryable = retryable

    @property
    def detail(self) -> str:
        return f"{self.message} {self.hint}" if self.hint else self.message

    def as_plugin_error(self) -> PluginError:
        return PluginError(
            "music_assistant.unavailable", self.message, hint=self.hint, retryable=self.retryable
        )


class _ApiError(Exception):
    """An error answer from Music Assistant."""

    def __init__(self, command: str, code: int | None, details: str) -> None:
        super().__init__(f"{command}: {code} {details}")
        self.command = command
        self.code = code
        self.details = details


def _details(text: object) -> str:
    """Music Assistant's own error text, one line and short."""
    line = " ".join(str(text or "").split())
    return line if len(line) <= MAX_DETAILS else line[: MAX_DETAILS - 3] + "..."


def _token_expiry(token: str) -> dt.datetime | None:
    """When a JWT says it expires (its ``exp``), read without checking it; None if unknown."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        exp = payload["exp"]
        if isinstance(exp, bool) or not isinstance(exp, int | float):
            return None
        return dt.datetime.fromtimestamp(exp, dt.UTC)
    except (ValueError, KeyError, TypeError, OverflowError, OSError):
        return None


# ------------------------------------------------------------------ the session


class _Session:
    """One authenticated conversation with Music Assistant."""

    def __init__(self, connection: Connection, timeout: float) -> None:
        self.connection = connection
        self.timeout = timeout
        self.ids = itertools.count(1)
        self.server: dict[str, Any] = {}

    @property
    def version(self) -> str:
        return str(self.server.get("server_version") or "(version unknown)")

    async def receive(self) -> dict[str, Any]:
        async with asyncio.timeout(self.timeout):
            raw = await self.connection.recv()
        try:
            message = json.loads(raw)
        except ValueError:
            message = None
        if not isinstance(message, dict):
            raise _Failure(
                "Music Assistant sent a message that is not a JSON object.",
                "Check that the address is Music Assistant's.",
            )
        return cast(dict[str, Any], message)

    async def call(self, command: str, args: dict[str, Any] | None = None) -> Any:
        """Send ``command`` and return its result; raises ``_ApiError`` for an error answer."""
        message_id = str(next(self.ids))
        message = {"message_id": message_id, "command": command, "args": args or {}}
        await self.connection.send(json.dumps(message, ensure_ascii=False))
        parts: list[Any] = []
        while True:
            reply = await self.receive()
            if str(reply.get("message_id")) != message_id:
                continue  # an event, or the answer to something else
            if "error_code" in reply:
                code = reply.get("error_code")
                raise _ApiError(
                    command,
                    code if isinstance(code, int) and not isinstance(code, bool) else None,
                    _details(reply.get("details")),
                )
            result = reply.get("result")
            if reply.get("partial"):
                parts.extend(result if isinstance(result, list) else [])
                continue
            if parts:
                return parts + (result if isinstance(result, list) else [])
            return result


# ------------------------------------------------------------------ the player


class MusicAssistant(BuiltinPlugin):
    """Rescans one Music Assistant library source when Boardtape publishes (see the module)."""

    id: ClassVar[str] = "music_assistant"
    config_model: ClassVar[type[BaseModel]] = MusicAssistantConfig

    def __init__(self, config: BaseModel, context: PluginContext) -> None:
        super().__init__(config, context)
        self.settings: MusicAssistantConfig = (
            config
            if isinstance(config, MusicAssistantConfig)
            else MusicAssistantConfig.model_validate(config.model_dump())
        )
        self.ws_url: str = _ws_url(self.settings.url)
        #: What it contacts (ADR-0028): its server, through a WebSocket of its own,
        #: which the core does not check.
        self.hosts: frozenset[str] = frozenset({url_host(self.ws_url)})
        split = urlsplit(self.ws_url)
        #: The address people are shown: the scheme, host and port, never the path.
        self.address: str = f"{split.scheme}://{split.netloc}"
        #: Opens the WebSocket; tests replace it with a stand-in server.
        self.connect: Connector = open_connection
        #: The clock a token's expiry is compared with, in Unix seconds; tests replace it.
        self.clock: Callable[[], float] = time.time
        #: How long to wait for a running scan, and between two looks; tests replace them.
        self.scan_wait: float = SCAN_WAIT
        self.scan_poll: float = SCAN_POLL

    # ------------------------------------------------------------ the protocol

    def wants(self) -> DeliveryConventions:
        return DeliveryConventions()

    async def notify(self, changes: Sequence[PublishedChange], ctx: JobContext) -> NotifyResult:
        """Rescan the library source; an empty batch is a test notification (PLY-7)."""
        source = self.settings.library_source
        if source is None:
            return NotifyResult(
                delivered=False,
                detail="No Music Assistant library source is chosen, so nothing was rescanned. "
                "Choose the one that reads Boardtape's library folder.",
            )
        try:
            async with self._session() as session:
                if changes:
                    await self._wait_for_running_scan(session, source)
                tasks = await self._call(session, "music/sync", {"providers": [source]})
                if not isinstance(tasks, list):
                    raise _Failure(
                        f"Music Assistant {session.version} answered music/sync in a way "
                        "Boardtape does not understand.",
                        "Check that the address is Music Assistant's.",
                    )
                if not tasks:
                    raise await self._why_nothing_started(session, source)
                name = await self._source_name(session, source)
                return NotifyResult(
                    delivered=True,
                    detail=f"Music Assistant {session.version} is rescanning {name}.",
                )
        except _Failure as failure:
            return NotifyResult(delivered=False, retryable=failure.retryable, detail=failure.detail)

    async def health(self) -> PluginHealth:
        """Connects, authenticates, and checks that the chosen source is there."""
        expiry = self._expiry_note()
        try:
            async with self._session() as session:
                return await self._health(session, expiry)
        except _Failure as failure:
            message = failure.message
            if expiry is not None and expiry[0] == HealthStatus.FAIL:
                message = f"{message} {expiry[1]}"
            return PluginHealth(status=HealthStatus.FAIL, message=message, hint=failure.hint)

    async def _health(self, session: _Session, expiry: tuple[str, str] | None) -> PluginHealth:
        connected = f"Connected to Music Assistant {session.version} at {self.address}."
        source = self.settings.library_source
        if source is None:
            return PluginHealth(
                status=HealthStatus.WARN,
                message=f"{connected} No library source is chosen, so nothing is rescanned.",
                hint="Choose the library source that reads Boardtape's library folder.",
            )
        found = next(
            (p for p in await self._providers(session) if p.get("instance_id") == source), None
        )
        if found is None:
            return PluginHealth(
                status=HealthStatus.FAIL,
                message=f"{connected} It has no library source {source}.",
                hint="Choose the library source again: it may have been removed and added "
                "again under a new id.",
            )
        name = str(found.get("name") or source)
        if not found.get("available", True):
            return PluginHealth(
                status=HealthStatus.WARN,
                message=f"{connected} Its library source {name} is not available.",
                hint="Check the source in Music Assistant's settings.",
            )
        message = f"{connected} It rescans {name} when Boardtape publishes."
        if expiry is None:
            return PluginHealth(status=HealthStatus.OK, message=message)
        status, note = expiry
        return PluginHealth(
            status=status,
            message=f"{message} {note}",
            hint=TOKEN_ADVICE if status != HealthStatus.OK else None,
        )

    async def library_sources(self) -> list[LibrarySource]:
        """The file-based library sources Music Assistant has (PLY-6).

        Raises :class:`PluginError` (``music_assistant.unavailable``) when
        Music Assistant cannot be reached or refuses, with a message and hint
        for people.
        """
        try:
            async with self._session() as session:
                found: list[LibrarySource] = []
                for provider in await self._providers(session):
                    instance_id = provider.get("instance_id")
                    domain = str(provider.get("domain") or "")
                    if not isinstance(instance_id, str) or not domain.startswith(
                        FILE_DOMAIN_PREFIX
                    ):
                        continue
                    found.append(
                        LibrarySource(
                            id=instance_id,
                            name=str(provider.get("name") or instance_id),
                            domain=domain,
                            available=bool(provider.get("available", True)),
                            content_type=await self._content_type(session, instance_id),
                            folders=await self._folders(session, instance_id),
                            chosen=instance_id == self.settings.library_source,
                        )
                    )
        except _Failure as failure:
            raise failure.as_plugin_error() from None
        return sorted(found, key=lambda s: (s.name.casefold(), s.id))

    # ------------------------------------------------------------ the conversation

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[_Session]:
        """Connect, read the server's information, check its schema, and authenticate."""
        timeout = self.settings.timeout_seconds
        try:
            async with self.connect(self.ws_url, timeout) as connection:
                session = _Session(connection, timeout)
                session.server = await session.receive()
                self._check_server(session)
                await self._authenticate(session)
                yield session
        except _Failure:
            raise
        except TimeoutError:
            raise _Failure(
                f"Music Assistant at {self.address} did not answer within {timeout:g} seconds.",
                "Check that it is running and reachable from Boardtape.",
                retryable=True,
            ) from None
        except InvalidStatus as exc:
            status = exc.response.status_code
            raise _Failure(
                f"{self.address} answered HTTP {status} instead of opening Music Assistant's "
                "WebSocket.",
                f"Check that the address is Music Assistant's, normally on port {DEFAULT_PORT}, "
                "and not Home Assistant's.",
                retryable=status >= 500,
            ) from None
        except ConnectionClosed:
            raise _Failure(
                f"Music Assistant at {self.address} closed the connection.",
                "Check that it is running, then try again.",
                retryable=True,
            ) from None
        except (InvalidURI, InvalidHandshake) as exc:
            raise _Failure(
                f"{self.address} did not open a WebSocket ({type(exc).__name__}).",
                "Check that the address is Music Assistant's.",
            ) from None
        except OSError as exc:
            # Name only the kind of failure: the text may hold the address's path.
            raise _Failure(
                f"Music Assistant at {self.address} could not be reached ({type(exc).__name__}).",
                "Check that it is running and that the address is right.",
                retryable=True,
            ) from None

    def _check_server(self, session: _Session) -> None:
        info = session.server
        if "error_code" in info:
            said = _details(info.get("details"))
            raise _Failure(
                f"Music Assistant at {self.address} refused the connection"
                + (f" ({said})." if said else "."),
                "Finish Music Assistant's own setup, then try again.",
            )
        schema = info.get("schema_version")
        oldest_client = info.get("min_supported_schema_version")
        if "server_id" not in info or not isinstance(schema, int):
            raise _Failure(
                f"{self.address} did not introduce itself as Music Assistant does.",
                "Check that the address is Music Assistant's.",
            )
        if schema < MIN_SCHEMA_VERSION:
            raise _Failure(
                f"Music Assistant {session.version} is older than the oldest version Boardtape "
                f"supports, 2.10 (API schema {schema}, and Boardtape needs "
                f"{MIN_SCHEMA_VERSION}).",
                "Update Music Assistant.",
            )
        if isinstance(oldest_client, int) and oldest_client > CLIENT_SCHEMA_VERSION:
            raise _Failure(
                f"Music Assistant {session.version} no longer supports this version of "
                f"Boardtape's client (API schema {CLIENT_SCHEMA_VERSION}; it needs "
                f"{oldest_client} or later).",
                "Update Boardtape.",
            )

    async def _authenticate(self, session: _Session) -> None:
        token = self.context.secrets.get("token")
        if not token:
            raise _Failure("No Music Assistant token is set.", TOKEN_ADVICE)
        try:
            result = await session.call("auth", {"token": token})
        except _ApiError as exc:
            if exc.code in (
                ERROR_INVALID_TOKEN,
                ERROR_AUTHENTICATION_FAILED,
                ERROR_AUTHENTICATION_REQUIRED,
            ):
                raise _Failure(
                    "The Music Assistant token is invalid or has expired.", TOKEN_ADVICE
                ) from None
            raise self._error(exc, session) from None
        if not (isinstance(result, dict) and result.get("authenticated")):
            raise _Failure("Music Assistant did not accept the token.", TOKEN_ADVICE)

    async def _call(self, session: _Session, command: str, args: dict[str, Any]) -> Any:
        try:
            return await session.call(command, args)
        except _ApiError as exc:
            raise self._error(exc, session) from None

    def _error(self, exc: _ApiError, session: _Session) -> _Failure:
        said = f" ({exc.details})" if exc.details else ""
        if exc.code == ERROR_INSUFFICIENT_PERMISSIONS:
            return _Failure(
                f"Music Assistant refused {exc.command}: the token's user is not an administrator.",
                "Rescanning a library needs an administrator's token. " + TOKEN_ADVICE,
            )
        if exc.code in (ERROR_INVALID_TOKEN, ERROR_AUTHENTICATION_REQUIRED):
            return _Failure("The Music Assistant token is invalid or has expired.", TOKEN_ADVICE)
        if exc.code == ERROR_INVALID_COMMAND:
            return _Failure(
                f"Music Assistant {session.version} does not know the command {exc.command}{said}.",
                "Boardtape was checked with Music Assistant 2.10: check for an update of either.",
            )
        return _Failure(
            f"Music Assistant {session.version} refused {exc.command} with error {exc.code}{said}.",
            None if exc.code in RETRYABLE_ERRORS else "Check the instance's settings.",
            retryable=exc.code in RETRYABLE_ERRORS,
        )

    async def _wait_for_running_scan(self, session: _Session, source: str) -> None:
        """Wait for a running scan of ``source`` to end, if no other is still to come."""
        tasks = [f"music_sync_{source}_{media_type}" for media_type in SCANNING_MEDIA_TYPES]
        found = {task: await self._task_status(session, task) for task in tasks}
        scans = [task for task, status in found.items() if status is not None]
        if len(scans) != 1:
            return
        (scan,) = scans
        status = found[scan]
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.scan_wait
        while status == "running":
            if loop.time() >= deadline:
                name = await self._source_name(session, source)
                raise _Failure(
                    f"Music Assistant {session.version} is still scanning {name}, and ignores "
                    "a rescan until that scan has ended.",
                    "It can be asked again then.",
                    retryable=True,
                )
            await asyncio.sleep(self.scan_poll)
            status = await self._task_status(session, scan)

    async def _task_status(self, session: _Session, task_id: str) -> str | None:
        """A background task's status; None when Music Assistant has no such task."""
        try:
            task = await session.call("tasks/get", {"task_id": task_id})
        except _ApiError:
            return None  # normally error 3, for a task it does not have
        status = task.get("status") if isinstance(task, dict) else None
        return status if isinstance(status, str) else None

    async def _providers(self, session: _Session) -> list[dict[str, Any]]:
        listed = await self._call(session, "providers", {"provider_type": "music"})
        if not isinstance(listed, list):
            raise _Failure(
                f"Music Assistant {session.version} answered providers in a way Boardtape does "
                "not understand."
            )
        return [p for p in listed if isinstance(p, dict)]

    async def _source_name(self, session: _Session, source: str) -> str:
        """The source's name, for a message; its id when it cannot be had."""
        try:
            listed = await self._providers(session)
        except _Failure:
            return source
        found = next((p for p in listed if p.get("instance_id") == source), None)
        return str(found.get("name") or source) if found else source

    async def _why_nothing_started(self, session: _Session, source: str) -> _Failure:
        """Music Assistant started no task: the source is gone, unavailable, or not synced."""
        found = next(
            (p for p in await self._providers(session) if p.get("instance_id") == source), None
        )
        if found is None:
            return _Failure(
                f"Music Assistant {session.version} has no library source {source}, so nothing "
                "was rescanned.",
                "Choose the library source again: it may have been removed and added again "
                "under a new id.",
            )
        name = str(found.get("name") or source)
        if not found.get("available", True):
            return _Failure(
                f"Music Assistant's library source {name} is not available, so nothing was "
                "rescanned.",
                "Check the source in Music Assistant's settings.",
                retryable=True,
            )
        return _Failure(
            f"Music Assistant started no rescan of {name}.",
            "Check that the source's library sync settings in Music Assistant are on.",
        )

    async def _content_type(self, session: _Session, instance_id: str) -> str | None:
        try:
            value = await session.call(
                "config/providers/get_value", {"instance_id": instance_id, "key": "content_type"}
            )
        except _ApiError:
            return None
        return value if isinstance(value, str) and value else None

    async def _folders(self, session: _Session, instance_id: str) -> list[str]:
        try:
            items = await session.call("music/browse", {"path": f"{instance_id}://"})
        except _ApiError:
            return []
        names: list[str] = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            # Music Assistant puts a ".." entry, back to the root, first.
            if not isinstance(name, str) or not name or name == ".." or item.get("path") == "root":
                continue
            names.append(name)
            if len(names) == MAX_FOLDERS:
                break
        return names

    def _expiry_note(self) -> tuple[str, str] | None:
        """A health status and sentence about when the token expires, if it says."""
        token = self.context.secrets.get("token")
        expiry = _token_expiry(token) if token else None
        if expiry is None:
            return None
        now = dt.datetime.fromtimestamp(self.clock(), dt.UTC)
        when = expiry.date().isoformat()
        if expiry <= now:
            return HealthStatus.FAIL, f"Its token expired on {when}."
        if expiry - now <= dt.timedelta(days=EXPIRY_WARNING_DAYS):
            return HealthStatus.WARN, f"Its token expires on {when}: replace it before then."
        return HealthStatus.OK, f"Its token expires on {when}."
