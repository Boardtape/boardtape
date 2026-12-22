# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Boot-time settings, highest priority first:

1. ``BOARDTAPE__*`` environment variables (``__`` separates nesting levels, so
   ``BOARDTAPE__DATABASE__URL`` sets ``database.url``). Empty variables count as
   unset, so compose's ``${VAR:-}`` passthroughs don't blank a YAML value.
   Unknown top-level names (``BOARDTAPE__FOO``) are ignored with a logged
   warning, because ``BOARDTAPE__`` may be shared with other tooling; an
   unknown key inside a known section (``BOARDTAPE__DATABASE__URI``) is an
   error, as it is in every other source.

   Other ``BOARDTAPE_*`` names (one underscore) are errors at startup, apart
   from the few read directly (``KNOWN_ENV``): ``BOARDTAPE_SERVER__PORT`` or
   ``BOARDTAPE_FFMPEG`` in a container would otherwise do nothing. A name that
   was renamed (``RENAMED_ENV``) says what it is called now.

   The compose file's interpolation variables (``BT_VERSION``, ``BT_PORT`` ...)
   take ``COMPOSE_ENV_PREFIX``, which the server never reads (ADR-0019): they
   are for compose itself, and passed into a container they are ignored.
2. Docker secrets: one file per setting in ``/run/secrets`` (override the
   directory with ``BOARDTAPE_SECRETS_DIR``), named like the environment
   variable without its prefix: ``database__url`` sets ``database.url``.
   Names are case-insensitive and surrounding whitespace (the trailing newline)
   is stripped. A missing ``/run/secrets`` is fine; a directory named
   explicitly (``BOARDTAPE_SECRETS_DIR``) must exist. Only files named after a
   setting are read; the directory is shared with other services' secrets,
   which are never opened and whose size doesn't matter. A secret named after a
   setting must be a readable regular file of at most 64 KiB inside the
   directory (a link to another file in it is fine); a directory, a broken or
   looping symlink or a link out of the directory is an error, not skipped. An
   empty (or whitespace-only) secret is an error, unlike an empty environment
   variable: a secret file is deliberate, and an empty ``database__url`` or
   ``data_dir`` would silently mean the SQLite default or the working
   directory. An empty ``data_dir`` or ``work_dir`` is an error from every
   source (``data_dir: ""`` in YAML, ``Settings(data_dir="")``); write ``.`` to
   mean the working directory.
3. ``config.yaml`` in the working directory, or the file named by
   ``BOARDTAPE_CONFIG``. The default file may be absent; a file named
   explicitly must exist. Either way, a path that exists but is not a regular
   file (a directory, which is what Docker creates for a bind mount whose host
   file is missing; a broken symlink; a FIFO) is an error rather than "no
   config", and so is a file over 1 MiB or one that isn't UTF-8. Unknown keys
   (``databse:``, ``database: {uri: ...}``) are errors, not silently ignored,
   and so are unknown keyword arguments to ``Settings(...)``.
4. Built-in defaults.

Validation errors never echo the offending value (``hide_input_in_errors``):
a database URL carries its password.

The Docker image sets ``BOARDTAPE__DATA_DIR``, ``BOARDTAPE__SERVER__HOST`` and
``BOARDTAPE__SERVER__PORT``, so in the container those environment values win
over ``data_dir`` and ``server.host``/``server.port`` in config.yaml (publish a
different host port instead of changing ``server.port``).

