# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""YouTube source: playlists, channels and single URLs via yt-dlp subprocesses.

``claims()`` never passes the user's string through: it extracts the id and
stores a canonical URL built from it. The ``SourceRef`` it returns is one of:

=========  ===============================  ==========================================
kind       id                               url
=========  ===============================  ==========================================
item       the 11-character video id        ``https://www.youtube.com/watch?v=<id>``
playlist   the ``list=`` value              ``https://www.youtube.com/playlist?list=<id>``
channel    ``UC`` + 22 characters           ``https://www.youtube.com/channel/<id>``
channel    ``@handle``                      ``https://www.youtube.com/@handle``
channel    ``c/<name>`` / ``user/<name>``   ``https://www.youtube.com/<id>`` (legacy URLs)
=========  ===============================  ==========================================

So a channel id is unambiguous by shape: ``UC…`` (24 characters) is a channel
id, ``@…`` is a handle, and ``c/`` or ``user/`` mark the legacy URL forms.
Handles and legacy names are case-insensitive on YouTube, so their ids are
NFC-normalised and lower-cased (``@Synthetic`` and ``@synthetic`` are one
channel); a decomposed (NFD) handle is normalised, not refused. Lower-casing
never rewrites letters (``@Straße`` stays ``@straße``), and a name whose
lower-cased form is not a valid name (``@İstanbul``) is refused, so a stored
canonical URL always parses back to the same ``SourceRef``. A handle or legacy
name needs at least one letter or digit: ``/@-``, ``/c/..`` and ``/user/._``
are refused (``..`` would make the canonical URL point somewhere else).

Recognised hosts (case-insensitive, http or https): youtube.com with the
``www.``, ``m.`` and ``music.`` prefixes, youtube-nocookie.com (embeds) and
youtu.be. Recognised item paths: ``/watch?v=``, ``/shorts/``, ``/live/``,
``/embed/``, ``/v/`` and ``youtu.be/<id>``; ``/embed/videoseries?list=`` is a
playlist. URLs containing whitespace or control characters are refused outright.

**Running yt-dlp.** ``discover``, ``metadata`` and ``download`` each run the
``yt-dlp`` executable once, through ``runner.YtDlpRun`` (ADR-0005), with a URL
rebuilt from the ref's or item's id, never the string the operator typed
(SRC-2). Each run has its own directory under ``ctx.workdir``:

- ``download`` writes into ``ctx.workdir/download``. It starts from an empty
  directory (rule 3: a retry never builds on what an earlier attempt left),
  checks the free space first (PERF-6), and deletes the directory again if the
  run is cancelled or fails. Only the file line with the job's token, naming
  ``<id>.m4a`` in that directory, a regular file, says the download finished
  (rule 2). Every ``*.info.json`` is scrubbed of cookie values before it is
  read (``infojson.scrub_info_json``), and the subprocess's ``HOME``, the
  partial files and the cookie copy are removed: what is left is
  ``<id>.m4a``, ``<id>.jpg`` and ``<id>.info.json``.
- ``metadata`` writes ``<id>.info.json`` into a directory of its own, scrubs
  and reads it, and deletes the directory.
- ``discover`` lists a playlist or channel lazily (``--flat-playlist``), in
  the order yt-dlp gives, which is newest first for a channel's tab or a
  playlist of uploads, and the owner's order for any other playlist, whose
  new items may be at the bottom. A channel URL without a tab lists each of
  its tabs (videos, live, shorts) one after the other. So the list is not
  newest first as a whole, and ``discover`` does not end it at the cursor's
  item (ADR-0031): an item's ``cursor`` is its id, and a cursor only says
  that this is a later check, which reads the first ``LATER_CHANNEL_DEPTH``
  items of each tab of a channel, where a first listing reads
  ``LISTING_DEPTH``. A playlist is read ``LISTING_DEPTH`` deep every time.
  ``discover`` stops at the first item published at or before ``since``. An
  item ref yields that item without running yt-dlp.

The instance's runs share one ``runner.RunLimiter`` (SRC-7).

**Cookies and a proxy** are opt-in settings of an instance (``YouTubeConfig``).
The cookies are a stored secret, and need the notice of CFG-9 acknowledged:
the model refuses them otherwise, so no way of saving an instance gets past it.
Every run writes its own private file of them, and one that cannot be used
fails the job; it never runs without them (SRC-3). See ``credentials.py``.

