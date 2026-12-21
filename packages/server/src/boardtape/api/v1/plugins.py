# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The plugin routes: installed plugins, and plugin instances (CFG-3, CFG-5, CFG-6).

- ``GET /api/v1/plugins``: every installed plugin of the four kinds, with its
  state (CFG-4) and the JSON Schema of its settings, so the UI can render a
  form for a plugin it has never seen (CFG-3). A secret field is ``writeOnly``
  in the schema and named in ``secret_fields``. A plugin that failed to load is
  listed after the others, with the error; it may share the ``kind`` and ``id``
  of one that loaded, when both claimed them.
- ``GET /api/v1/plugins/instances``: the plugin instances, paged, by id,
  filtered by ``kind``.
- ``POST /api/v1/plugins/instances``: create one. ``config`` holds the
  settings, ``secrets`` the values of secret fields. The two are validated
  together by the plugin's ``config_model`` before anything is saved; a
  refusal is ``422 plugin_instance.config_invalid``, which names each field as
  ``config.<field>`` or ``secrets.<field>``. ``409 plugin_instance.name_taken``
  when another instance of the kind has the name.
- ``GET /api/v1/plugins/instances/{instance_id}``: one instance.
- ``PATCH /api/v1/plugins/instances/{instance_id}``: change its ``name``,
  ``enabled``, ``config`` (which replaces all of its settings) or ``secrets``:
  a value replaces a secret, ``null`` or ``""`` clears it, and a secret left
  out is kept. The whole result is validated first, so a refused change saves
  nothing (CFG-3). The instance's live plugin object is closed, and is built
  again with the new settings when it is next used.
- ``DELETE /api/v1/plugins/instances/{instance_id}``: delete it, with its
  stored secrets, and record that in the audit log (CFG-12). ``409
  plugin_instance.in_use`` while a library stores its files in it, a
  subscription finds recordings with it or a library notifies it as a player;
  the refusal names each of them and nothing is changed. A player's deliveries
  are kept, under the player's name; one still waiting is marked failed, as it
  can no longer be sent. The instance's live plugin object is closed. Deleting
  the default YouTube instance leaves the audit entry that records its
  creation, so a restart does not create it again (SRC-9).
- ``POST /api/v1/plugins/instances/{instance_id}/health``: run its health
  check now and keep the result with the time it ran (CFG-5).
- ``POST /api/v1/plugins/instances/{instance_id}/test-notification``: send a
  player instance a test notification now, for any player, and answer with
  the result, which is not kept (PLY-7). A result that was not delivered is
  still a ``200``: it is the answer the person asked for. ``409
  plugin_instance.not_a_player`` for an instance of another kind.
- ``GET /api/v1/plugins/instances/{instance_id}/library-sources``: the
  library sources of a player's media server, for a person to choose the one
  Boardtape publishes to (PLY-6): today Music Assistant's file-based sources.
  The chosen source's ``id`` goes in the instance's ``library_source`` setting.
  The player asks its server each time, with the saved address and token, so a
  disabled instance can be listed while it is set up. ``409
  plugin_instance.no_library_sources`` for an instance whose plugin has none
  to list, ``409 plugin_instance.unavailable`` for one that cannot run, and
  ``502`` (``504`` for no answer in time) when the server cannot be reached or
  refuses, with the player's message and hint.
- ``GET /api/v1/plugins/instances/{instance_id}/downloader``: what a source
  instance downloads with, for the Settings screen (CFG-8): today the YouTube
  source's yt-dlp and why that one is used, Deno, the challenge solver, the
  PO-token plugin and the PO-token sidecar, each with its version and whether
  it is all right. Each call runs the programs and asks the sidecar; nothing
  else is contacted, and nothing is kept. ``409 plugin_instance.no_downloader``
  for an instance whose plugin has none to describe, and ``409
  plugin_instance.unavailable`` for one that cannot run.

**Secrets are write-only** (CFG-6). An instance in an answer lists its secret
fields with whether each has a value, never the value; ``config`` never holds
one. No error, log line or audit entry holds one either:
``boardtape.plugins.instances`` scrubs them from validation messages and
redacts what a plugin says, and the audit entries name fields only.

**Authorization.** Plugins are instance-wide settings, which no library role
reaches (ADR-0003): ``PLUGINS_READ`` for the reads, and an action for each
change.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

import asyncio
import datetime as dt
from collections import defaultdict
from typing import Annotated, Any, Final, cast

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, ValidationError
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import PluginError

