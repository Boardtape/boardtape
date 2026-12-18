# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""What the plugin contract suites share."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ...models import PluginHealth, load_stored
from ...protocols import PluginBase
from ..fakes import FakeJobContext


def refuse_fixture_override(cls: type, fixture: str, hook: str) -> None:
    """Raise TypeError if a contract subclass defines the suite's own fixture."""
    if fixture in cls.__dict__:
        raise TypeError(
            f"{cls.__name__} overrides the `{fixture}` fixture: override the async "
            f"{hook}(tmp_path) hook instead, and let the contract close the plugin"
        )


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
    health = await plugin.health()
    assert isinstance(health, PluginHealth)


def assert_stored[M: BaseModel](model: type[M], value: M) -> None:
    """``value`` survives being stored as JSON and loaded again, unchanged."""
    assert isinstance(value, model), f"expected a {model.__name__}, got {type(value).__name__}"
    assert load_stored(model, value.model_dump_json()) == value, (
        f"the {model.__name__} changes when stored and loaded again"
    )
