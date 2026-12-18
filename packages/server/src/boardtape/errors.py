# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The core exception base (ADR-0017).

Every error the core reports to a user, and every error the ``jobs`` table
stores, has the same four fields: a stable machine-readable ``code``, a
``message``, an optional ``hint`` saying what to do, and ``retryable``, which
tells the job runner whether a retry with backoff may succeed or whether the
user must act first.

``BoardtapeError`` is the base of the core's own errors. Each subclass fixes its
``code`` (and usually ``retryable``) as class attributes, so a caller raises
``MigrationError("...")`` rather than repeating the code. Codes are dotted and
lower case, ``<area>.<what>``, like the SDK's ``plugin.config_invalid``.

Plugins raise the SDK's ``PluginError``, which the core cannot subclass from
here (the SDK does not depend on the server). Both have the same four
attributes, so code that records or reports an error accepts ``CodedError``,
the structural type both satisfy, and ``error_fields`` turns either into the
stored shape.
"""

from __future__ import annotations

from typing import Protocol, TypedDict, runtime_checkable


class ErrorFields(TypedDict):
    """An error as the ``jobs`` table and the API store and return it."""

    code: str
    message: str
    hint: str | None
    retryable: bool


@runtime_checkable
class CodedError(Protocol):
    """Any error carrying the four fields: ``BoardtapeError`` and the SDK's ``PluginError``."""

    code: str
    message: str
    hint: str | None
    retryable: bool


class BoardtapeError(Exception):
    """Base of the core's errors: a stable ``code``, a message, a hint and ``retryable``.

    ``code`` and ``retryable`` default to the class's values; ``retryable`` can be
    overridden per instance when one subclass covers both cases.
    """

    code: str = "core.error"
    retryable: bool = False

    def __init__(self, message: str, *, hint: str | None = None, retryable: bool | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint
        if retryable is not None:
            self.retryable = retryable

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code!r}, message={self.message!r})"

    def to_dict(self) -> ErrorFields:
        return error_fields(self)


def error_fields(error: CodedError) -> ErrorFields:
    """The stored shape of ``error``: a ``BoardtapeError`` or a ``PluginError``."""
    return {
        "code": error.code,
        "message": error.message,
        "hint": error.hint,
        "retryable": error.retryable,
    }