from ...auth import audit
from ...auth.authorize import (
    PLUGIN_INSTANCES_CHECK_HEALTH,
    PLUGIN_INSTANCES_CREATE,
    PLUGIN_INSTANCES_DELETE,
    PLUGIN_INSTANCES_SEND_TEST_NOTIFICATION,
    PLUGIN_INSTANCES_UPDATE,
    PLUGINS_READ,
    Actor,
)
from ...db.models import (
    Delivery,
    DeliveryStatus,
    Library,
    PlayerTarget,
    PluginInstance,
    PluginKind,
    Secret,
    Subscription,
    utcnow,
)
from ...jobs.redact import redact
from ...plugins.instances import (
    ConfigInvalid,
    ConfigProblem,
    InstanceState,
    InstanceUnavailable,
    PluginInstances,
    secret_fields,
    stored_config,
    validate_config,
)
from ...plugins.registry import LoadedPlugin
from ...secrets import clear_secret, load_secrets, secret_fields_of, set_secret
from ..deps import DbSession, require
from ..errors import ApiError, Conflict, FieldError, NotFound, ValidationFailed
from ..paging import Page, PageQuery, Sort, fetch_page

__all__ = [
    "Downloader",
    "DownloaderComponent",
    "HealthResult",
    "LibrarySource",
    "LibrarySourceList",
    "NotificationResult",
    "PluginInfo",
    "PluginInstanceCreate",
    "PluginInstanceOut",
    "PluginInstanceUpdate",
    "PluginList",
    "PluginState",
    "SecretFieldState",
    "SettingProblem",
    "get_plugin_instances",
    "router",
]

router = APIRouter(prefix="/plugins", tags=["plugins"])


def get_plugin_instances(request: Request) -> PluginInstances:
    """The app's plugin instances (``app.state.plugin_instances``), which the lifespan makes."""
    value = getattr(request.app.state, "plugin_instances", None)
    if value is None:
        raise RuntimeError("app.state.plugin_instances is not set: the lifespan has not started")
    return cast(PluginInstances, value)


PluginInstancesDep = Annotated[PluginInstances, Depends(get_plugin_instances)]
InstanceId = Annotated[int, Path(description="The plugin instance's id.")]
InstanceName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=255),
    Field(description="A name for people, unique among the instances of its kind."),
]


# ------------------------------------------------------------------ the models


class PluginState:
    """Known values of a plugin's state (CFG-4). More may be added."""

    READY: Final = "ready"
    NOT_CONFIGURED: Final = "not_configured"
    INVALID_CONFIGURATION: Final = "invalid_configuration"
    FAILED_TO_LOAD: Final = "failed_to_load"


class PluginInfo(BaseModel):
    """An installed plugin, its state, and what configuring an instance of it takes."""

    kind: str | None = Field(
        description="source, setlist, storage or player. More may be added. Null for a package "
        "that failed to load before it said what plugins it has."
    )
    id: str = Field(
        description="The plugin's id, which an instance's ``plugin`` names. For one that failed "
        "to load, the name its package gives it."
    )
    version: str | None = Field(
        description="Null when a plugin that failed to load does not say its version."
    )
    state: str = Field(
        description="ready; not_configured, when it needs an instance and has none; "
        "invalid_configuration, when the saved settings of an instance are not valid; or "
        "failed_to_load, when ``error`` says why. More values may be added."
    )
    error: str | None = Field(description="Why it failed to load; null when it loaded.")
    capabilities: list[str]
    first_party: bool = Field(
        description="Whether it ships with Boardtape; false for one that failed to load."
    )
    config_schema: dict[str, Any] | None = Field(
        description="The JSON Schema of its settings, secret fields included (``writeOnly``); "
        "null when the plugin's settings cannot be described, or it failed to load."
    )
    secret_fields: list[str] = Field(
        description="The settings that are secret: write-only, sent under ``secrets``."
    )


class PluginList(BaseModel):
    items: list[PluginInfo]


class SecretFieldState(BaseModel):
    """A secret field of an instance: whether it has a value, never the value (CFG-6)."""

    name: str
    is_set: bool


class SettingProblem(BaseModel):
    """Why a saved setting is not valid now."""

    field: str = Field(description='"config.<field>" or "secrets.<field>"; "config" for all.')
    message: str
    code: str


class HealthResult(BaseModel):
    """The result of a health check (CFG-5)."""

    status: str = Field(description="ok, warn or fail. More values may be added.")
    message: str | None
    hint: str | None
    checked_at: dt.datetime


