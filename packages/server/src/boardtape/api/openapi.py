# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""How requests authenticate, as the OpenAPI schema declares it (AUTH-6, AUTH-7).

This describes what the routes do and enforces nothing: ``api.deps.require``
finds and authorizes the actor, and ``api.v1.auth`` refuses the credentials
its routes do not take. ``tests/test_openapi_security.py`` holds each
operation's declaration to its route's own check.

An operation that says nothing takes an API key or a Boardtape session, as a
route with a ``require()`` check does by default. The others pass one of these
as the route's ``openapi_extra``:

- ``PUBLIC``: no credential (a route on AUTH-6's public list);
- ``SESSION_ONLY``: a session, never an API key;
- ``HOME_ASSISTANT_ONLY``: only a request through Home Assistant can succeed.

An operation's ``security`` is a list of alternatives. The key comes first,
because generated samples use the first one. Inside the Home Assistant app a
request through Ingress is signed in by Home Assistant (ADR-0023 decision 13).
A client of the API cannot send that sign-in itself, so it is declared only
where nothing else works, and the scheme's description says the rest.
"""

from __future__ import annotations

from typing import Any, Final

from ..auth.keys import KEY_PREFIX
from ..auth.sessions import SESSION_COOKIE

__all__ = [
    "HOME_ASSISTANT_ONLY",
    "KEY_OR_SESSION",
    "PUBLIC",
    "SECURITY_SCHEMES",
    "SESSION_ONLY",
    "declare_security",
]

SECURITY_SCHEMES: Final[dict[str, dict[str, str]]] = {
    "apiKey": {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": f"{KEY_PREFIX}...",
        "description": f"An API key, sent as `Authorization: Bearer {KEY_PREFIX}...`. Create one "
        "in Settings, under Security. It acts as the user who made it.",
    },
    "session": {
        "type": "apiKey",
        "in": "cookie",
        "name": SESSION_COOKIE,
        "description": "The cookie that `POST /api/v1/auth/sign-in` sets in a browser. For "
        "scripts, use an API key where the operation takes one.",
    },
    "homeAssistant": {
        "type": "apiKey",
        "in": "header",
        "name": "X-Remote-User-Id",
        "description": "Home Assistant's own sign-in, inside the Home Assistant app. Home "
        "Assistant adds this header when you open Boardtape through it; Boardtape ignores one "
        "that a client sends itself. Opened that way, Boardtape needs no API key or session "
        "for its other operations either.",
    },
}

#: What an operation takes unless its route says otherwise.
KEY_OR_SESSION: Final[list[dict[str, list[str]]]] = [{"apiKey": []}, {"session": []}]

PUBLIC: Final[dict[str, Any]] = {"security": []}
SESSION_ONLY: Final[dict[str, Any]] = {"security": [{"session": []}]}
HOME_ASSISTANT_ONLY: Final[dict[str, Any]] = {"security": [{"homeAssistant": []}]}


def declare_security(schema: dict[str, Any]) -> dict[str, Any]:
    """Add the security schemes, and ``KEY_OR_SESSION`` to each operation that declares nothing."""
    schema.setdefault("components", {})["securitySchemes"] = SECURITY_SCHEMES
    for operations in schema.get("paths", {}).values():
        for operation in operations.values():
            operation.setdefault("security", KEY_OR_SESSION)
    return schema
