# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Which fields of a plugin's ``config_model`` are secrets (ADR-0011, CFG-6).

A plugin declares a secret as a top-level ``pydantic.SecretStr`` field of its
``config_model``, which may be optional (``SecretStr | None``). Each such value
is kept apart from the rest of the settings, encrypted in the ``secrets``
table. A ``SecretStr`` anywhere else (inside a list, a dict or a nested model)
or a ``SecretBytes`` could not be kept apart that way: the registry quarantines
a plugin that declares one, naming the fields (``unsupported_secrets``).
"""

from __future__ import annotations

import types
import typing

from pydantic import BaseModel, SecretBytes, SecretStr

__all__ = ["holds_secret", "secret_fields", "unsupported_secrets"]


def _is_secret_str(annotation: object) -> bool:
    """``SecretStr``, or ``SecretStr | None``: what a top-level secret field may be."""
    if annotation is SecretStr:
        return True
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        return args == [SecretStr]
    return False


def _mentions_secret(annotation: object, seen: set[type]) -> bool:
    if annotation in (SecretStr, SecretBytes):
        return True
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation in seen:
            return False
        seen.add(annotation)
        return any(_mentions_secret(f.annotation, seen) for f in annotation.model_fields.values())
    return any(_mentions_secret(arg, seen) for arg in typing.get_args(annotation))


def holds_secret(annotation: object) -> bool:
    """Whether a field of this type can hold a secret, at any depth."""
    return _mentions_secret(annotation, set())


def secret_fields(model: type[BaseModel]) -> tuple[str, ...]:
    """The names of ``model``'s secret fields: its top-level ``SecretStr`` fields, in order."""
    return tuple(
        name for name, info in model.model_fields.items() if _is_secret_str(info.annotation)
    )


def unsupported_secrets(model: type[BaseModel]) -> tuple[str, ...]:
    """The fields of ``model`` that hold a secret Boardtape cannot keep apart from the rest."""
    return tuple(
        name
        for name, info in model.model_fields.items()
        if not _is_secret_str(info.annotation) and holds_secret(info.annotation)
    )