class NotificationResult(BaseModel):
    """The result of a test notification (PLY-7)."""

    delivered: bool = Field(description="Whether the player says it was delivered.")
    detail: str | None = Field(description="What happened, for people.")
    hint: str | None = Field(description="What to do about it, when Boardtape knows.")
    retryable: bool = Field(description="Whether trying again later may succeed.")
    retry_after_ms: int | None = Field(description="How long the player asks to wait first.")
    sent_at: dt.datetime


class LibrarySource(BaseModel):
    """A library source of a player's media server, to choose from (PLY-6)."""

    id: str = Field(description="The server's id for it: the value of ``library_source``.")
    name: str = Field(description="Its name on the server.")
    domain: str = Field(description="The kind of source, such as filesystem_local.")
    available: bool = Field(description="Whether the server has it loaded and working.")
    content_type: str | None = Field(
        description="What the server files it as, such as music or audiobooks; null when it "
        "does not say. More values may be added."
    )
    folders: list[str] = Field(
        description="The names of some of its top-level folders, to tell it from the others."
    )
    chosen: bool = Field(description="Whether the instance's ``library_source`` names it.")


class LibrarySourceList(BaseModel):
    items: list[LibrarySource]


class DownloaderComponent(BaseModel):
    """One part of what a source downloads with (CFG-8)."""

    id: str = Field(
        description="yt-dlp, deno, challenge-solver, pot-plugin or pot-sidecar. More values may "
        "be added."
    )
    name: str = Field(description="Its name, for people.")
    status: str = Field(description="ok, warn or fail. More values may be added.")
    version: str | None = Field(description="Null when it is missing, or cannot be told.")
    message: str | None = Field(
        description="What was found, or what is wrong. For yt-dlp, also why this one is used."
    )
    hint: str | None = Field(description="What to do about it, when Boardtape knows.")


class Downloader(BaseModel):
    """What a source instance downloads with, as it is now."""

    items: list[DownloaderComponent]


class PluginInstanceOut(BaseModel):
    """A plugin instance: its settings, which of its secrets are set, its state and health."""

    id: int
    kind: str
    plugin: str
    name: str
    enabled: bool
    config: dict[str, Any] = Field(
        description="The settings that were set, secret fields left out. Defaults are in the "
        "plugin's ``config_schema``."
    )
    secrets: list[SecretFieldState]
    state: str = Field(
        description="ready, disabled, plugin_unavailable or invalid_configuration. More "
        "values may be added."
    )
    message: str | None = Field(description="Why the instance is not ready; null when it is.")
    hint: str | None
    problems: list[SettingProblem] = Field(
        description="For invalid_configuration: each saved setting that is not valid."
    )
    health: HealthResult | None = Field(description="The last health check; null before one.")
    created_at: dt.datetime
    updated_at: dt.datetime


Secrets = Annotated[
    dict[str, SecretStr | None],
    Field(
        description="Secret field to its new value. On an update, ``null`` or an empty string "
        "clears the secret, and a secret left out keeps its value."
    ),
]


class PluginInstanceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(description="source, setlist, storage or player.")
    plugin: str = Field(description="The plugin's id, as ``GET /plugins`` lists it.")
    name: InstanceName
    enabled: bool = True
    config: dict[str, Any] = Field(
        default_factory=dict, description="The settings, secret fields left out."
    )
    secrets: Secrets = Field(default_factory=dict)


class PluginInstanceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: InstanceName | None = None
    enabled: bool | None = None
    config: dict[str, Any] | None = Field(
        default=None,
        description="Every setting, secret fields left out: replaces the saved ones. Leave "
        "it out to keep them.",
    )
    secrets: Secrets = Field(default_factory=dict)


# ------------------------------------------------------------------ helpers


def _plugin_state(
    instances: PluginInstances, kind: str, name: str, instance_states: set[str]
) -> str:
    """A loaded plugin's state (CFG-4), from the states of its instances."""
    if InstanceState.INVALID_CONFIGURATION in instance_states:
        return PluginState.INVALID_CONFIGURATION
    # The pipeline runs a built-in setlist importer without an instance (work package 5.2).
    if instance_states or (
        kind == PluginKind.SETLIST and instances.runs_without_instance(kind, name)
    ):
        return PluginState.READY
    return PluginState.NOT_CONFIGURED


def _field_name(problem: ConfigProblem) -> str:
    return f"{problem.location}.{problem.field}" if problem.field else problem.location


def _refused(exc: ConfigInvalid) -> ValidationFailed:
    return ValidationFailed(
        exc.message,
        hint=exc.hint,
        code=exc.code,
        fields=[
            FieldError(location="body", field=_field_name(p), message=p.message, code=p.code)
            for p in exc.problems
        ],
    )