Day-to-day settings (subscriptions, plugin instances, templates) will live in
the database and be edited through the API, not here (ADR-0001). That arrives in
Phase 1; until then there are no such settings.
"""

from __future__ import annotations

import errno
import ipaddress
import json
import logging
import os
import re
import stat
from contextlib import suppress
from contextvars import ContextVar
from functools import cache, lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    NestedSecretsSettingsSource,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    SettingsError,
    YamlConfigSettingsSource,
)

CONFIG_ENV = "BOARDTAPE_CONFIG"
DEFAULT_CONFIG = "config.yaml"
SECRETS_ENV = "BOARDTAPE_SECRETS_DIR"
DEFAULT_SECRETS_DIR = "/run/secrets"
ENV_PREFIX = "BOARDTAPE__"
#: config.yaml is read whole; anything bigger is a mistake, not a config file.
MAX_CONFIG_BYTES = 1 << 20  # 1 MiB
#: Each Docker secret that is read (only those named after a setting).
MAX_SECRET_BYTES = 64 << 10  # 64 KiB
#: ``BOARDTAPE_*`` variables (one underscore) that are read directly, by name.
#: Any other is a startup error (see the module docstring).
KNOWN_ENV = frozenset(
    {
        CONFIG_ENV,
        SECRETS_ENV,
        "BOARDTAPE_TEST_DATABASE_URL",  # the test suite's Postgres
        "BOARDTAPE_REQUIRE_WEB_DIST",  # the test suite: fail, not skip, without a UI build
        "BOARDTAPE_REQUIRE_NODE",  # the test suite: fail, not skip, without Node
    }
)

log = logging.getLogger(__name__)

#: The forms of the server's log (``log.format``; see ``boardtape.logging``).
LogFormat = Literal["text", "json"]


_HOST_LABEL = re.compile(r"(?!-)[a-z0-9_-]{1,63}(?<!-)")
_HOST_RULES = "must be a host name or IP address without scheme, port, path or wildcard"


def _ascii_host(name: str) -> str:
    """An internationalised name as punycode (IDNA 2008 with UTS 46 mapping)."""
    if name.isascii():
        return name
    import idna  # a direct dependency, imported only when a name needs it

    try:
        return idna.encode(name, uts46=True, transitional=False).decode("ascii")
    except idna.IDNAError:
        raise ValueError(f"{_HOST_RULES}: not a valid internationalised name") from None


def host_header_name(value: str) -> str:
    """``value`` as a ``Host`` header carries it, or ValueError if it isn't a plain host.

    Lowercase, without a trailing dot; an internationalised name as punycode; an IP address in its
    canonical form, IPv6 in brackets (``[::1]``, with or without brackets in
    ``value``). Anything with a scheme, port, path, user info, wildcard or
    whitespace is refused.
    """
    text = value.strip()
    bracketed = text.startswith("[") and text.endswith("]")
    bare = text[1:-1] if bracketed else text
    try:
        address = ipaddress.ip_address(bare)
    except ValueError:
        pass
    else:
        if address.version == 6:
            return f"[{address.compressed}]"
        if not bracketed:
            return str(address)
    if bracketed or not text:
        raise ValueError(_HOST_RULES)
    # A fully qualified "nas.local." is the same name; Host headers usually omit the dot.
    name = _ascii_host(text.lower().removesuffix(".")).lower()
    labels = name.split(".")
    if len(name) > 253 or not all(_HOST_LABEL.fullmatch(label) for label in labels):
        raise ValueError(f"{_HOST_RULES}, e.g. nas.local")
    if labels[-1].isdigit():  # 999.1.1.1 or 10.1: not an address, and not a name either
        raise ValueError(f"{_HOST_RULES}: not a valid IP address")
    return name


def _file_problem(path: Path) -> str | None:
    """Why ``path`` is not a regular file ("does not exist", "is a directory" ...), or None.

    Never opens the path, so a FIFO cannot block.
    """
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return "is a broken symbolic link" if path.is_symlink() else "does not exist"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return "is a symbolic link loop"
        return f"cannot be read: {exc.strerror or exc}"
    if stat.S_ISDIR(mode):
        return "is a directory"
    if stat.S_ISFIFO(mode):
        return "is a FIFO (named pipe)"
    if not stat.S_ISREG(mode):
        return "is not a regular file"
    return None


def _read_capped(path: Path, limit: int, what: str) -> bytes:
    """Read at most ``limit`` bytes of the regular file ``path``; SettingsError otherwise.

    Opened non-blocking and checked after opening, so a path swapped for a FIFO
    or a device after an earlier check still cannot hang startup.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise SettingsError(f"{what} {_file_problem(path) or 'is not a regular file'}")
            data = file.read(limit + 1)
    except OSError as exc:
        raise SettingsError(f"cannot read {what}: {exc.strerror or exc}") from None
    if len(data) > limit:
        size = f"{limit >> 20} MiB" if limit >= 1 << 20 else f"{limit >> 10} KiB"
        raise SettingsError(f"{what} is larger than {size}")
    return data