``components`` says what a download runs with, and ``health`` sums it up
(CFG-8): ``versions.py`` and ``sidecar.py``.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import os
import re
import secrets
import shutil
import stat
import unicodedata
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any, ClassVar, Final
from urllib.parse import parse_qs, quote, unquote, urlsplit

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from boardtape_sdk import (
    DownloadedMedia,
    HealthStatus,
    JobContext,
    LiveStatus,
    PluginContext,
    PluginError,
    PluginHealth,
    RateLimitPolicy,
    SourceCapability,
    SourceItem,
    SourceKind,
    SourceMetadata,
    SourceRef,
    url_host,
)

from .._skeleton import BuiltinPlugin
from .argv import (
    DEFAULT_POT_BASE_URL,
    LATER_CHANNEL_DEPTH,
    LISTING_DEPTH,
    DownloadOptions,
    StdoutMarkers,
    check_pot_base_url,
    discover_argv,
    install_cookies,
    metadata_argv,
    prepare_download,
    validate_extra_args,
)
from .credentials import (
    COOKIE_NOTICE,
    check_cookies,
    check_proxy,
    cookie_values,
    proxy_secrets,
    proxy_url,
)
from .infojson import scrub_info_json
from .metadata import LIVE_STATUS, metadata_from_info
from .progress import FileDone
from .runner import (
    GRACE_SECONDS,
    Entry,
    ProcessGroupStuck,
    RunLimiter,
    YtDlpRun,
    bytes_needed,
    check_free_space,
    failure,
    find_ytdlp,
)
from .sidecar import check_sidecar, describe_address
from .versions import PLUGIN_PACKAGE, Component, check_versions, runs_with, worst

VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")
PLAYLIST_ID_RE = re.compile(r"[A-Za-z0-9_-]{2,64}")
CHANNEL_ID_RE = re.compile(r"UC[A-Za-z0-9_-]{22}")
HANDLE_RE = re.compile(r"@[\w.-]{1,100}")
LEGACY_NAME_RE = re.compile(r"[\w.-]{1,100}")