def _no_instance(instance_id: int) -> NotFound:
    return NotFound(f"There is no plugin instance {instance_id}.")


def _name_taken(kind: str, name: str) -> Conflict:
    return Conflict(
        f"There is already a {kind} instance named {name!r}.",
        code="plugin_instance.name_taken",
        hint="Choose another name.",
    )


async def _name_is_taken(
    db: AsyncSession, kind: str, name: str, other_than: int | None = None
) -> bool:
    statement = select(PluginInstance.id).where(
        PluginInstance.kind == kind, PluginInstance.name == name
    )
    if other_than is not None:
        statement = statement.where(PluginInstance.id != other_than)
    return await db.scalar(statement) is not None


def _secret_values(secrets: dict[str, SecretStr | None]) -> dict[str, str | None]:
    """The submitted secrets: a value, or None to clear (``null`` and ``""`` both)."""
    return {
        name: (value.get_secret_value() or None) if value is not None else None
        for name, value in secrets.items()
    }


def _unknown_secrets(plugin: LoadedPlugin, names: list[str]) -> list[ConfigProblem]:
    declared = set(secret_fields(plugin.cls.config_model))
    return [
        ConfigProblem("secrets", name, "The plugin has no secret field of this name.", "unknown")
        for name in names
        if name not in declared
    ]


