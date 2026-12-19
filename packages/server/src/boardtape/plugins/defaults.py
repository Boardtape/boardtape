# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Default plugin instances on a fresh install (SRC-9, work package 4.11).

A fresh install can ingest a YouTube address with no operator action: at
startup, ``create_default_instances`` creates an instance of each built-in
source in ``DEFAULT_SOURCES`` that has never had one, under its name there and
with default settings. In v0.1 that is the YouTube source, named *YouTube*.

**Which plugins.** A source qualifies only when it ships with Boardtape
(``LoadedPlugin.first_party``), is named in ``DEFAULT_SOURCES``, and accepts
empty settings and no secrets, so that every setting has a default. A
third-party source plugin never gets an instance without the operator, even
one that takes the id of a built-in source the server could not load.

**Once only** (CFG-12). Creating a default writes an audit entry,
``CREATE_DEFAULT``, by ``SYSTEM`` (AUTH-8), in the same transaction as the
instance. That entry is the server's record that it made the default: a source
plugin with one, or with an instance created through the API
(``plugin_instances.create``), or with an instance now, never gets a default
again, so a deleted default stays deleted after a restart.

**A name already taken.** When another instance of the same kind already has
the default's name, the operator is taken to have that source already: no
default is made, and the step writes ``DEFAULT_NOT_CREATED`` instead, naming
the instance that holds the name, and logs why once. That entry counts as the
default being dealt with, so no later start makes one, even after the other
instance is renamed or deleted: a default never appears later out of the blue.

**The record is the audit log.** Its entries are kept for good, which is what
makes it the record; no table or revision of its own is needed. A change that
prunes the audit log must move this record elsewhere first (``auth.audit``,
*Entries are kept for good*).

**Contacts nothing** (SEC-6). The step validates the default settings with the
plugin's own model and writes two rows. It builds no plugin object and runs no
health check, so it makes no request: the server reaches YouTube only when
someone ingests.

**On SQLite** the step's transaction begins ``IMMEDIATE`` (``api.deps``,
*Transactions on SQLite*), so the check and the write see the same database.
"""

from __future__ import annotations

import logging
import types
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from ..auth import audit
from ..auth.authorize import PLUGIN_INSTANCES_CREATE
from ..db.engine import immediate
from ..db.models import AuditEntry, PluginInstance, PluginKind
from .instances import ConfigInvalid, PluginInstances, stored_config, validate_config
from .registry import LoadedPlugin

__all__ = [
    "CREATE_DEFAULT",
    "DEFAULT_NOT_CREATED",
    "DEFAULT_SOURCES",
    "DefaultInstance",
    "create_default_instances",
    "default_instances",
]

log = logging.getLogger(__name__)

#: The built-in sources that get an instance on a fresh install, and its name (SRC-9).
DEFAULT_SOURCES: Final[Mapping[str, str]] = types.MappingProxyType({"youtube": "YouTube"})

#: The audit action of a default the server created: its record that it did (CFG-12).
CREATE_DEFAULT: Final = "plugin_instances.create_default"

#: The audit action of a default not made because another instance had its name.
DEFAULT_NOT_CREATED: Final = "plugin_instances.default_not_created"

#: Audit actions that mean a plugin's default has been dealt with: it has had an
#: instance, or the server decided it needs none.
_HANDLED: Final = (CREATE_DEFAULT, DEFAULT_NOT_CREATED, PLUGIN_INSTANCES_CREATE.name)


@dataclass(frozen=True)
class DefaultInstance:
    """A default instance the server would create: a plugin, and the instance's name."""

    kind: str
    plugin: str
    name: str


def _accepts_defaults(plugin: LoadedPlugin) -> bool:
    """Whether ``plugin`` takes empty settings and no secrets: every setting has a default."""
    try:
        stored_config(validate_config(plugin.cls.config_model, {}, {}))
    except ConfigInvalid:
        return False
    return True


