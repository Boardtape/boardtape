# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""What the plugin contract suites share."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from ...hosts import check_hosts
from ...models import PluginHealth, load_stored
from ...protocols import PluginBase
from ..fakes import FakeJobContext, FakePluginContext


def refuse_fixture_override(cls: type, fixture: str, hook: str) -> None:
    """Raise TypeError if a contract subclass defines the suite's own fixture."""
    if fixture in cls.__dict__:
        raise TypeError(
            f"{cls.__name__} overrides the `{fixture}` fixture: override the async "
            f"{hook}(tmp_path) hook instead, and let the contract close the plugin"
        )


def check_context(context: object) -> FakePluginContext:
    """``context`` if it is a :class:`FakePluginContext`, which the suite can watch."""
    if not isinstance(context, FakePluginContext):
        raise TypeError(
            f"make_plugin_context() must return a FakePluginContext, not a "
            f"{type(context).__name__}: give it the client your plugin needs as its http"
        )
    return context


def declared_hosts(plugin: object) -> frozenset[str]:
    """The plugin's ``hosts`` (ADR-0028), checked on its class and on the instance.

    Fails the test for a declaration that is not a valid one.
    """
    for owner, where in ((type(plugin), "the class"), (plugin, "the instance")):
        try:
            check_hosts(getattr(owner, "hosts", frozenset()))
        except ValueError as exc:
            pytest.fail(f"hosts, on {where}: {exc}")
    return check_hosts(getattr(plugin, "hosts", frozenset()))


def check_requests(context: FakePluginContext) -> None:
    """Fail if the plugin asked ``context.http`` for a host it does not declare."""
    refused = sorted(set(context.refused_hosts))
    if refused:
        pytest.fail(
            f"the plugin asked its PluginContext.http for {', '.join(map(repr, refused))}, "
            "which it does not declare in its hosts (ADR-0028)"
        )


@asynccontextmanager
async def under_test[P](
    make: Callable[[FakePluginContext], Awaitable[P]], context: FakePluginContext
) -> AsyncIterator[P]:
    """The plugin ``make`` builds with ``context``, watched as the core watches it.

    Tells ``context`` the plugin's hosts once it is built, so that its ``http``
    refuses any other; closes the plugin exactly once; and then fails if a request
    went to a host the plugin does not declare, even one the plugin caught the
    refusal of. A connection the plugin opens itself is not seen.
    """
    plugin = await make(context)
    try:
        context.hosts = declared_hosts(plugin)
        yield plugin
    finally:
        await plugin.aclose()  # type: ignore[attr-defined]  # every plugin has it
    check_requests(context)


def job_context(tmp_path: Path) -> FakeJobContext:
    """A job context whose ``workdir`` is a fresh folder under ``tmp_path``."""
    workdir = tmp_path / "job"
    workdir.mkdir(exist_ok=True)
    return FakeJobContext(workdir=workdir)


async def check_plugin_base(plugin: Any) -> None:
    """The class attributes and methods every plugin has (``PluginBase``)."""
    assert isinstance(plugin, PluginBase)
    cls = type(plugin)
    for name in ("id", "version", "requires_sdk"):
        value = getattr(cls, name, None)
        assert isinstance(value, str) and value.strip(), f"the class must declare a string {name}"
    assert isinstance(cls.capabilities, frozenset), "capabilities must be a frozenset"
    assert all(isinstance(c, str) for c in cls.capabilities), "capabilities must be strings"
    assert isinstance(cls.config_model, type) and issubclass(cls.config_model, BaseModel)
    for name in ("health", "aclose"):
        assert inspect.iscoroutinefunction(getattr(plugin, name)), f"{name} must be async"
    declared_hosts(plugin)
    health = await plugin.health()
    assert isinstance(health, PluginHealth)


def assert_stored[M: BaseModel](model: type[M], value: M) -> None:
    """``value`` survives being stored as JSON and loaded again, unchanged."""
    assert isinstance(value, model), f"expected a {model.__name__}, got {type(value).__name__}"
    assert load_stored(model, value.model_dump_json()) == value, (
        f"the {model.__name__} changes when stored and loaded again"
    )