YOUTUBE_HOSTS = frozenset(
    {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
    | {"youtube-nocookie.com", "www.youtube-nocookie.com"}
)
SHORT_HOST = "youtu.be"
ITEM_PREFIXES = frozenset({"shorts", "live", "embed", "v"})
CANONICAL = "https://www.youtube.com"


def has_unsafe_chars(url: str) -> bool:
    """Whitespace or control characters anywhere (e.g. ``"...\\n--exec=x"``)."""
    return any(ch.isspace() or unicodedata.category(ch)[0] == "C" for ch in url)


def _item(video_id: str) -> SourceRef | None:
    if not VIDEO_ID_RE.fullmatch(video_id):
        return None
    return SourceRef(
        source=YouTubeSource.id,
        kind=SourceKind.ITEM,
        id=video_id,
        url=f"{CANONICAL}/watch?v={video_id}",
    )


def _playlist(list_id: str) -> SourceRef | None:
    if not PLAYLIST_ID_RE.fullmatch(list_id):
        return None
    return SourceRef(
        source=YouTubeSource.id,
        kind=SourceKind.PLAYLIST,
        id=list_id,
        url=f"{CANONICAL}/playlist?list={list_id}",
    )


def _channel(channel_id: str) -> SourceRef:
    path = f"channel/{channel_id}" if channel_id.startswith("UC") else channel_id
    return SourceRef(
        source=YouTubeSource.id,
        kind=SourceKind.CHANNEL,
        id=channel_id,
        url=f"{CANONICAL}/{quote(path, safe='/@')}",
    )


def _query_value(query: str, key: str) -> str | None:
    values = parse_qs(query, keep_blank_values=True).get(key)
    return values[0] if values else None


def parse_youtube_url(url: str) -> SourceRef | None:
    if has_unsafe_chars(url):
        return None
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:  # e.g. an invalid port or IPv6 literal
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    segments = [unquote(s) for s in parts.path.split("/") if s]
    if any(has_unsafe_chars(s) for s in segments):
        return None

    if host == SHORT_HOST:
        return _item(segments[0]) if len(segments) == 1 else None
    if host not in YOUTUBE_HOSTS:
        return None
    if not segments:
        return None
    head = segments[0]

    if head == "watch" and len(segments) == 1:
        video_id = _query_value(parts.query, "v")
        return _item(video_id) if video_id is not None else None
    if head == "embed" and segments[1:] == ["videoseries"]:  # an embedded playlist
        list_id = _query_value(parts.query, "list")
        return _playlist(list_id) if list_id is not None else None
    if head in ITEM_PREFIXES and len(segments) == 2:
        return _item(segments[1])
    if head == "playlist" and len(segments) == 1:
        list_id = _query_value(parts.query, "list")
        return _playlist(list_id) if list_id is not None else None
    # Channel pages, optionally with a tab (/videos, /streams, /featured ...).
    if head == "channel" and len(segments) >= 2:
        return _channel(segments[1]) if CHANNEL_ID_RE.fullmatch(segments[1]) else None
    if head.startswith("@"):
        handle = _fold(head, HANDLE_RE)
        return _channel(handle) if handle is not None else None
    if head in ("c", "user") and len(segments) >= 2:
        name = _fold(segments[1], LEGACY_NAME_RE)
        return _channel(f"{head}/{name}") if name is not None else None
    return None


def _fold(name: str, pattern: re.Pattern[str]) -> str | None:
    """One id per channel: ``name`` NFC-normalised and lower-cased, else None.

    ``name`` must match ``pattern`` and contain a letter or digit, so a name made
    of dots, dashes and underscores (``.``, ``..``, ``@-``) is never a channel.

    Handles and legacy names are case-insensitive. ``str.lower`` only changes
    case (``casefold`` also rewrites letters: ``ß`` to ``ss``, ``ﬁ`` to ``fi``),
    but it can still produce a string that is no longer a valid name (``İ``
    lowers to ``i`` + U+0307, a combining mark): such names are refused, as is
    any name whose folded form would fold again differently, so the canonical
    URL always parses back to the same ``SourceRef``.
    """
    name = unicodedata.normalize("NFC", name)
    if not pattern.fullmatch(name) or not any(ch.isalnum() for ch in name):
        return None  # no letter or digit: "@-", "..", "._"
    folded = unicodedata.normalize("NFC", name.lower())
    if not pattern.fullmatch(folded):
        return None
    if unicodedata.normalize("NFC", folded.lower()) != folded:
        return None
    return folded


#: Where ``download`` runs yt-dlp, inside ``ctx.workdir``.
DOWNLOAD_DIR = "download"
#: What ``download`` removes after the run: the subprocess's HOME (yt-dlp's
#: cache, and Deno's when the server has no read-only ``DENO_DIR``), the
#: partial files, and the job's cookie copy.
_AFTER_DOWNLOAD = (".home", ".partial", ".cookies.txt")
#: An info.json larger than this is not read.
_MAX_INFO_BYTES = 64 * 1024 * 1024
_LIVE_STATUS = LIVE_STATUS


class YouTubeConfig(BaseModel):
    """The settings of one YouTube source instance (ADR-0005, ADR-0016).

    Each is checked beside its own field, so that an error names it. No error
    holds a secret's value.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    pot_base_url: str = Field(
        title="PO-token sidecar address",
        default=DEFAULT_POT_BASE_URL,
        json_schema_extra=describe_address,  # its description, which the install decides
    )
    # Before ``cookies``: its validator reads the answer, and a form shows the
    # notice first.
    cookies_notice_acknowledged: bool = Field(
        title="I have read this notice about cookies and accept it",
        default=False,
        description=COOKIE_NOTICE,
    )
    cookies: SecretStr | None = Field(
        title="Cookies",
        default=None,
        validate_default=False,
        description="The contents of a cookies.txt file in the Netscape format, as a browser "
        "extension exports it. Downloads work without cookies. Boardtape keeps them encrypted "
        "and never shows them again.",
        json_schema_extra={"contentMediaType": "text/plain"},
    )
    proxy: str | None = Field(
        title="Proxy address",
        default=None,
        description="An http, https or socks5 proxy that yt-dlp sends this source's requests "
        "through, such as http://proxy.lan:3128.",
    )
    proxy_username: str | None = Field(
        title="Proxy user name",
        default=None,
        description="Only for a proxy that asks for one.",
    )
    proxy_password: SecretStr | None = Field(
        title="Proxy password",
        default=None,
        description="Only for a proxy that asks for one. The proxy's address, user name and "
        "password are also sent to the PO-token sidecar. Reach a sidecar on another machine "
        "over https, or over a network you trust.",
    )
    verbose: bool = Field(
        title="Verbose log",
        default=False,
        description="yt-dlp's debug log, for troubleshooting. It names each media URL.",
    )
    extra_args: tuple[str, ...] = Field(
        title="Extra yt-dlp options",
        default=(),
        description="Extra yt-dlp options, for emergencies: an option on one line, and its "
        "value on the next. Options that run programs, read or write files elsewhere, or reach "
        "other hosts are refused.",
    )

    @field_validator("pot_base_url")
    @classmethod
    def _sidecar_address(cls, value: str) -> str:
        return check_pot_base_url(value)

    @field_validator("cookies")
    @classmethod
    def _usable_cookies(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if value is None or not value.get_secret_value():
            return None
        if not info.data.get("cookies_notice_acknowledged"):
            raise ValueError(
                "accept the notice about cookies first: cookies cannot be used before that"
            )
        check_cookies(value.get_secret_value())
        return value

    @field_validator("proxy")
    @classmethod
    def _proxy_address(cls, value: str | None) -> str | None:
        return check_proxy(value) if value and value.strip() else None

    @field_validator("extra_args")
    @classmethod
    def _allowed_options(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return validate_extra_args(value)

    @model_validator(mode="after")
    def _credentials_have_a_proxy(self) -> YouTubeConfig:
        # Silently unused, they would look as if they worked.
        if self.proxy is None and (self.proxy_username or self.proxy_password):
            raise ValueError("a proxy user name or password needs a proxy address")
        return self

    def options(self) -> DownloadOptions:
        return DownloadOptions(
            pot_base_url=self.pot_base_url,
            cookies=self.cookies,
            proxy=proxy_url(self.proxy, self.proxy_username, self.proxy_password),
            verbose=self.verbose,
            extra_args=self.extra_args,
        )

    def secret_values(self) -> frozenset[str]:
        """What must not reach a job log: the core knows the cookies only as one text."""
        return cookie_values(self.cookies) | proxy_secrets(self.proxy_password)


def _invalid_ref(ref: SourceRef) -> PluginError:
    return PluginError(
        "youtube.invalid_ref", f"not a YouTube {ref.kind} this source recognises: {ref.id!r}"
    )


def _canonical(ref: SourceRef) -> SourceRef:
    """``ref`` rebuilt from its kind and id alone, with its canonical URL (SRC-2)."""
    if ref.source != YouTubeSource.id:
        raise _invalid_ref(ref)
    if ref.kind == SourceKind.ITEM:
        rebuilt = _item(ref.id)
    elif ref.kind == SourceKind.PLAYLIST:
        rebuilt = _playlist(ref.id)
    elif ref.kind == SourceKind.CHANNEL and ref.id and not has_unsafe_chars(ref.id):
        rebuilt = _channel(ref.id)
    else:
        rebuilt = None
    # The URL must parse back to the same ref: this refuses a channel id that
    # claims() would never produce ("UCshort", "@Upper", "c/..").
    if rebuilt is None or rebuilt.url is None or parse_youtube_url(rebuilt.url) != rebuilt:
        raise _invalid_ref(ref)
    return rebuilt


def _depth(listing: SourceRef, cursor: str | None) -> int:
    """How many items to read of ``listing``, or of each of its tabs (ADR-0031, decision 6).

    A cursor says that this is a later check. A channel's new items are at the
    top of each tab, so a later check reads only that; a playlist may add them
    at the bottom, so it is read as deep every time.
    """
    if listing.kind == SourceKind.CHANNEL and cursor is not None:
        return LATER_CHANNEL_DEPTH
    return LISTING_DEPTH


def _item_ref(ref: SourceRef) -> SourceRef:
    if ref.kind != SourceKind.ITEM:
        raise _invalid_ref(ref)
    return _canonical(ref)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _published(entry: Mapping[str, Any]) -> dt.datetime | None:
    for key in ("timestamp", "release_timestamp"):
        seconds = _number(entry.get(key))
        if seconds is not None:
            with contextlib.suppress(OverflowError, OSError, ValueError):
                return dt.datetime.fromtimestamp(seconds, dt.UTC)
    date = entry.get("upload_date")
    if isinstance(date, str) and len(date) == 8 and date.isascii() and date.isdigit():
        with contextlib.suppress(ValueError):
            return dt.datetime(int(date[:4]), int(date[4:6]), int(date[6:]), tzinfo=dt.UTC)
    return None


def _entry_item(payload: str) -> SourceItem | None:
    """A listing's JSON line as a ``SourceItem``, or None if it is not a video."""
    try:
        entry = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
        return None
    ref = _item(entry["id"])
    if ref is None:
        return None
    title = entry.get("title")
    duration = _number(entry.get("duration"))
    status = entry.get("live_status")
    try:
        return SourceItem(
            ref=ref,
            title=title if isinstance(title, str) else None,
            published_at=_published(entry),
            live_status=_LIVE_STATUS.get(status, LiveStatus.UNKNOWN)
            if isinstance(status, str)
            else LiveStatus.UNKNOWN,
            cursor=ref.id,
            provider_data={"duration": duration} if duration is not None else {},
        )
    except ValueError:  # pydantic's ValidationError
        return None


def _duration(item: SourceItem) -> float | None:
    return _number(item.provider_data.get("duration"))


def _remove(path: Path) -> None:
    """Delete ``path``, a directory tree or a file; a symlink itself, never its target."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def _regular_file(path: Path) -> bool:
    """A regular file, not a symlink, and not empty."""
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size > 0


def _read_info(path: Path) -> dict[str, Any] | None:
    """The scrubbed ``info.json`` at ``path``, or None if there is none to read."""
    if not _regular_file(path):
        return None
    scrub_info_json(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as src:
            raw = src.read(_MAX_INFO_BYTES + 1)
    except OSError:
        return None
    if len(raw) > _MAX_INFO_BYTES:
        return None
    try:
        info = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return info if isinstance(info, dict) else None


def _text(info: Mapping[str, Any], key: str) -> str | None:
    value = info.get(key)
    return value if isinstance(value, str) and value and value != "none" else None


def _absolute(path: Path) -> Path:
    """``path`` made absolute without resolving symlinks, as yt-dlp will print it."""
    return Path(os.path.abspath(path))


def _run_dir(ctx: JobContext) -> Path:
    """A fresh directory for one listing or metadata run, inside the job's workdir."""
    return _absolute(ctx.workdir) / f".run-{secrets.token_hex(8)}"


def _names(files: list[str], expected: Path) -> bool:
    """Whether one of the printed file lines names ``expected`` (rule 2)."""
    return str(expected) in {os.path.normpath(f) for f in files}


def _at_or_before(item: SourceItem, since: dt.datetime) -> bool:
    return item.published_at is not None and item.published_at <= since


#: The hosts yt-dlp contacts for a page address that Boardtape makes from an id
#: (ADR-0028 decision 16): YouTube's pages and API (``www``, and ``music`` for
#: one of yt-dlp's clients), the media it serves from ``googlevideo.com``, and
#: the thumbnails on ``ytimg.com``. yt-dlp is a program of its own, so the core
#: does not check them: ADR-0005's rules on its arguments are the control.
CONTACTED_HOSTS: Final = frozenset(
    {"youtube.com", "*.youtube.com", "*.googlevideo.com", "*.ytimg.com"}
)


class YouTubeSource(BuiltinPlugin):
    id: ClassVar[str] = "youtube"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {SourceCapability.ITEM, SourceCapability.PLAYLIST, SourceCapability.CHANNEL}
    )
    config_model: ClassVar[type[BaseModel]] = YouTubeConfig
    #: The default for every instance (ADR-0011); a request is one yt-dlp run.
    rate_limit: RateLimitPolicy = RateLimitPolicy(requests_per_minute=20)
    #: What yt-dlp contacts for it (ADR-0028); each instance adds its sidecar and proxy.
    hosts: frozenset[str] = CONTACTED_HOSTS
    #: YouTube's image host, where the thumbnails in its metadata are (SEC-5).
    thumbnail_hosts: frozenset[str] = frozenset({"*.ytimg.com"})

    def __init__(self, config: BaseModel, context: PluginContext) -> None:
        super().__init__(config, context)
        settings = (
            config
            if isinstance(config, YouTubeConfig)
            else YouTubeConfig.model_validate(config.model_dump())
        )
        self.options: DownloadOptions = settings.options()
        #: The PO-token sidecar, which it asks for its version through
        #: ``context.http``, and the proxy yt-dlp goes through, if there is one.
        self.hosts = CONTACTED_HOSTS | {url_host(settings.pot_base_url)}
        if settings.proxy is not None:
            self.hosts |= {url_host(settings.proxy)}
        self._secrets = settings.secret_values()
        #: The yt-dlp to run, when a test fixes it; else ``ytdlp`` looks it up at each use.
        self._fixed_ytdlp: tuple[Path | None] | None = None
        #: Seconds between SIGTERM and SIGKILL when a run is stopped.
        self.grace: float = GRACE_SECONDS
        self._limiter = RunLimiter(lambda: self.rate_limit)

    @property
    def ytdlp(self) -> Path | None:
        """The yt-dlp executable; None if there is none to run.

        Looked up at each use, so that *Update yt-dlp now* applies to the next
        run without the instance being built again (SRC-8).
        """
        return find_ytdlp() if self._fixed_ytdlp is None else self._fixed_ytdlp[0]

    @ytdlp.setter
    def ytdlp(self, executable: Path | None) -> None:
        self._fixed_ytdlp = (executable,)

    async def components(self) -> list[Component]:
        """What a download runs with now: each program's version, and the sidecar (CFG-8).

        Runs yt-dlp and Deno for their versions, and asks the sidecar for its
        own. It does not contact YouTube.
        """
        ytdlp = self.ytdlp
        return [
            *await check_versions(ytdlp),
            await check_sidecar(
                self.context.http, self.options.pot_base_url, runs_with(PLUGIN_PACKAGE, ytdlp)
            ),
        ]

    async def health(self) -> PluginHealth:
        components = await self.components()
        status = worst(components)
        if status == HealthStatus.OK:
            found = ", ".join(f"{c.name} {c.version}" for c in components)
            return PluginHealth(status=status, message=found)
        wrong = [c for c in components if c.status != HealthStatus.OK]
        return PluginHealth(
            status=status,
            message=" ".join(c.message for c in wrong if c.message),
            hint=next((c.hint for c in wrong if c.status == status and c.hint), None),
        )

    def claims(self, url: str) -> SourceRef | None:
        """A canonical ``SourceRef`` for a YouTube URL, else None (see module docstring)."""
        return parse_youtube_url(url)

    def _run(
        self, args: list[str], workdir: Path, markers: StdoutMarkers, ctx: JobContext
    ) -> YtDlpRun:
        ytdlp = self.ytdlp
        if ytdlp is None:
            raise PluginError(
                "youtube.ytdlp_missing",
                "yt-dlp is not installed",
                hint="Boardtape's image bundles yt-dlp; on a bare-metal install, install it.",
            )
        return YtDlpRun(
            ytdlp,
            args,
            workdir=workdir,
            markers=markers,
            ctx=ctx,
            grace=self.grace,
            proxy=self.options.proxy,
            secrets=self._secrets,
        )

    async def discover(
        self,
        ref: SourceRef,
        ctx: JobContext,
        *,
        since: AwareDatetime | None = None,
        cursor: str | None = None,
    ) -> AsyncIterator[SourceItem]:
        """The items under ``ref``, as yt-dlp lists them (see the module's docstring)."""
        listing = _canonical(ref)
        if listing.kind == SourceKind.ITEM:
            if cursor != listing.id:
                yield SourceItem(ref=listing, cursor=listing.id)
            return
        assert listing.url is not None
        markers = StdoutMarkers.new()
        rundir = _run_dir(ctx)
        try:
            async with self._limiter.run():
                cookie_file = install_cookies(self.options, rundir)
                args = discover_argv(
                    listing.url,
                    rundir,
                    self.options,
                    markers=markers,
                    cookie_file=cookie_file,
                    depth=_depth(listing, cursor),
                )
                async with self._run(args, rundir, markers, ctx) as run:
                    seen: set[str] = set()
                    async for event in run.events():
                        if not isinstance(event, Entry):
                            continue
                        item = _entry_item(event.payload)
                        if item is None or item.ref.id in seen:
                            continue
                        seen.add(item.ref.id)
                        if since is not None and _at_or_before(item, since):
                            return
                        yield item
                    result = await run.wait()
            if result.returncode != 0:
                raise failure(result, f"list {listing.url}")
        finally:
            _remove(rundir)

    async def metadata(self, item: SourceItem, ctx: JobContext) -> SourceMetadata:
        ref = _item_ref(item.ref)
        assert ref.url is not None
        rundir = _run_dir(ctx)
        try:
            async with self._limiter.run():
                cookie_file = install_cookies(self.options, rundir)
                args = metadata_argv(ref.url, rundir, self.options, cookie_file=cookie_file)
                async with self._run(args, rundir, StdoutMarkers.new(), ctx) as run:
                    async for _event in run.events():
                        pass
                    result = await run.wait()
            if result.returncode != 0:
                raise failure(result, f"read the details of {ref.id}")
            info = _read_info(rundir / f"{ref.id}.info.json")
            if info is None:
                raise PluginError(
                    "youtube.no_metadata",
                    f"yt-dlp wrote no details for {ref.id}",
                    retryable=True,
                )
            meta = metadata_from_info(info)
            if meta.id != ref.id:
                raise PluginError(
                    "youtube.wrong_item", f"yt-dlp described {meta.id!r}, not {ref.id!r}"
                )
            return meta
        finally:
            _remove(rundir)

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        ref = _item_ref(item.ref)
        assert ref.url is not None
        workdir = _absolute(ctx.workdir)
        target = workdir / DOWNLOAD_DIR
        _remove(target)  # rule 3: every attempt starts from an empty directory
        check_free_space(workdir, bytes_needed(_duration(item)))
        expected = target / f"{ref.id}.m4a"
        markers = StdoutMarkers.new()
        try:
            async with self._limiter.run(download=True):
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
                args = prepare_download(ref.url, target, self.options, markers=markers)
                files: list[str] = []
                async with self._run(args, target, markers, ctx) as run:
                    async for event in run.events():
                        if isinstance(event, FileDone):
                            files.append(event.path)
                    result = await run.wait()
            if result.returncode != 0:
                raise failure(result, f"download {ref.id}")
            if not files:
                if result.filtered:
                    raise PluginError(
                        "youtube.live_or_upcoming",
                        f"{ref.id} is a live stream or an upcoming premiere: yt-dlp skipped it",
                        hint="Add it again once the stream has ended or the premiere has begun.",
                    )
                raise PluginError(
                    "youtube.no_file",
                    "yt-dlp ended without reporting a finished file",
                    retryable=True,
                )
            # Rule 2: only the file line, naming the expected file, says it is done.
            if not _names(files, expected):
                raise PluginError(
                    "youtube.unexpected_file",
                    f"yt-dlp reported a file other than {expected.name}",
                )
            if not _regular_file(expected):
                raise PluginError(
                    "youtube.no_file",
                    f"{expected.name} is missing, empty or not a regular file",
                    retryable=True,
                )
            for info_json in sorted(target.glob("*.info.json")):
                scrub_info_json(info_json)
            for name in _AFTER_DOWNLOAD:
                _remove(target / name)
            info = _read_info(target / f"{ref.id}.info.json") or {}
            meta = metadata_from_info(info) if info else None
            if meta is not None and meta.id != ref.id:
                raise PluginError(
                    "youtube.wrong_item", f"yt-dlp downloaded {meta.id!r}, not {ref.id!r}"
                )
            thumbnail = target / f"{ref.id}.jpg"
            bitrate = _number(info.get("abr"))
            return DownloadedMedia(
                path=expected,
                format_id=_text(info, "format_id"),
                codec=_text(info, "acodec"),
                bitrate_kbps=bitrate or None,
                thumbnail_path=thumbnail if _regular_file(thumbnail) else None,
                metadata=meta,
            )
        except ProcessGroupStuck:
            raise  # rule 1: a process may still write there; leave it alone
        except BaseException:
            _remove(target)  # rule 3: cancelled or failed, nothing to build on
            raise
