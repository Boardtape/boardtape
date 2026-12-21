# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Plugin instances: settings, validation, live plugin objects, health (CFG-3, CFG-5, CFG-6).

A plugin instance is one configured use of an installed plugin: a row of
``plugin_instances`` with its kind, its plugin's id, a name, whether it is
enabled, and the plugin's settings. This module holds the rules the routes in
``api.v1.plugins`` and, later, the pipeline apply to them.

**Secret fields.** A plugin declares a secret as a top-level
``pydantic.SecretStr`` field of its ``config_model``, which may be optional
(``SecretStr | None``) (ADR-0011). ``secret_fields`` finds them. Their values
never go into ``plugin_instances.config``: each is encrypted into the
``secrets`` table (``boardtape.secrets``). A ``SecretStr`` anywhere else in the
model (inside a list or a nested model) or a ``SecretBytes`` could not be kept
apart that way: the registry quarantines such a plugin, and ``validate_config``
refuses it too. ``unsupported_secrets`` names those fields
(``plugins.secret_fields``).

**Validation** (CFG-3). ``validate_config`` checks the settings and the
secrets together against the plugin's ``config_model``, so the plugin's own
validators see every value. A failure raises ``ConfigInvalid``, with one
``ConfigProblem`` per field, located under ``config`` or ``secrets``. Its
messages never hold a submitted secret value: each is removed from them, and
the redactor removes any other secret it knows. ``stored_config`` is the
validated settings as ``plugin_instances.config`` keeps them: the fields that
were given, normalised by the model, without the secret ones.

**State.** ``PluginInstances.check`` says whether an instance could run now:
``ready``, ``disabled``, ``plugin_unavailable`` (its plugin is not installed,
or failed to load) or ``invalid_configuration`` (its stored settings no longer
validate, for example after the plugin was upgraded, or a required secret is
missing or was stored with another secrets key). Each state but ``ready``
comes with a message and a hint. More states may be added.

**Live objects** (ADR-0001). ``PluginInstances`` builds one plugin object per
instance, as ``cls(config, context)``, when it is first needed, and keeps it.
``forget`` calls the object's ``aclose()`` when the instance is reconfigured
or disabled, and ``aclose`` does so for every one at shutdown. The context is
an ``InstanceContext``: the instance's id, a logger that redacts every record
(``boardtape.jobs.redact.RedactingFilter``), an HTTP client of the instance's
own and the instance's decrypted secrets, which the plugin reads with
``context.secrets.get(field)``. The validated ``config`` holds the secret
fields too, as ``SecretStr``.