def default_instances(instances: PluginInstances) -> list[DefaultInstance]:
    """The defaults the loaded plugins call for (see the module docstring), by plugin id."""
    found = []
    for plugin_id, name in sorted(DEFAULT_SOURCES.items()):
        plugin = instances.plugin(PluginKind.SOURCE, plugin_id)
        if plugin is None or not plugin.first_party:
            continue
        if not _accepts_defaults(plugin):
            log.warning(
                "the built-in %s source has a setting without a default: "
                "it gets no default instance",
                plugin_id,
            )
            continue
        found.append(DefaultInstance(PluginKind.SOURCE, plugin_id, name))
    return found


async def _handled_before(db: AsyncSession, default: DefaultInstance) -> bool:
    """Whether ``default``'s plugin has, or ever had, an instance, or was held back by a name."""
    existing = await db.scalar(
        select(PluginInstance.id)
        .where(PluginInstance.kind == default.kind, PluginInstance.plugin == default.plugin)
        .limit(1)
    )
    if existing is not None:
        return True
    # Few entries have these actions; their details say which plugin they were for.
    created = await db.scalars(
        select(AuditEntry.details).where(
            AuditEntry.action.in_(_HANDLED), AuditEntry.target_type == "plugin_instance"
        )
    )
    return any(
        details.get("kind") == default.kind and details.get("plugin") == default.plugin
        for details in created
    )


async def _create(db: AsyncSession, instances: PluginInstances, default: DefaultInstance) -> int:
    plugin = instances.plugin(default.kind, default.plugin)
    assert plugin is not None  # default_instances() found it
    config = stored_config(validate_config(plugin.cls.config_model, {}, {}))
    row = PluginInstance(
        kind=default.kind, plugin=default.plugin, name=default.name, enabled=True, config=config
    )
    db.add(row)
    await db.flush()
    await audit.record(
        db,
        audit.SYSTEM,
        CREATE_DEFAULT,
        audit.Target("plugin_instance", row.id),
        details={
            "kind": row.kind,
            "plugin": row.plugin,
            "name": row.name,
            "enabled": row.enabled,
            "fields": sorted(config),
        },
    )
    return row.id


async def _record_name_taken(db: AsyncSession, default: DefaultInstance, holder: int) -> None:
    await audit.record(
        db,
        audit.SYSTEM,
        DEFAULT_NOT_CREATED,
        audit.Target("plugin_instance", holder),
        details={
            "kind": default.kind,
            "plugin": default.plugin,
            "name": default.name,
            "reason": "name_taken",
        },
    )


async def create_default_instances(engine: AsyncEngine, instances: PluginInstances) -> list[int]:
    """Create each default instance whose plugin was never dealt with (SRC-9); their ids.

    Each default is its own transaction. One whose name another instance of
    the same kind already has is not created, now or later: a warning says so,
    once, and ``DEFAULT_NOT_CREATED`` records it.
    """
    made = []
    for default in default_instances(instances):
        async with engine.connect() as conn:
            await immediate(conn)  # a no-op but on SQLite
            async with AsyncSession(bind=conn, expire_on_commit=False) as db:
                if await _handled_before(db, default):
                    continue
                holder = await db.scalar(
                    select(PluginInstance.id).where(
                        PluginInstance.kind == default.kind, PluginInstance.name == default.name
                    )
                )
                if holder is not None:
                    await _record_name_taken(db, default, holder)
                    await db.commit()
                    log.warning(
                        "no default %s instance of %s was created, and none will be: %s "
                        "instance %s is already named %r, so this install is taken to have "
                        "one already. Create one yourself if you want it.",
                        default.kind,
                        default.plugin,
                        default.kind,
                        holder,
                        default.name,
                    )
                    continue
                instance_id = await _create(db, instances, default)
                try:
                    await db.commit()
                except IntegrityError:  # the name was taken since the check
                    await db.rollback()
                    log.warning("no default %s instance was created: its name is taken", default)
                    continue
        log.info(
            "created the default %s instance %r of %s (id %s)",
            default.kind,
            default.name,
            default.plugin,
            instance_id,
        )
        made.append(instance_id)
    return made
