# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""What the core hands to plugins: once at construction, and per job."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol, runtime_checkable

import httpx


@runtime_checkable
class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...


@runtime_checkable
class PluginContext(Protocol):
    """Instance-wide services, handed to the plugin's constructor.

    Lives as long as the plugin instance, so it serves calls made outside a job
    too (a storage ``stat`` for streaming, a player's health check, a setlist search).

    **Secrets** have one home, :attr:`secrets` (ADR-0011). A plugin declares each
    secret it needs as a :class:`pydantic.SecretStr` field of its ``config_model``,
    so the UI can render it as write-only and redact it. The core keeps the value
    in its secret store, not with the rest of the configuration, and the plugin
    reads it with ``context.secrets.get(field_name)``.

    **HTTP.** :attr:`http` is the one HTTP client a plugin gets (ADR-0028). It
    belongs to this instance alone, so two instances of one plugin share no
    cookies, and the core closes it after the plugin's ``aclose()``. It sends a
    request only to a host the plugin declares in its ``hosts`` (see
    :class:`~boardtape_sdk.PluginBase`), and checks the first address and every
    redirect before it is sent: any other raises
    :class:`~boardtape_sdk.HostNotDeclaredError`. It keeps the server's proxy
    settings. A connection the plugin opens some other way, with a library or a
    tool of its own, is not checked, but must be declared all the same.

    Each secret must be a top-level field typed ``SecretStr`` or
    ``SecretStr | None``. Boardtape cannot keep a secret apart from the rest of
    the settings anywhere else, so a ``SecretStr`` inside a list, a dict or a
    nested model, or a ``SecretBytes`` field, makes the server quarantine the
    plugin when it loads, with an error that names the field.
    """

    # Read-only properties, not attributes: a protocol attribute is invariant, so
    # an implementation with a narrower type (a FakeSecrets) wouldn't match it.
    @property
    def instance_id(self) -> str:
        """An opaque id of this plugin instance: the same for as long as it exists,
        and never that of another instance, in this installation or in another one
        (ADR-0027). A storage driver writes it into its library marker."""
        ...

    @property
    def log(self) -> logging.Logger: ...
    @property
    def http(self) -> httpx.AsyncClient:
        """This instance's HTTP client, which contacts only the plugin's ``hosts``."""
        ...

    @property
    def secrets(self) -> SecretStore: ...


@runtime_checkable
class JobContext(Protocol):
    """Per-job services. Plugins never touch the database or storage layout directly.

    Secrets and HTTP are not here: use the :class:`PluginContext` from the
    constructor, ``self.context.secrets`` and ``self.context.http`` (ADR-0028).

    **Cancellation** is task cancellation only (ADR-0011): the core cancels the
    task running the plugin call, which raises :class:`asyncio.CancelledError` at
    the next ``await``. Let it propagate; clean up in ``finally``. Code that runs
    for a long time between awaits (a CPU-bound loop, a blocking call in a
    thread) checks the read-only :attr:`cancelled` flag between its steps and
    returns early.
    """

    @property
    def job_id(self) -> str: ...
    @property
    def workdir(self) -> Path:
        """A private directory for this job's files (downloads land here)."""
        ...

    @property
    def log(self) -> logging.Logger: ...

    def progress(
        self,
        fraction: float | None = None,
        *,
        stage: str | None = None,
        message: str | None = None,
        done: int | None = None,
        total: int | None = None,
    ) -> None:
        """Report progress; returns at once and never blocks (ADR-0011).

        ``fraction`` is how much of the job is done, from 0 to 1, or None when
        unknown. ``stage`` names the step (``download``, ``remux``), ``message`` is
        for people, and ``done`` of ``total`` counts what the step works through
        (bytes, items). Call it as often as is convenient: the core keeps the
        latest values and writes them at its own pace.
        """
        ...

    def emit_warning(self, code: str, message: str, *, hint: str | None = None) -> None:
        """Record a problem that did not stop the job; the job's detail shows it.

        ``code`` is stable and machine-readable, like a :class:`~boardtape_sdk.PluginError`'s;
        ``message`` says what happened, and ``hint`` what the user can do about it.
        """
        ...

    @property
    def cancelled(self) -> bool:
        """True once the core has asked the job to stop."""
        ...