class _Section(BaseModel):
    # hide_input_in_errors: also when a section is validated on its own.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class DatabaseSettings(_Section):
    #: Defaults to SQLite in ``data_dir``. Postgres: ``postgresql+psycopg://...``.
    #: Kept out of repr(): Postgres URLs carry the password.
    url: str | None = Field(default=None, repr=False)
    #: For debugging: log every SQL statement the server runs, at INFO. The
    #: statements' parameter values are never logged (SEC-7), so the log shows
    #: ``[SQL parameters hidden due to hide_parameters=True]`` in their place.
    echo: bool = False

    @field_validator("url")
    @classmethod
    def _parsable_url(cls, value: str | None) -> str | None:
        from sqlalchemy.engine import make_url
        from sqlalchemy.exc import ArgumentError

        if value:
            try:
                make_url(value)
            except (ArgumentError, ValueError):  # ValueError: e.g. a non-numeric port
                # Our own message: the parser's may quote the URL, password included.
                raise ValueError(
                    "not a valid database URL (expected e.g. "
                    "postgresql+psycopg://user:password@host/dbname)"
                ) from None
        return value


class ServerSettings(_Section):
    host: str = "127.0.0.1"
    #: 0 picks any free port.
    port: int = Field(default=8000, ge=0, le=65535)
    #: Public URL of this instance, used for links (bookmarklet, webhooks). When
    #: set, requests must carry its host (or a loopback one) in ``Host``.
    base_url: str | None = None
    #: Extra names accepted in ``Host``, e.g. ``["nas.local"]``. Loopback names and
    #: IP literals are always accepted, and so is base_url's host; any other name
    #: is refused, which stops DNS rebinding. Each entry is a plain host name or
    #: IP literal (no scheme, port, path or wildcard), stored the way a Host
    #: header carries it: lowercase, an internationalised name as punycode, an
    #: IPv6 address in brackets. Duplicates are dropped. From the environment or a
    #: secret: a JSON list (``["nas.local"]``) or comma-separated (``nas.local,nas``).
    allowed_hosts: Annotated[list[str], NoDecode] = []
    forwarded_allow_ips: str | None = None
    #: Serve the interactive API docs (Swagger UI) at /api/docs. Off by default:
    #: the page loads its script from a CDN. /api/v1/openapi.json is always served.
    api_docs: bool = False

    @field_validator("base_url")
    @classmethod
    def _absolute_http_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        try:
            parts = urlsplit(value)
            parts.port  # noqa: B018 - raises ValueError on a bad port
        except ValueError:
            parts = None
        if parts is None or parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("must be an absolute http(s) URL, e.g. https://boardtape.example")
        if parts.username is not None or parts.password is not None:
            raise ValueError("must not contain a user name or password")
        try:
            host_header_name(parts.hostname)
        except ValueError as exc:
            raise ValueError(f"has an invalid host: {exc}") from None
        return value

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _list_from_text(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        if value.lstrip().startswith("["):
            with suppress(ValueError):  # else comma-separated, starting with an IPv6 "[::1]"
                return json.loads(value)
        return [part for part in (p.strip() for p in value.split(",")) if part]

    @field_validator("allowed_hosts")
    @classmethod
    def _plain_host_names(cls, value: list[str]) -> list[str]:
        hosts: list[str] = []
        for entry in value:
            try:
                hosts.append(host_header_name(entry))
            except ValueError as exc:
                raise ValueError(f"{entry!r}: {exc}") from None
        return list(dict.fromkeys(hosts))


class CorsSettings(_Section):
    allowed_origins: list[str] = []


class WebSettings(_Section):
    #: Serve the UI from this directory instead of the copy bundled in the package.
    dist: Path | None = None


class HomeAssistantSettings(_Section):
    #: App mode (ADR-0023): Boardtape runs as a Home Assistant app and answers
    #: requests that come through Ingress, telling them from forged ones by the
    #: peer address. Off by default; the app's packaging turns it on. Off, no
    #: request is ever treated as coming from Home Assistant.
    enabled: bool = False
    #: HA-10's own port (ADR-0023 decision 26): a second listener, beside
    #: ``server.port``, that serves everything under ``/boardtape/`` with
    #: Boardtape's own sign-in, for the bookmarklet and API clients outside
    #: Home Assistant. Home Assistant's sign-in never counts on it. Off (unset)
    #: by default; app mode only, and never ``server.port``.
    port: int | None = Field(default=None, ge=1, le=65535)


class ToolsSettings(_Section):
    #: The programs Boardtape's media code runs: a name looked up on ``PATH``, or
    #: a path to the program. The image has both in ``/usr/local/bin``.
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"

    @field_validator("ffmpeg", "ffprobe")
    @classmethod
    def _non_empty_program(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must name a program on PATH or give its path")
        return value


class YouTubeSettings(_Section):
    #: The PO-token sidecar's address, for each YouTube source whose own
    #: settings give none. A deployment sets it, so that a fresh install reaches
    #: its sidecar: the Compose file gives ``http://pot:4416``. The default is a
    #: sidecar on this machine.
    pot_base_url: str = "http://127.0.0.1:4416"

    @field_validator("pot_base_url")
    @classmethod
    def _sidecar_address(cls, value: str) -> str:
        # The plugin's own check. Imported here: this module loads before the plugins.
        from ..builtin.source_youtube.argv import check_pot_base_url

        return check_pot_base_url(value)


class ImportSettings(_Section):
    #: The import roots (IMP-1): directories on this machine that ``import-dir``
    #: and the Ingest screen may scan and copy ``.m4a`` files from. Nothing
    #: outside them is ever read for an import, and nothing in them is ever
    #: changed. Empty (the default), local import is off. Each must be an
    #: absolute path; the container's Compose file mounts one at ``/import``.
    #: From the environment or a secret: a JSON list (``["/import"]``) or
    #: comma-separated (``/import,/music/incoming``).
    roots: Annotated[list[Path], NoDecode] = []

    @field_validator("roots", mode="before")
    @classmethod
    def _list_from_text(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        if value.lstrip().startswith("["):
            with suppress(ValueError):
                return json.loads(value)
        return [part for part in (p.strip() for p in value.split(",")) if part]

    @field_validator("roots")
    @classmethod
    def _absolute_and_distinct(cls, value: list[Path]) -> list[Path]:
        roots: list[Path] = []
        for path in value:
            if not path.is_absolute():
                raise ValueError(f"{str(path)!r} is not an absolute path")
            roots.append(Path(os.path.normpath(path)))
        return list(dict.fromkeys(roots))


class LogSettings(_Section):
    #: The form of ``serve``'s log, which goes to standard output, one line per
    #: event (OPS-2): ``text``, for a person to read, or ``json``, an object per
    #: line, for a log collector. Both give the time, the level and, for a job's
    #: event, the job's id.
    format: LogFormat = "text"


class DevelopmentSettings(_Section):
    #: For development and the browser end-to-end tests only; never turn it on
    #: in an install that keeps real recordings. On, the server runs a fake job
    #: kind (``development.fake``, ``boardtape.jobs.fake``) that counts through
    #: steps and succeeds or fails on request, and ``POST
    #: /api/v1/development/fake-jobs`` queues one, for a signed-in administrator.
    #: Off (the default), the worker has no handler for that kind and the route
    #: answers 404. ``serve`` logs a warning at startup while it is on.
    fake_jobs: bool = False
    #: For development and the browser end-to-end tests only: the Python
    #: package index that *Update yt-dlp now* downloads from, in place of
    #: ``https://pypi.org/simple/`` (SRC-8). Its simple API's JSON form (PEP 691)
    #: is read. Plain ``http`` is allowed for it, and for files on its own host
    #: only. ``serve`` logs a warning at startup while it is set.
    package_index: str | None = None

    @field_validator("package_index")
    @classmethod
    def _index_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        try:
            parts = urlsplit(value)
            parts.port  # noqa: B018 - raises ValueError on a bad port
        except ValueError:
            parts = None
        if parts is None or parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("must be an absolute http(s) URL, e.g. http://127.0.0.1:8080/simple/")
        if parts.username is not None or parts.password is not None:
            raise ValueError("must not contain a user name or password")
        if parts.query or parts.fragment:
            raise ValueError("must not have a query or a fragment")
        return value if value.endswith("/") else value + "/"


def config_file() -> Path:
    """The YAML file to read.

    Raises if ``BOARDTAPE_CONFIG`` names a missing file, or if the file exists
    but is not a regular file: falling back to the defaults there could mean a
    fresh SQLite database instead of the configured one.
    """
    explicit = os.environ.get(CONFIG_ENV)
    path = Path(explicit).expanduser() if explicit else Path(DEFAULT_CONFIG)
    problem = _file_problem(path)
    if problem is None:
        return path
    if explicit:
        raise SettingsError(
            f"{CONFIG_ENV}={explicit} {problem} (unset {CONFIG_ENV} to run without a config file)"
        )
    if problem == "does not exist":
        return path
    if problem.startswith("cannot"):
        raise SettingsError(f"{path.absolute()} {problem}")
    hint = (
        " (Docker creates a directory when a bind-mounted file is missing on the host)"
        if problem == "is a directory"
        else ""
    )
    raise SettingsError(f"{path.absolute()} {problem}; it must be a regular file{hint}")


def secrets_dir() -> Path:
    return Path(os.environ.get(SECRETS_ENV) or DEFAULT_SECRETS_DIR)


class _YamlSource(YamlConfigSettingsSource):
    """config.yaml, with one-line errors for unreadable or malformed files."""

    def _read_file(self, file_path: Any) -> dict[str, Any]:
        raw = _read_capped(Path(file_path), MAX_CONFIG_BYTES, str(file_path))
        try:
            text = raw.decode("utf-8")  # whatever the locale: YAML is UTF-8
        except UnicodeDecodeError as exc:
            raise SettingsError(
                f"{file_path} is not UTF-8 text (byte 0x{raw[exc.start]:02x} at offset {exc.start})"
            ) from None
        try:
            data = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:
            # Only the position and the parser's complaint: no snippet of the file.
            mark = getattr(exc, "problem_mark", None)
            where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
            problem = getattr(exc, "problem", None) or type(exc).__name__
            raise SettingsError(f"{file_path} is not valid YAML{where}: {problem}") from None
        if not isinstance(data, dict):
            raise SettingsError(
                f"{file_path} must be a mapping of settings (key: value), "
                f"not a {type(data).__name__}"
            )
        return data


@cache
def _setting_names() -> frozenset[str]:
    """Every name a Docker secret may have: ``data_dir``, ``database__url`` ..."""
    names: set[str] = set()
    for name, field in Settings.model_fields.items():
        names.add(name)
        section = field.annotation
        if isinstance(section, type) and issubclass(section, BaseModel):
            names.update(f"{name}__{sub}" for sub in section.model_fields)
    return frozenset(names)


class _SecretsSource(NestedSecretsSettingsSource):
    """Docker secrets: reads only the files named after a setting.

    ``/run/secrets`` usually holds other services' secrets too; those are never
    opened (nor their sizes added up, as pydantic-settings does for the whole
    directory), so an unreadable or large one cannot break startup. Each secret
    that is read is capped at ``MAX_SECRET_BYTES`` instead.
    """

    def validate_secrets_path(self, path: Path) -> None:
        # Replaces pydantic-settings' check, which also refuses a directory whose
        # files add up to more than 16 MiB (one TLS bundle of another service).
        if path.is_dir():
            return
        if path.exists():
            raise SettingsError(f"secrets directory {path} is not a directory")
        if self.secrets_dir_missing == "error":
            raise SettingsError(
                f"secrets directory {path} does not exist "
                f"(unset {SECRETS_ENV} to use {DEFAULT_SECRETS_DIR}, which may be absent)"
            )

    @classmethod
    def load_secrets(cls, path: Path, max_size: int | None = None) -> dict[str, str]:
        # max_size: pydantic-settings >= 2.16.4 passes the directory-wide limit,
        # which is deliberately ignored here (see the class docstring).
        del max_size
        wanted = _setting_names()
        secrets: dict[str, str] = {}
        if not path.is_dir():  # missing: validate_secrets_path decided it is fine
            return secrets
        try:
            entries = sorted(path.iterdir())
        except OSError as exc:
            raise SettingsError(f"cannot list secrets in {path}: {exc.strerror or exc}") from None
        root = path.resolve()
        for entry in entries:
            if entry.name.lower() not in wanted:
                continue
            what = f"secret {entry}"
            # Named after a setting, so meant for us: anything but a readable file
            # is an error, never a silent fall back to the default.
            problem = _file_problem(entry)
            if problem is not None:
                raise SettingsError(f"{what} {problem}; it must be a file holding the value")
            # Same guard as pydantic-settings: never follow a link out of the directory.
            if root not in entry.resolve().parents:
                raise SettingsError(f"{what} links outside {path}; copy the value into the file")
            raw = _read_capped(entry, MAX_SECRET_BYTES, what)
            try:
                value = raw.decode("utf-8").strip()
            except UnicodeDecodeError:
                raise SettingsError(f"cannot read {what}: not UTF-8 text") from None
            if not value:
                # Not "unset" as an empty env var is: an empty database__url would
                # quietly mean SQLite, an empty data_dir the working directory.
                raise SettingsError(f"{what} is empty; give it a value or remove the file")
            secrets[entry.name] = value
        return secrets


#: The prefix of deploy/compose/compose.yaml's interpolation variables, which
#: compose reads from .env. The server never reads a name with it (ADR-0019).
COMPOSE_ENV_PREFIX = "BT_"
#: Names that 0.1.0a1 read, and what they are called now (ADR-0019).
RENAMED_ENV = {
    "BOARDTAPE_FFMPEG": f"{ENV_PREFIX}TOOLS__FFMPEG",
    "BOARDTAPE_FFPROBE": f"{ENV_PREFIX}TOOLS__FFPROBE",
    **{
        f"BOARDTAPE_{name}": f"{COMPOSE_ENV_PREFIX}{name}"
        for name in ("VERSION", "BIND", "PORT", "BASE_URL", "ALLOWED_HOSTS", "DATA", "LIBRARY")
    },
}


def _env_hint(name: str) -> str:
    """What a mistyped or renamed ``BOARDTAPE_*`` name probably meant."""
    renamed = RENAMED_ENV.get(name.upper())
    if renamed is not None and renamed.startswith(COMPOSE_ENV_PREFIX):
        return (
            f"renamed to {renamed}, a docker compose variable: "
            "keep it in .env, out of the container environment"
        )
    if renamed is not None:
        return f"renamed to {renamed}"
    rest = name[len("BOARDTAPE_") :].lstrip("_").lower()
    for setting in sorted(_setting_names()):
        if rest in (setting, setting.replace("__", "_"), setting.rsplit("__", 1)[-1]):
            return f"did you mean {ENV_PREFIX}{setting.upper()}?"
    return f"settings take two underscores: {ENV_PREFIX}<SECTION>__<KEY>"


def _check_single_underscore_env() -> None:
    """Refuse ``BOARDTAPE_*`` names that nothing reads (names only, never values)."""
    unknown = sorted(
        name
        for name in os.environ
        if name.upper().startswith("BOARDTAPE_")
        and not name.upper().startswith(ENV_PREFIX)
        and name not in KNOWN_ENV
    )
    if unknown:
        problems = "; ".join(f"{name} ({_env_hint(name)})" for name in unknown)
        raise SettingsError(f"unknown environment variable(s): {problems}")


def _warn_unknown_env() -> None:
    """Log ``BOARDTAPE__*`` variables that set nothing (they are otherwise ignored)."""
    known = Settings.model_fields.keys()
    for name in os.environ:
        if not name.upper().startswith(ENV_PREFIX):
            continue
        top = name[len(ENV_PREFIX) :].split("__", 1)[0].lower()
        if top not in known:
            log.warning("ignoring environment variable %s: Boardtape has no such setting", name)


def _names_in(value: object) -> dict[str, Any] | None:
    """The names a source gives, nested, without a value: None for what is not a section."""
    if isinstance(value, BaseModel):
        value = {name: getattr(value, name) for name in value.model_fields_set}
    if isinstance(value, dict):
        return {str(name): _names_in(inner) for name, inner in value.items()}
    return None


#: The sources of the ``Settings`` being built, for its ``_given``.
_SOURCES: ContextVar[list[tuple[str, str, PydanticBaseSettingsSource]]] = ContextVar("_SOURCES")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter="__",
        env_ignore_empty=True,
        # Unknown keys in config.yaml or Settings(...) are errors. The environment
        # and secrets sources only ever pick up names that match a field, so
        # unrelated BOARDTAPE__* variables never reach validation (they are
        # logged by _warn_unknown_env instead).
        extra="forbid",
        # Errors name the field, never its value: database.url holds a password.
        hide_input_in_errors=True,
        yaml_file_encoding="utf-8",
    )

    #: Which names each source gave, highest priority first, with the source's
    #: kind and place, and never a value: ``config.effective`` says from it where
    #: each setting came from (CFG-2).
    _given: list[tuple[str, str, dict[str, Any]]] = PrivateAttr(default_factory=list)

    def __init__(self, **values: Any) -> None:
        sources: list[tuple[str, str, PydanticBaseSettingsSource]] = []
        token = _SOURCES.set(sources)
        try:
            super().__init__(**values)
        finally:
            _SOURCES.reset(token)
        # A source read its file or the environment when it was made: this reads nothing again.
        self._given = [(kind, place, _names_in(source()) or {}) for kind, place, source in sources]

    data_dir: Path = Path("data")
    #: Where jobs work: scratch space for downloads, on disk rather than in
    #: memory, so a download needs free disk space, not free memory (ADR-0016,
    #: PERF-5). Not the process's working directory. Defaults to ``work`` in
    #: ``data_dir`` (filled in by ``_default_work_dir``); ``serve`` creates it ``0700``.
    work_dir: Path = Path("data/work")
    database: DatabaseSettings = DatabaseSettings()
    server: ServerSettings = ServerSettings()
    cors: CorsSettings = CorsSettings()
    web: WebSettings = WebSettings()
    home_assistant: HomeAssistantSettings = HomeAssistantSettings()
    tools: ToolsSettings = ToolsSettings()
    #: ``imports.roots`` in config.yaml, ``BOARDTAPE__IMPORTS__ROOTS`` in the environment.
    imports: ImportSettings = ImportSettings()
    youtube: YouTubeSettings = YouTubeSettings()
    log: LogSettings = LogSettings()
    development: DevelopmentSettings = DevelopmentSettings()

    @field_validator("data_dir", "work_dir", mode="before")
    @classmethod
    def _non_empty_dir(cls, value: object) -> object:
        # Path("") is ".": the database would land in whatever the working
        # directory is. Same rule as an empty secret; "." is still allowed.
        if isinstance(value, str) and not value.strip():
            raise ValueError("must not be empty (write '.' to mean the working directory)")
        return value

    @model_validator(mode="after")
    def _default_database(self) -> Settings:
        if not self.database.url:
            # Quoted: make_url() percent-decodes the path, and "?" or "#" would end it.
            path = quote((self.data_dir / "boardtape.db").as_posix(), safe="/")
            self.database = self.database.model_copy(update={"url": f"sqlite+aiosqlite:///{path}"})
        return self

    @model_validator(mode="after")
    def _default_work_dir(self) -> Settings:
        # Every source's values reach __init__, so a work_dir set anywhere is in
        # model_fields_set; otherwise it follows data_dir.
        if "work_dir" not in self.model_fields_set:
            self.work_dir = self.data_dir / "work"
        return self

    @model_validator(mode="after")
    def _app_mode_trusts_the_socket_peer(self) -> Settings:
        # ADR-0023 decision 4: in app mode the TCP peer tells an Ingress request
        # from a forged one, and proxy-header handling would replace it with a
        # value from X-Forwarded-For.
        if self.home_assistant.enabled and self.server.forwarded_allow_ips is not None:
            raise ValueError(
                "server.forwarded_allow_ips must be unset when home_assistant.enabled is on: "
                "inside Home Assistant the peer address must be the socket's"
            )
        return self

    @model_validator(mode="after")
    def _own_port_in_app_mode_only(self) -> Settings:
        # ADR-0023 decision 26: HA-10's port is the Home Assistant app's, and a
        # listener of its own.
        port = self.home_assistant.port
        if port is None:
            return self
        if not self.home_assistant.enabled:
            raise ValueError("home_assistant.port needs home_assistant.enabled on")
        if port == self.server.port:
            raise ValueError("home_assistant.port must differ from server.port")
        return self

    @property
    def database_url(self) -> str:
        assert self.database.url is not None  # filled by the validator
        return self.database.url

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        _check_single_underscore_env()
        _warn_unknown_env()
        # Settings(_secrets_dir=...) still wins over the default directory. A
        # directory named explicitly must exist; the default may be absent.
        init_dir = getattr(file_secret_settings, "secrets_dir", None)
        explicit = bool(init_dir or os.environ.get(SECRETS_ENV))
        directory = init_dir or secrets_dir()
        secrets = _SecretsSource(
            file_secret_settings,
            secrets_dir=directory,
            secrets_dir_missing="error" if explicit else "ok",
            secrets_prefix="",
            secrets_nested_delimiter="__",
        )
        file = config_file()
        # Highest priority first: explicit init values, env, Docker secrets, YAML.
        sources = (
            ("override", "", init_settings),
            ("environment", "", env_settings),
            ("secret_file", str(directory), secrets),
            ("config_file", str(file), _YamlSource(settings_cls, yaml_file=file)),
        )
        _SOURCES.get([]).extend(sources)
        return tuple(source for _, _, source in sources)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
