# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The boot-time settings in effect, and where each came from (CFG-2, SEC-7).

``effective_settings`` walks the ``Settings`` the server started with, so a
setting added there is in the result without being named here.

No secret is in the result:

- A setting is **secret** when its type holds a ``SecretStr``, at any depth, or
  its name says it is one (``smtp_password``, by the redactor's rules, which
  err on the side of hiding). It says only whether it has a value.
- Any other text that holds a URL loses the URL's user information and query,
  where a password can be: ``database.url`` shows its host and database.
- The redactor (``boardtape.jobs.redact``) runs over what is left.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel
from pydantic_core import to_jsonable_python

from ..jobs.redact import REDACTED, redact
from ..plugins.secret_fields import holds_secret
from .settings import ENV_PREFIX, Settings

__all__ = ["EffectiveSetting", "SettingOrigin", "effective_settings", "without_credentials"]


class SettingOrigin:
    """Known values of a setting's origin. More may be added."""

    DEFAULT: Final = "default"
    CONFIG_FILE: Final = "config_file"
    SECRET_FILE: Final = "secret_file"
    ENVIRONMENT: Final = "environment"
    #: An option of ``boardtape serve``.
    COMMAND_LINE: Final = "command_line"
    #: Given by the code that started the server, not by the operator: a test, for example.
    OVERRIDE: Final = "override"


@dataclass(frozen=True)
class EffectiveSetting:
    #: As in config.yaml, dotted: ``server.port``.
    name: str
    environment_variable: str
    #: None for a secret, whether or not it is set.
    value: Any
    secret: bool
    is_set: bool
    origin: str
    #: The option, the variable or the file it came from; None for a default.
    origin_name: str | None


def effective_settings(
    settings: Settings, command_line: Mapping[str, Any] | None = None
) -> list[EffectiveSetting]:
    """Every boot-time setting, in the order ``Settings`` declares them.

    ``command_line`` is what ``serve`` was given as options, by the setting's
    name: it wins over ``settings``.
    """
    return list(_walk(settings, command_line or {}, settings, ()))


def _walk(
    settings: Settings, command_line: Mapping[str, Any], section: BaseModel, above: tuple[str, ...]
) -> Iterator[EffectiveSetting]:
    for name, field in type(section).model_fields.items():
        path = (*above, name)
        value = getattr(section, name)
        if isinstance(value, BaseModel):
            yield from _walk(settings, command_line, value, path)
            continue
        secret = _names_a_secret(name) or holds_secret(field.annotation)
        dotted = ".".join(path)
        if dotted in command_line:
            value = command_line[dotted]
            origin, origin_name = SettingOrigin.COMMAND_LINE, f"--{name.replace('_', '-')}"
        else:
            origin, origin_name = _origin(settings, path)
        yield EffectiveSetting(
            name=dotted,
            environment_variable=_variable(path),
            value=None if secret else _shown(value),
            secret=secret,
            is_set=_is_set(value),
            origin=origin,
            origin_name=origin_name,
        )


def _is_set(value: object) -> bool:
    try:
        return value is not None and len(value) > 0  # type: ignore[arg-type]
    except TypeError:  # a number, a path: it has a value
        return True


# ---------------------------------------------------------------- where it came from


def _variable(path: tuple[str, ...]) -> str:
    return ENV_PREFIX + "__".join(path).upper()


def _gives(names: Mapping[str, Any], path: tuple[str, ...]) -> bool:
    node: Mapping[str, Any] | None = names
    for name in path:
        if node is None:  # the whole section, as something that is not a mapping
            return True
        if name not in node:
            return False
        node = node[name]
    return True


def _files(directory: str) -> dict[str, str]:
    """The names of the files in ``directory``, by their lower-case names."""
    try:
        return {name.lower(): name for name in os.listdir(directory)}
    except OSError:  # it was there when the server started
        return {}


def _origin(settings: Settings, path: tuple[str, ...]) -> tuple[str, str | None]:
    for kind, place, names in settings._given:
        if not _gives(names, path):
            continue
        # One variable or file may give a whole section, as JSON.
        givers = [path[:end] for end in range(len(path), 0, -1)]
        if kind == SettingOrigin.ENVIRONMENT:
            present = {name.upper() for name in os.environ}
            found = [v for v in map(_variable, givers) if v in present]
            return kind, found[0] if found else _variable(path)
        if kind == SettingOrigin.SECRET_FILE:
            names_of = ["__".join(giver) for giver in givers]
            files = _files(place)  # a secret's name may be in any case
            name = next((files[n] for n in names_of if n in files), names_of[0])
            return kind, str(Path(place) / name)
        return kind, place or None
    return SettingOrigin.DEFAULT, None


# ---------------------------------------------------------------- without a secret


def _names_a_secret(name: str) -> bool:
    return redact(f"{name}=x") != f"{name}=x"


_URL = re.compile(r"(?s)(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?P<rest>.*)")


def without_credentials(text: str) -> str:
    """``text`` without the user information and the query of a URL in it.

    A password that is not percent-encoded may hold ``@``, ``/``, ``?`` or
    ``#``, and SQLAlchemy accepts some of those, so everything up to the last
    ``@`` goes; when one comes after a ``?`` or a ``#``, which of them ends the
    password cannot be told, and nothing after the scheme is kept.
    """

    def clean(match: re.Match[str]) -> str:
        scheme, rest = match["scheme"], match["rest"]
        head, mark, tail = re.fullmatch(r"(?s)([^?#]*)([?#]?)(.*)", rest).groups()  # type: ignore[union-attr]
        if "@" in tail:
            return scheme + REDACTED
        if "@" in head:
            head = f"{REDACTED}@{head.rpartition('@')[2]}"
        return scheme + head + (mark + REDACTED if tail else "")

    return redact(_URL.sub(clean, text, count=1))


def _shown(value: object) -> Any:
    """``value`` as JSON, each text in it without a secret."""
    return _clean(to_jsonable_python(value, fallback=str))


def _clean(value: Any) -> Any:
    match value:
        case str():
            return without_credentials(value)
        case list():
            return [_clean(item) for item in value]
        case dict():
            return {
                without_credentials(str(name)): REDACTED
                if _names_a_secret(str(name))
                else _clean(item)
                for name, item in value.items()
            }
    return value