**Hosts** (ADR-0028, SEC-5). The instance's HTTP client
(``plugins.outbound``) contacts only the hosts the plugin declares in its
``hosts``, which are read once, after the plugin is built. A declaration that
is not valid makes the instance unavailable, with a message that names the
entry. The client is closed after the plugin's ``aclose()``. The client given
to ``PluginInstances`` itself is the core's own, for the core's own requests
(the preview's thumbnail): no plugin gets it.

**Health** (CFG-5). ``check_health`` runs the plugin's ``health()`` with a
time limit and returns a ``PluginHealth``. Anything that keeps it from
answering is a ``fail`` result, never an error: an instance that cannot be
built, a plugin that raises or does not answer in time, or an answer that is
not a ``PluginHealth``. The plugin's message and hint are redacted before they
are returned, since a plugin may put a secret in them.

**Test notification** (PLY-7). ``send_test_notification`` asks a player
instance's plugin to ``notify`` an empty batch, which the SDK defines as a test
notification, with the same time limit as a health check, and returns its
``NotifyResult``. As with health, anything that keeps the plugin from
answering is a result that was not delivered, never an error, and the
detail is redacted. The call is not a job: its ``JobContext`` is a
``CallContext``, whose work directory is a private temporary one, removed
when the call returns. Like every ``JobContext`` it has no HTTP client: the
plugin uses its instance's.

**Without an instance.** ``without_instance`` builds a plugin object with
default settings and no secrets, for a plugin that ships with Boardtape
(``LoadedPlugin.first_party``) and whose every setting has a default
(``accepts_defaults``). The pipeline uses it for a built-in setlist importer,
since a fresh install has no setlist instance (work package 5.2, the product
owner's answer 1 on #200). A third-party plugin always needs an instance. The
object is kept, as an instance's is, and closed by ``aclose``.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
import types
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import httpx
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import HealthStatus, NotifyResult, PluginError, PluginHealth

from ..db.models import PluginInstance, PluginKind
from ..errors import BoardtapeError
from ..jobs.redact import REDACTED, RedactingFilter, redact
from ..secrets import SecretsKey, StoredSecrets, load_secrets
from .outbound import DeclaredHosts, declared_hosts, instance_client
from .registry import LoadedPlugin, QuarantinedPlugin
from .secret_fields import secret_fields, unsupported_secrets

__all__ = [
    "GROUP_KINDS",
    "HEALTH_TIMEOUT",
    "KIND_GROUPS",
    "PLUGIN_LOGGER",
    "CallContext",
    "ConfigInvalid",
    "ConfigProblem",
    "InstanceCheck",
    "InstanceContext",
    "InstanceState",
    "InstanceUnavailable",
    "PluginInstances",
    "accepts_defaults",
    "secret_fields",
    "stored_config",
    "unsupported_secrets",
    "validate_config",
]

log = logging.getLogger(__name__)

#: ``plugin_instances.kind`` for each entry-point group.
GROUP_KINDS: Final[Mapping[str, str]] = types.MappingProxyType(
    {
        "boardtape.sources": PluginKind.SOURCE,
        "boardtape.setlists": PluginKind.SETLIST,
        "boardtape.storage": PluginKind.STORAGE,
        "boardtape.players": PluginKind.PLAYER,
    }
)
#: The entry-point group of each kind.
KIND_GROUPS: Final[Mapping[str, str]] = types.MappingProxyType(
    {kind: group for group, kind in GROUP_KINDS.items()}
)

#: The parent of every plugin instance's logger.
PLUGIN_LOGGER: Final = logging.getLogger("boardtape.plugins.instance")

#: How long, in seconds, a plugin's ``health()``, or a test notification, may take.
HEALTH_TIMEOUT: Final = 30.0
#: How long, in seconds, a plugin's ``aclose()`` may take.
CLOSE_TIMEOUT: Final = 10.0


class InstanceState:
    """Known values of an instance's state (see the module docstring). More may be added."""

    READY: Final = "ready"
    DISABLED: Final = "disabled"
    PLUGIN_UNAVAILABLE: Final = "plugin_unavailable"
    INVALID_CONFIGURATION: Final = "invalid_configuration"


# ---------------------------------------------------------------- validation


@dataclass(frozen=True)
class ConfigProblem:
    """One field a configuration is refused for.

    ``location`` is ``config`` or ``secrets``; ``field`` the dotted path within
    it, ``""`` for the configuration as a whole.
    """

    location: str
    field: str
    message: str
    code: str


class ConfigInvalid(BoardtapeError):
    """The plugin refused the configuration; ``problems`` says where and why."""

    code = "plugin_instance.config_invalid"

    def __init__(self, problems: Iterable[ConfigProblem], message: str | None = None) -> None:
        self.problems = list(problems)
        super().__init__(
            message or "The plugin refused these settings.",
            hint="Correct the fields listed and save again.",
        )


def _scrub(text: str, secret_values: Iterable[str]) -> str:
    """``text`` without any of ``secret_values``, nor any secret the redactor knows."""
    for value in sorted({v for v in secret_values if v}, key=len, reverse=True):
        text = text.replace(value, REDACTED)
    return redact(text)


def validate_config(
    model: type[BaseModel], config: Mapping[str, Any], secrets: Mapping[str, str]
) -> BaseModel:
    """``config`` with ``secrets``, validated by ``model``. Raises ``ConfigInvalid``.

    ``config`` must not name a secret field, nor ``secrets`` anything else;
    either is a ``ConfigProblem`` of its own.
    """
    secret_names = secret_fields(model)
    problems: list[ConfigProblem] = []
    unsupported = unsupported_secrets(model)
    if unsupported:
        raise ConfigInvalid(
            [
                ConfigProblem(
                    "config",
                    name,
                    "This plugin keeps a secret in a field Boardtape cannot store apart from "
                    "the other settings, so it cannot be configured.",
                    "secret_field_unsupported",
                )
                for name in unsupported
            ],
            "This plugin cannot be configured: it declares a secret Boardtape cannot store.",
        )
    for name in config:
        if name in secret_names:
            problems.append(
                ConfigProblem(
                    "config",
                    name,
                    "This field is secret: send its value under secrets.",
                    "secret_field",
                )
            )
    for name in secrets:
        if name not in secret_names:
            problems.append(
                ConfigProblem(
                    "secrets", name, "The plugin has no secret field of this name.", "unknown"
                )
            )
    if problems:
        raise ConfigInvalid(problems)
    values = secrets.values()
    try:
        return model.model_validate({**config, **secrets})
    except ValidationError as exc:
        found = []
        for error in exc.errors(include_input=False, include_url=False, include_context=False):
            loc = tuple(str(part) for part in error.get("loc", ()))
            if loc and loc[0] in secret_names:
                location, path = "secrets", loc[0]
            else:
                location, path = "config", ".".join(loc)
            found.append(
                ConfigProblem(
                    location, path, _scrub(str(error.get("msg", "")), values), error["type"]
                )
            )
        raise ConfigInvalid(found) from None
    except Exception as exc:  # a plugin's validator that raised something pydantic doesn't catch
        log.warning("a plugin's configuration check raised %s", type(exc).__name__)
        raise ConfigInvalid(
            [
                ConfigProblem(
                    "config",
                    "",
                    f"The plugin's check of these settings failed ({type(exc).__name__}).",
                    "check_failed",
                )
            ]
        ) from None


def stored_config(validated: BaseModel) -> dict[str, Any]:
    """``validated`` as ``plugin_instances.config`` keeps it: given fields, secrets left out.

    Raises ``ConfigInvalid`` if the model cannot write them as JSON.
    """
    secret_names = set(secret_fields(type(validated)))
    try:
        return validated.model_dump(mode="json", exclude=secret_names, exclude_unset=True)
    except Exception as exc:  # a setting the plugin's model cannot write as JSON
        log.warning("a plugin's settings could not be stored: %s", type(exc).__name__)
        raise ConfigInvalid(
            [
                ConfigProblem(
                    "config",
                    "",
                    f"The plugin's settings cannot be stored ({type(exc).__name__}).",
                    "not_storable",
                )
            ]
        ) from None


def accepts_defaults(model: type[BaseModel]) -> bool:
    """Whether ``model`` takes empty settings and no secrets: every setting has a default."""
    try:
        stored_config(validate_config(model, {}, {}))
    except ConfigInvalid:
        return False
    return True


# ---------------------------------------------------------------- the instances


@dataclass(frozen=True)
class InstanceContext:
    """The ``boardtape_sdk.PluginContext`` an instance's plugin object is built with."""

    instance_id: str
    log: logging.Logger
    http: httpx.AsyncClient
    secrets: StoredSecrets


@dataclass(frozen=True)
class InstanceCheck:
    """Whether an instance could run now, and what it would run with."""

    state: str
    message: str | None = None
    hint: str | None = None
    #: The validated configuration, secrets included; None unless it validated.
    config: BaseModel | None = field(default=None, repr=False)
    secrets: StoredSecrets = field(default_factory=StoredSecrets, repr=False)
    #: Why each field of the stored configuration is refused, when it is.
    problems: tuple[ConfigProblem, ...] = ()


class CallContext:
    """The ``boardtape_sdk.JobContext`` of a plugin call that is not a job: a test notification.

    Progress and warnings go to the instance's log, since there is no job to
    keep them; nothing ever cancels it but the time limit.
    """

    def __init__(self, job_id: str, workdir: Path, log: logging.Logger):
        self._job_id = job_id
        self._workdir = workdir
        self._log = log

    @property
    def job_id(self) -> str:
        return self._job_id

    @property
    def workdir(self) -> Path:
        return self._workdir

    @property
    def log(self) -> logging.Logger:
        return self._log

    @property
    def cancelled(self) -> bool:
        return False

    def progress(
        self,
        fraction: float | None = None,
        *,
        stage: str | None = None,
        message: str | None = None,
        done: int | None = None,
        total: int | None = None,
    ) -> None:
        return None

    def emit_warning(self, code: str, message: str, *, hint: str | None = None) -> None:
        self._log.warning("%s: %s", code, message)


class InstanceUnavailable(BoardtapeError):
    """An instance that cannot be used now: disabled, its plugin missing, or misconfigured."""

    code = "plugin_instance.unavailable"


def _instance_logger(row: PluginInstance) -> logging.Logger:
    """The logger a plugin instance writes to: redacted before any handler sees it (SEC-7).

    Made directly, not registered with the logging module, so instances that
    come and go do not pile up; its parent, ``PLUGIN_LOGGER``, passes records
    on to the server's log.
    """
    logger = logging.Logger(f"{PLUGIN_LOGGER.name}.{row.kind}.{row.plugin}.{row.id}")
    logger.parent = PLUGIN_LOGGER
    logger.addFilter(RedactingFilter())
    return logger


def _describe(exc: BaseException) -> tuple[str, str | None]:
    """A message and hint for ``exc`` that a person may read: redacted, never a traceback."""
    if isinstance(exc, PluginError | BoardtapeError):
        return redact(exc.message), redact(exc.hint) if exc.hint else None
    text = redact(str(exc))
    return (f"{type(exc).__name__}: {text}" if text else type(exc).__name__), None


async def _build(
    plugin: LoadedPlugin,
    config: BaseModel,
    instance_id: str,
    logger: logging.Logger,
    secrets: StoredSecrets,
    transport: httpx.AsyncBaseTransport | None,
) -> tuple[object, httpx.AsyncClient]:
    """A plugin object with a client of its own, which contacts only its ``hosts`` (ADR-0028).

    Raises ``InstanceUnavailable`` for a declaration that is not valid, and
    passes on what the plugin's constructor raises; either way nothing is left open.
    """
    declared = DeclaredHosts()
    client = instance_client(declared, logger, transport)
    context = InstanceContext(instance_id=instance_id, log=logger, http=client, secrets=secrets)
    try:
        live = plugin.cls(config, context)
    except BaseException:
        await client.aclose()
        raise
    try:
        declared.hosts = declared_hosts(live)
    except ValueError as exc:
        await _close_quietly(instance_id, live)
        await client.aclose()
        raise InstanceUnavailable(
            f"The plugin declares hosts that are not valid: {exc}",
            hint="Check the addresses in the instance's settings. If they are right, "
            "report this to the plugin's authors.",
        ) from None
    return live, client


async def _close_quietly(instance_id: int | str, live: object) -> None:
    try:
        async with asyncio.timeout(CLOSE_TIMEOUT):
            await live.aclose()  # type: ignore[attr-defined]  # the registry checked it
    except Exception as exc:  # a plugin that fails to close does not stop the others
        log.warning("plugin instance %s did not close cleanly: %s", instance_id, type(exc).__name__)


class PluginInstances:
    """The installed plugins an instance can use, and each instance's live plugin object.

    ``http`` is the core's own client, for the core's own requests: no plugin
    gets it (ADR-0028 decision 10). Each instance's plugin gets a client of its
    own, which this closes with it. ``transport`` is for tests: what those
    clients send through, in place of the network.
    """

    def __init__(
        self,
        plugins: Iterable[LoadedPlugin | QuarantinedPlugin],
        key: SecretsKey,
        http: httpx.AsyncClient,
        *,
        health_timeout: float = HEALTH_TIMEOUT,
        defaults: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.key = key
        self._transport = transport
        self._defaults = dict(defaults or {})
        self.http = http
        self.health_timeout = health_timeout
        self._plugins: dict[tuple[str, str], LoadedPlugin] = {}
        self._quarantined: dict[tuple[str, str], QuarantinedPlugin] = {}
        # Each of them: two may claim one id, and an unreadable distribution has no kind.
        self._failed: list[tuple[str | None, QuarantinedPlugin]] = []
        for plugin in plugins:
            if isinstance(plugin, QuarantinedPlugin) and not plugin.group:
                self._failed.append((None, plugin))
                continue
            kind = GROUP_KINDS.get(plugin.group)
            if kind is None:
                continue
            if isinstance(plugin, LoadedPlugin):
                self._plugins[(kind, plugin.name)] = plugin
            else:
                self._quarantined[(kind, plugin.name)] = plugin
                self._failed.append((kind, plugin))
        self._live: dict[int, object] = {}
        self._clients: dict[int, httpx.AsyncClient] = {}
        self._locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._builtin: dict[tuple[str, str], object] = {}
        self._builtin_clients: dict[tuple[str, str], httpx.AsyncClient] = {}
        self._builtin_lock = asyncio.Lock()

    # ------------------------------------------------------------ the plugins

    def plugin(self, kind: str, name: str) -> LoadedPlugin | None:
        """The loaded plugin of ``kind`` with id ``name``, if there is one."""
        return self._plugins.get((kind, name))

    def plugins(self) -> list[tuple[str, LoadedPlugin]]:
        """Every loaded plugin of the four kinds, with its kind, by kind and id."""
        return [(kind, self._plugins[(kind, name)]) for kind, name in sorted(self._plugins)]

    def defaults(self, kind: str, name: str) -> Mapping[str, Any]:
        """The settings the deployment gives ``kind``'s plugin ``name`` when an instance has none.

        They come from the boot-time settings (``boardtape.api.app``), and only
        for a first-party plugin: they stand in for the defaults of its model,
        and are never stored with an instance.
        """
        plugin = self.plugin(kind, name)
        return self._defaults.get((kind, name), {}) if plugin and plugin.first_party else {}

    def config_schema(self, kind: str, name: str) -> dict[str, Any] | None:
        """The JSON Schema of a loaded plugin's settings, with the deployment's defaults.

        None when the plugin's settings cannot be described.
        """
        plugin = self.plugin(kind, name)
        if plugin is None:
            return None
        try:
            schema = plugin.cls.config_model.model_json_schema()
        except Exception:  # a model pydantic cannot describe: the plugin's bug, not the caller's
            return None
        properties = schema.get("properties", {})
        for field_name, value in self.defaults(kind, name).items():
            if field_name in properties:
                properties[field_name] = {**properties[field_name], "default": value}
        return schema

    def failed(self) -> list[tuple[str | None, QuarantinedPlugin]]:
        """Every plugin that failed to load, with its kind, by kind and id.

        The kind is None for a package whose metadata cannot be read, which
        cannot say what plugins it has.
        """
        return sorted(self._failed, key=lambda f: (f[0] or "", f[1].name, f[1].value))

    # ------------------------------------------------------------ the state

    async def check(self, db: AsyncSession, row: PluginInstance) -> InstanceCheck:
        """Whether ``row`` could run now; its validated configuration when it could."""
        plugin = self.plugin(row.kind, row.plugin)
        if plugin is None:
            if (row.kind, row.plugin) in self._quarantined:
                message = f"The {row.kind} plugin {row.plugin!r} failed to load."
                hint = "The plugin list shows why. Fix or reinstall the plugin, then restart."
            else:
                message = f"The {row.kind} plugin {row.plugin!r} is not installed."
                hint = "Install the plugin again and restart, or use another instance."
            return InstanceCheck(InstanceState.PLUGIN_UNAVAILABLE, message, hint)
        secrets = await load_secrets(db, self.key, row.id)
        # A secret that cannot be read makes the instance invalid even when the
        # field is optional: running without it would surprise whoever set it.
        problems = [
            ConfigProblem("secrets", name, f"{reason} Set it again.", "unreadable")
            for name, reason in secrets.unreadable.items()
        ]
        config: BaseModel | None = None
        try:
            config = validate_config(
                plugin.cls.config_model,
                {**self.defaults(row.kind, row.plugin), **row.config},
                secrets.values,
            )
        except ConfigInvalid as exc:
            problems += [
                p
                for p in exc.problems
                if not (p.location == "secrets" and p.field in secrets.unreadable)
            ]
        if problems or config is None:
            message = "The saved settings are not valid for this version of the plugin."
            hint = "Edit the instance and save its settings again."
            if secrets.unreadable:
                # A job that fails for this says so (SRC-3): there is no field beside it.
                message = "A saved secret cannot be read: " + " ".join(
                    f"{name}: {reason}" for name, reason in secrets.unreadable.items()
                )
                hint = "Set it again, or clear it, in the instance's settings."
            return InstanceCheck(
                InstanceState.INVALID_CONFIGURATION,
                message,
                hint,
                secrets=secrets,
                problems=tuple(problems),
            )
        if not row.enabled:
            return InstanceCheck(
                InstanceState.DISABLED,
                "The instance is disabled.",
                "Enable it to use it.",
                config=config,
                secrets=secrets,
            )
        return InstanceCheck(InstanceState.READY, config=config, secrets=secrets)

    # ------------------------------------------------------------ live objects

    async def get(
        self, db: AsyncSession, row: PluginInstance, *, allow_disabled: bool = False
    ) -> object:
        """The live plugin object of ``row``, built the first time it is asked for.

        Raises ``InstanceUnavailable`` when the instance cannot run, and passes
        on what the plugin's constructor raises.
        """
        async with self._locks[row.id]:
            live = self._live.get(row.id)
            if live is not None:
                return live
            check = await self.check(db, row)
            usable = check.state == InstanceState.READY or (
                allow_disabled and check.state == InstanceState.DISABLED
            )
            if not usable or check.config is None:
                raise InstanceUnavailable(
                    check.message or "The instance cannot run.", hint=check.hint
                )
            plugin = self.plugin(row.kind, row.plugin)
            assert plugin is not None  # check() said so
            live, client = await _build(
                plugin,
                check.config,
                row.uid,
                _instance_logger(row),
                check.secrets,
                self._transport,
            )
            self._live[row.id] = live
            self._clients[row.id] = client
            return live

    def runs_without_instance(self, kind: str, name: str) -> bool:
        """Whether ``without_instance`` can build ``kind``'s plugin ``name``."""
        plugin = self.plugin(kind, name)
        return (
            plugin is not None and plugin.first_party and accepts_defaults(plugin.cls.config_model)
        )

    async def without_instance(self, kind: str, name: str) -> object:
        """The live object of a built-in plugin with default settings, built once (see above).

        Raises ``InstanceUnavailable`` for a plugin that is not installed, is
        not first-party, or has a setting without a default.
        """
        async with self._builtin_lock:
            live = self._builtin.get((kind, name))
            if live is not None:
                return live
            plugin = self.plugin(kind, name)
            if plugin is None:
                raise InstanceUnavailable(
                    f"The {kind} plugin {name!r} is not installed.",
                    hint="Install the plugin again and restart.",
                )
            if not self.runs_without_instance(kind, name):
                raise InstanceUnavailable(
                    f"The {kind} plugin {name!r} needs an instance of its own.",
                    hint=f"Add an instance of {name} in the plugin settings, then try again.",
                )
            logger = logging.Logger(f"{PLUGIN_LOGGER.name}.{kind}.{name}.builtin")
            logger.parent = PLUGIN_LOGGER
            logger.addFilter(RedactingFilter())
            settings = self.defaults(kind, name)
            config = validate_config(plugin.cls.config_model, settings, {})
            live, client = await _build(
                plugin, config, f"builtin:{name}", logger, StoredSecrets(), self._transport
            )
            self._builtin[(kind, name)] = live
            self._builtin_clients[(kind, name)] = client
            return live

    async def forget(self, instance_id: int) -> None:
        """Close ``instance_id``'s live object, if it has one: it was reconfigured or disabled."""
        async with self._locks[instance_id]:
            live = self._live.pop(instance_id, None)
            client = self._clients.pop(instance_id, None)
        if live is not None:
            await self._close(instance_id, live)
        if client is not None:
            await client.aclose()

    async def aclose(self) -> None:
        """Close every live object: the server is stopping."""
        for instance_id in list(self._live):
            await self.forget(instance_id)
        async with self._builtin_lock:
            builtin, self._builtin = self._builtin, {}
            clients, self._builtin_clients = self._builtin_clients, {}
        for (kind, name), live in builtin.items():
            await self._close(f"builtin:{name}", live)
            client = clients.get((kind, name))
            if client is not None:
                await client.aclose()

    async def _close(self, instance_id: int | str, live: object) -> None:
        await _close_quietly(instance_id, live)

    # ------------------------------------------------------------ health

    async def check_health(self, db: AsyncSession, row: PluginInstance) -> PluginHealth:
        """Run ``row``'s health check now (CFG-5). A problem is a ``fail`` result, never raised.

        Commits ``db`` before it waits for the plugin, so the check, which may
        take up to ``health_timeout``, holds no transaction open: on SQLite a
        write request's transaction holds the database's write lock, which the
        job worker needs (``api.deps``). The caller must have nothing pending.
        """
        check = await self.check(db, row)
        if check.config is None:
            return PluginHealth(status=HealthStatus.FAIL, message=check.message, hint=check.hint)
        try:
            live = await self.get(db, row, allow_disabled=True)
        except Exception as exc:
            message, hint = _describe(exc)
            log.warning("plugin instance %s could not be started: %s", row.id, message)
            return PluginHealth(
                status=HealthStatus.FAIL,
                message=f"The plugin could not be started: {message}",
                hint=hint or "Check the instance's settings.",
            )
        await db.commit()  # hold no transaction while the plugin answers
        try:
            result = await self._health(live)
        finally:
            if not row.enabled:  # built only for this check
                await self.forget(row.id)
        return result

    async def _health(self, live: object) -> PluginHealth:
        try:
            async with asyncio.timeout(self.health_timeout):
                answer = await live.health()  # type: ignore[attr-defined]  # the registry checked it
        except TimeoutError:
            return PluginHealth(
                status=HealthStatus.FAIL,
                message=f"The plugin did not answer within {self.health_timeout:g} seconds.",
                hint="Check that what it connects to is reachable, then check again.",
            )
        except Exception as exc:
            message, hint = _describe(exc)
            return PluginHealth(status=HealthStatus.FAIL, message=message, hint=hint)
        if not isinstance(answer, PluginHealth):
            return PluginHealth(
                status=HealthStatus.FAIL,
                message=f"The plugin answered with a {type(answer).__name__}, not a PluginHealth.",
                hint="This is a bug in the plugin: report it to its authors.",
            )
        return PluginHealth(
            status=answer.status,
            message=redact(answer.message) if answer.message else None,
            hint=redact(answer.hint) if answer.hint else None,
        )

    # ------------------------------------------------------------ test notification

    async def send_test_notification(
        self, db: AsyncSession, row: PluginInstance
    ) -> tuple[NotifyResult, str | None]:
        """Send ``row``'s player a test notification now (PLY-7): a result and a hint.

        ``row`` must be a player instance; a disabled one may be tested. A
        problem is a result that was not delivered, never raised. Commits
        ``db`` before it waits for the plugin, as ``check_health`` does.
        """
        check = await self.check(db, row)
        if check.config is None:
            return NotifyResult(delivered=False, detail=check.message), check.hint
        try:
            live = await self.get(db, row, allow_disabled=True)
        except Exception as exc:
            message, hint = _describe(exc)
            log.warning("plugin instance %s could not be started: %s", row.id, message)
            return (
                NotifyResult(delivered=False, detail=f"The plugin could not be started: {message}"),
                hint or "Check the instance's settings.",
            )
        logger = _instance_logger(row)
        await db.commit()  # hold no transaction while the plugin answers
        try:
            with tempfile.TemporaryDirectory(prefix="boardtape-test-notification-") as workdir:
                context = CallContext(f"test-notification-{row.id}", Path(workdir), logger)
                return await self._notify_test(live, context)
        finally:
            if not row.enabled:  # built only for this test
                await self.forget(row.id)

    async def _notify_test(
        self, live: object, context: CallContext
    ) -> tuple[NotifyResult, str | None]:
        try:
            async with asyncio.timeout(self.health_timeout):
                answer = await live.notify((), context)  # type: ignore[attr-defined]  # a player
        except TimeoutError:
            return (
                NotifyResult(
                    delivered=False,
                    retryable=True,
                    detail=f"The plugin did not answer within {self.health_timeout:g} seconds.",
                ),
                "Check that what it connects to is reachable, then try again.",
            )
        except Exception as exc:
            message, hint = _describe(exc)
            return NotifyResult(delivered=False, detail=message), hint
        if not isinstance(answer, NotifyResult):
            return (
                NotifyResult(
                    delivered=False,
                    detail=f"The plugin answered with a {type(answer).__name__}, not a "
                    "NotifyResult.",
                ),
                "This is a bug in the plugin: report it to its authors.",
            )
        return answer.model_copy(
            update={"detail": redact(answer.detail) if answer.detail else None}
        ), None