async def _out(
    db: AsyncSession, instances: PluginInstances, row: PluginInstance
) -> PluginInstanceOut:
    check = await instances.check(db, row)
    plugin = instances.plugin(row.kind, row.plugin)
    declared = secret_fields(plugin.cls.config_model) if plugin is not None else ()
    stored = (
        check.secrets.names
        if plugin is not None
        else (await secret_fields_of(db, [row.id]))[row.id]
    )
    names = [*declared, *sorted(stored - set(declared))]
    health = None
    if row.last_health is not None and row.health_checked_at is not None:
        health = HealthResult(
            status=str(row.last_health.get("status", "")),
            message=row.last_health.get("message"),
            hint=row.last_health.get("hint"),
            checked_at=row.health_checked_at,
        )
    return PluginInstanceOut(
        id=row.id,
        kind=row.kind,
        plugin=row.plugin,
        name=row.name,
        enabled=row.enabled,
        config=row.config,
        secrets=[SecretFieldState(name=name, is_set=name in stored) for name in names],
        state=check.state,
        message=check.message,
        hint=check.hint,
        problems=[
            SettingProblem(field=_field_name(p), message=p.message, code=p.code)
            for p in check.problems
        ],
        health=health,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _commit(db: AsyncSession, kind: str, name: str) -> None:
    try:
        await db.commit()
    except IntegrityError:  # another request took the name since the check
        await db.rollback()
        raise _name_taken(kind, name) from None


#: What a delivery that was never sent says, once its player is deleted (CFG-12).
_PLAYER_DELETED: Final = "The player was deleted before this change reached it."


async def _users_of(db: AsyncSession, instance_id: int) -> list[str]:
    """What uses the instance, for a person: each library and subscription, by name."""
    users = [
        f"the library {name!r} stores its files in it"
        for name in await db.scalars(
            select(Library.name)
            .where(Library.storage_instance_id == instance_id)
            .order_by(Library.name)
        )
    ]
    users += [
        f"the library {name!r} notifies it as a player"
        for name in await db.scalars(
            select(Library.name)
            .join(PlayerTarget, PlayerTarget.library_id == Library.id)
            .where(PlayerTarget.player_instance_id == instance_id)
            .order_by(Library.name)
        )
    ]
    subscriptions = await db.execute(
        select(Subscription, Library.name)
        .join(Library, Library.id == Subscription.library_id)
        .where(Subscription.source_instance_id == instance_id)
        .order_by(Library.name, Subscription.id)
    )
    users += [
        f"the subscription {_subscription_name(subscription)!r} in the library {library!r}"
        for subscription, library in subscriptions
    ]
    return users


def _subscription_name(subscription: Subscription) -> str:
    return subscription.title or subscription.source_url or subscription.external_id


def _in_use(row: PluginInstance, users: list[str]) -> Conflict:
    return Conflict(
        f"{row.name!r} cannot be deleted while it is in use: {'; '.join(users)}.",
        code="plugin_instance.in_use",
        hint="Give each library another instance, or remove it from them, and delete the "
        "subscriptions that use it; then delete it. To stop using it for now, disable it.",
    )


async def _instance(db: AsyncSession, instance_id: int) -> PluginInstance:
    row = await db.get(PluginInstance, instance_id)
    if row is None:
        raise _no_instance(instance_id)
    return row


# ------------------------------------------------------------------ the routes


@router.get("", operation_id="plugins_list", dependencies=[require(PLUGINS_READ)])
async def list_plugins(db: DbSession, instances: PluginInstancesDep) -> PluginList:
    """The installed plugins, with their states and what configuring one takes (CFG-3, CFG-4)."""
    states: defaultdict[tuple[str, str], set[str]] = defaultdict(set)
    for row in await db.scalars(select(PluginInstance)):
        states[(row.kind, row.plugin)].add((await instances.check(db, row)).state)
    loaded = [
        PluginInfo(
            kind=kind,
            id=plugin.name,
            version=str(getattr(plugin.cls, "version", "")),
            state=_plugin_state(instances, kind, plugin.name, states[(kind, plugin.name)]),
            error=None,
            capabilities=sorted(getattr(plugin.cls, "capabilities", frozenset())),
            first_party=plugin.first_party,
            config_schema=instances.config_schema(kind, plugin.name),
            secret_fields=list(secret_fields(plugin.cls.config_model)),
        )
        for kind, plugin in instances.plugins()
    ]
    failed = [
        PluginInfo(
            kind=kind,
            id=plugin.name,
            version=plugin.version,
            state=PluginState.FAILED_TO_LOAD,
            error=redact(plugin.error),
            capabilities=[],
            first_party=False,
            config_schema=None,
            secret_fields=[],
        )
        for kind, plugin in instances.failed()
    ]
    return PluginList(items=[*loaded, *failed])


@router.get(
    "/instances", operation_id="plugin_instances_list", dependencies=[require(PLUGINS_READ)]
)
async def list_instances(
    db: DbSession,
    instances: PluginInstancesDep,
    page: PageQuery,
    kind: Annotated[str | None, Query(description="Only instances of this kind.")] = None,
) -> Page[PluginInstanceOut]:
    """The plugin instances, by id."""
    statement = select(PluginInstance)
    if kind is not None:
        statement = statement.where(PluginInstance.kind == kind)
    rows, next_cursor = await fetch_page(db, statement, [Sort(PluginInstance.id)], page)
    return Page(items=[await _out(db, instances, row) for row in rows], next_cursor=next_cursor)


@router.post("/instances", status_code=201, operation_id="plugin_instances_create")
async def create_instance(
    body: PluginInstanceCreate,
    actor: Annotated[Actor, require(PLUGIN_INSTANCES_CREATE)],
    db: DbSession,
    instances: PluginInstancesDep,
) -> PluginInstanceOut:
    """Create a plugin instance, once the plugin has accepted its settings (CFG-3, CFG-6)."""
    plugin = instances.plugin(body.kind, body.plugin)
    if plugin is None:
        raise ValidationFailed(
            f"There is no loaded {body.kind} plugin {body.plugin!r}.",
            code="plugin_instance.plugin_unavailable",
            hint="List the plugins to see which are installed.",
            fields=[
                FieldError(
                    location="body",
                    field="plugin",
                    message="No loaded plugin of this kind has this id.",
                    code="unknown",
                )
            ],
        )
    submitted = _secret_values(body.secrets)
    secrets = {name: value for name, value in submitted.items() if value is not None}
    try:
        unknown = _unknown_secrets(plugin, list(submitted))
        if unknown:
            raise ConfigInvalid(unknown)
        validated = validate_config(plugin.cls.config_model, body.config, secrets)
        config = stored_config(validated)
    except ConfigInvalid as exc:
        raise _refused(exc) from None
    if await _name_is_taken(db, body.kind, body.name):
        raise _name_taken(body.kind, body.name)
    row = PluginInstance(
        kind=body.kind,
        plugin=body.plugin,
        name=body.name,
        enabled=body.enabled,
        config=config,
        created_by=actor.user_id,
    )
    db.add(row)
    await db.flush()
    for name, value in secrets.items():
        await set_secret(db, instances.key, row.id, name, value, created_by=actor.user_id)
    await audit.record(
        db,
        actor,
        PLUGIN_INSTANCES_CREATE,
        audit.Target("plugin_instance", row.id),
        details={
            "kind": row.kind,
            "plugin": row.plugin,
            "name": row.name,
            "enabled": row.enabled,
            "fields": sorted(config),
            "write_only_fields": sorted(secrets),
        },
    )
    await _commit(db, body.kind, body.name)
    return await _out(db, instances, row)


@router.get(
    "/instances/{instance_id}",
    operation_id="plugin_instances_get",
    dependencies=[require(PLUGINS_READ)],
)
async def get_instance(
    instance_id: InstanceId, db: DbSession, instances: PluginInstancesDep
) -> PluginInstanceOut:
    """One plugin instance."""
    return await _out(db, instances, await _instance(db, instance_id))


@router.patch("/instances/{instance_id}", operation_id="plugin_instances_update")
async def update_instance(
    instance_id: InstanceId,
    body: PluginInstanceUpdate,
    actor: Annotated[Actor, require(PLUGIN_INSTANCES_UPDATE)],
    db: DbSession,
    instances: PluginInstancesDep,
) -> PluginInstanceOut:
    """Change a plugin instance. A change the plugin refuses saves nothing (CFG-3)."""
    row = await _instance(db, instance_id)
    submitted = _secret_values(body.secrets)
    replaced = sorted(name for name, value in submitted.items() if value is not None)
    cleared = sorted(name for name, value in submitted.items() if value is None)
    changed_fields: list[str] = []
    if body.config is not None or submitted:
        plugin = instances.plugin(row.kind, row.plugin)
        if plugin is None:
            raise Conflict(
                f"The {row.kind} plugin {row.plugin!r} is not loaded, so this instance's "
                "settings cannot be checked.",
                code="plugin_instance.plugin_unavailable",
                hint="Install the plugin again and restart, then change the settings.",
            )
        current = await load_secrets(db, instances.key, row.id)
        secrets = dict(current.values)
        for name, value in submitted.items():
            if value is None:
                secrets.pop(name, None)
            else:
                secrets[name] = value
        config = body.config if body.config is not None else row.config
        try:
            unknown = _unknown_secrets(plugin, list(submitted))
            if unknown:
                raise ConfigInvalid(unknown)
            new_config = stored_config(validate_config(plugin.cls.config_model, config, secrets))
        except ConfigInvalid as exc:
            # A required secret that is missing because it cannot be read says so.
            for i, problem in enumerate(exc.problems):
                reason = current.unreadable.get(problem.field)
                if problem.location == "secrets" and reason and problem.field not in submitted:
                    exc.problems[i] = ConfigProblem(
                        "secrets", problem.field, f"{reason} Set it again.", "unreadable"
                    )
            raise _refused(exc) from None
        changed_fields = sorted(
            key
            for key in set(new_config) | set(row.config)
            if new_config.get(key) != row.config.get(key)
        )
        row.config = new_config
        for name in replaced:
            await set_secret(
                db, instances.key, row.id, name, secrets[name], created_by=actor.user_id
            )
        for name in cleared:
            await clear_secret(db, row.id, name)
    renamed = body.name is not None and body.name != row.name
    if body.name is not None and renamed:
        if await _name_is_taken(db, row.kind, body.name, other_than=row.id):
            raise _name_taken(row.kind, body.name)
        row.name = body.name
    enabled_changed = body.enabled is not None and body.enabled != row.enabled
    if body.enabled is not None:
        row.enabled = body.enabled
    if changed_fields or replaced or cleared or renamed or enabled_changed:
        row.updated_at = utcnow()
        await audit.record(
            db,
            actor,
            PLUGIN_INSTANCES_UPDATE,
            audit.Target("plugin_instance", row.id),
            details={
                "name": row.name,
                "renamed": renamed,
                "enabled": row.enabled,
                "fields": changed_fields,
                "write_only_fields_replaced": replaced,
                "write_only_fields_cleared": cleared,
            },
        )
    await _commit(db, row.kind, row.name)
    await instances.forget(row.id)
    return await _out(db, instances, row)


@router.delete("/instances/{instance_id}", status_code=204, operation_id="plugin_instances_delete")
async def delete_instance(
    instance_id: InstanceId,
    actor: Annotated[Actor, require(PLUGIN_INSTANCES_DELETE)],
    db: DbSession,
    instances: PluginInstancesDep,
) -> Response:
    """Delete a plugin instance that nothing uses, with its secrets (CFG-12).

    A refusal names what uses it, and changes nothing. A player's deliveries
    are kept under its name.
    """
    # Locked, on PostgreSQL, so that no library or subscription can start to
    # use it between the check and the delete: a player target would cascade.
    row = await db.scalar(
        select(PluginInstance).where(PluginInstance.id == instance_id).with_for_update()
    )
    if row is None:
        raise _no_instance(instance_id)
    users = await _users_of(db, row.id)
    if users:
        raise _in_use(row, users)
    removed = sorted(
        await db.scalars(select(Secret.field).where(Secret.plugin_instance_id == row.id))
    )
    await db.execute(delete(Secret).where(Secret.plugin_instance_id == row.id))
    # A change the player was never told about can no longer be sent.
    await db.execute(
        update(Delivery)
        .where(
            Delivery.player_instance_id == row.id,
            or_(
                Delivery.status == DeliveryStatus.PENDING,
                and_(Delivery.status == DeliveryStatus.FAILED, Delivery.retryable.is_(True)),
            ),
        )
        .values(status=DeliveryStatus.FAILED, retryable=False, detail=_PLAYER_DELETED)
        .execution_options(synchronize_session=False)
    )
    kept = await db.execute(
        update(Delivery)
        .where(Delivery.player_instance_id == row.id)
        .values(player_name=row.name, player_instance_id=None)
        .execution_options(synchronize_session=False)
    )
    await audit.record(
        db,
        actor,
        PLUGIN_INSTANCES_DELETE,
        audit.Target("plugin_instance", row.id),
        details={
            "kind": row.kind,
            "plugin": row.plugin,
            "name": row.name,
            "write_only_fields_removed": removed,
            "deliveries_kept": int(getattr(kept, "rowcount", 0) or 0),
        },
    )
    await db.delete(row)
    try:
        await db.commit()
    except IntegrityError:
        # A library or subscription the check did not see, which their RESTRICT keys
        # will not lose. The lock, and SQLite's IMMEDIATE transaction, should make
        # this unreachable; it is a refusal all the same.
        await db.rollback()
        row = await _instance(db, instance_id)
        raise _in_use(row, await _users_of(db, row.id) or ["something else"]) from None
    await instances.forget(instance_id)
    return Response(status_code=204)


@router.post(
    "/instances/{instance_id}/health",
    operation_id="plugin_instances_check_health",
    dependencies=[require(PLUGIN_INSTANCES_CHECK_HEALTH)],
)
async def check_instance_health(
    instance_id: InstanceId, db: DbSession, instances: PluginInstancesDep
) -> PluginInstanceOut:
    """Run the instance's health check now, and keep its result with the time it ran (CFG-5)."""
    row = await _instance(db, instance_id)
    health = await instances.check_health(db, row)
    row.last_health = health.model_dump(mode="json")
    row.health_checked_at = utcnow()
    await db.commit()
    return await _out(db, instances, row)


@router.post(
    "/instances/{instance_id}/test-notification",
    operation_id="plugin_instances_send_test_notification",
    dependencies=[require(PLUGIN_INSTANCES_SEND_TEST_NOTIFICATION)],
)
async def send_test_notification(
    instance_id: InstanceId, db: DbSession, instances: PluginInstancesDep
) -> NotificationResult:
    """Send a player instance a test notification now, and answer with the result (PLY-7)."""
    row = await _instance(db, instance_id)
    if row.kind != PluginKind.PLAYER:
        raise Conflict(
            f"Plugin instance {instance_id} is a {row.kind} instance, not a player.",
            code="plugin_instance.not_a_player",
            hint="Only a player instance can be sent a test notification.",
        )
    sent_at = utcnow()
    result, hint = await instances.send_test_notification(db, row)
    return NotificationResult(
        delivered=result.delivered,
        detail=result.detail,
        hint=hint,
        retryable=result.retryable,
        retry_after_ms=result.retry_after_ms,
        sent_at=sent_at,
    )


class _SourcesUnavailable(ApiError):
    status_code = 502
    code = "plugin_instance.library_sources_unavailable"
    default_message = "The player's server did not list its library sources."


def _plugin_said(error: PluginError) -> ApiError:
    """``error``, which a plugin raised, under its own code, redacted."""
    return _SourcesUnavailable(
        redact(error.message),
        hint=redact(error.hint) if error.hint else None,
        retryable=error.retryable,
        code=error.code,
    )


@router.get(
    "/instances/{instance_id}/library-sources",
    operation_id="plugin_instances_list_library_sources",
    dependencies=[require(PLUGINS_READ)],
)
async def list_library_sources(
    instance_id: InstanceId, db: DbSession, instances: PluginInstancesDep
) -> LibrarySourceList:
    """The library sources of a player's media server, to choose from (PLY-6)."""
    row = await _instance(db, instance_id)
    plugin = instances.plugin(row.kind, row.plugin)
    if (
        row.kind != PluginKind.PLAYER
        or plugin is None
        or not callable(getattr(plugin.cls, "library_sources", None))
    ):
        raise Conflict(
            f"Plugin instance {instance_id} has no library sources to list.",
            code="plugin_instance.no_library_sources",
            hint="Only a Music Assistant player lists library sources.",
        )
    try:
        live = await instances.get(db, row, allow_disabled=True)
    except InstanceUnavailable as exc:
        raise ApiError.from_error(exc, status_code=409) from None
    except Exception as exc:  # the plugin's constructor refused its settings
        raise Conflict(
            f"The plugin could not be started: {redact(str(exc)) or type(exc).__name__}",
            code="plugin_instance.unavailable",
            hint="Check the instance's settings.",
        ) from None
    await db.commit()  # hold no transaction while the server answers
    try:
        async with asyncio.timeout(instances.health_timeout):
            found = await live.library_sources()  # type: ignore[attr-defined]  # checked above
        items = [LibrarySource.model_validate(s, from_attributes=True) for s in found]
    except TimeoutError:
        raise _SourcesUnavailable(
            f"The player did not answer within {instances.health_timeout:g} seconds.",
            hint="Check that its server is reachable, then try again.",
            retryable=True,
            status_code=504,
        ) from None
    except PluginError as exc:
        raise _plugin_said(exc) from None
    except (TypeError, ValidationError):
        raise _SourcesUnavailable(
            "The player listed its library sources in a form Boardtape does not understand.",
            hint="This is a bug in the plugin: report it to its authors.",
        ) from None
    except Exception as exc:  # the plugin's bug: say what it was, never a traceback
        text = redact(str(exc))
        raise _SourcesUnavailable(
            f"{type(exc).__name__}: {text}" if text else type(exc).__name__,
            hint="This is a bug in the plugin: report it to its authors.",
        ) from None
    finally:
        if not row.enabled:  # built only for this list
            await instances.forget(row.id)
    return LibrarySourceList(items=items)


class _DownloaderUnavailable(ApiError):
    status_code = 502
    code = "plugin_instance.downloader_unavailable"
    default_message = "The source did not say what it downloads with."


@router.get(
    "/instances/{instance_id}/downloader",
    operation_id="plugin_instances_show_downloader",
    dependencies=[require(PLUGINS_READ)],
)
async def show_downloader(
    instance_id: InstanceId, db: DbSession, instances: PluginInstancesDep
) -> Downloader:
    """What a source instance downloads with: versions, and its sidecar (CFG-8)."""
    row = await _instance(db, instance_id)
    plugin = instances.plugin(row.kind, row.plugin)
    if (
        row.kind != PluginKind.SOURCE
        or plugin is None
        or not callable(getattr(plugin.cls, "components", None))
    ):
        raise Conflict(
            f"Plugin instance {instance_id} has no downloader to describe.",
            code="plugin_instance.no_downloader",
            hint="Only a YouTube source has one.",
        )
    try:
        live = await instances.get(db, row, allow_disabled=True)
    except InstanceUnavailable as exc:
        raise ApiError.from_error(exc, status_code=409) from None
    except Exception as exc:  # the plugin's constructor refused its settings
        raise Conflict(
            f"The plugin could not be started: {redact(str(exc)) or type(exc).__name__}",
            code="plugin_instance.unavailable",
            hint="Check the instance's settings.",
        ) from None
    await db.commit()  # hold no transaction while the programs and the sidecar answer
    try:
        async with asyncio.timeout(instances.health_timeout):
            found = await live.components()  # type: ignore[attr-defined]  # checked above
        items = [DownloaderComponent.model_validate(c, from_attributes=True) for c in found]
    except TimeoutError:
        raise _DownloaderUnavailable(
            f"The source did not answer within {instances.health_timeout:g} seconds.",
            hint="Try again. If it goes on, look in the server's log.",
            retryable=True,
            status_code=504,
        ) from None
    except Exception as exc:  # the plugin's bug: say what it was, never a traceback
        text = redact(str(exc))
        raise _DownloaderUnavailable(
            f"{type(exc).__name__}: {text}" if text else type(exc).__name__,
            hint="This is a bug in the plugin: report it to its authors.",
        ) from None
    finally:
        if not row.enabled:  # built only for this answer
            await instances.forget(row.id)
    return Downloader(
        items=[
            item.model_copy(
                update={
                    "message": redact(item.message) if item.message else None,
                    "hint": redact(item.hint) if item.hint else None,
                }
            )
            for item in items
        ]
    )
