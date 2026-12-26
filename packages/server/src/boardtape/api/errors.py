# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The API's error body, its stable codes, and the handlers that answer with it (API-3).

Every error the API answers with, from a route, a request guard, request
validation or the 500 handler, has one JSON body, ``ErrorResponse``::

    {"code": "http.not_found", "message": "Not Found", "hint": null,
     "retryable": false, "fields": []}

``code``, ``message``, ``hint`` and ``retryable`` are ``boardtape.errors.ErrorFields``,
the shape the ``jobs`` table stores too. ``fields`` names each field a
validation error is about, and is empty otherwise. Codes are dotted and lower
case, ``<area>.<what>``, and never change once published; clients branch on
``code``, never on ``message``.

A route reports an error by raising an ``ApiError`` subclass, which carries its
HTTP status with its code::

    raise NotFound("No such library.", hint="List the libraries to find its id.")

``ApiError.from_error`` passes on a core ``BoardtapeError`` or a plugin's
``PluginError`` under its own code. Any other exception escaping a route,
including a ``BoardtapeError`` that is not an ``ApiError``, is a 500 with no
detail (the traceback goes to the log). FastAPI's ``HTTPException`` still
works: its status picks the code from ``HTTP_STATUS_CODES``.

``add_error_handlers(app)`` installs the handlers; ``error_response(error)`` is
the response for code outside a route, such as the guards in ``.guards``.
Every operation in the OpenAPI schema lists ``ErrorResponse`` as its
``default`` response (``ERROR_RESPONSES``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from http import HTTPStatus
from types import MappingProxyType
from typing import Any, ClassVar, Self

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

from ..errors import BoardtapeError, CodedError, error_fields

__all__ = [
    "ERROR_RESPONSES",
    "HTTP_STATUS_CODES",
    "ApiError",
    "BookmarkletMissing",
    "Conflict",
    "CrossSiteRefused",
    "ErrorResponse",
    "FieldError",
    "Forbidden",
    "HostNotAllowed",
    "InternalError",
    "JobNotCancellable",
    "JobNotRetryable",
    "NotFound",
    "NotSignedIn",
    "RequestTooLarge",
    "SetupHostNotAllowed",
    "SetupRequired",
    "SetupTokenRefused",
    "TooManySignInAttempts",
    "UnsupportedContentType",
    "ValidationFailed",
    "add_error_handlers",
    "error_response",
]

#: Where a request field was: ``FieldError.location``.
LOCATIONS = frozenset({"body", "query", "path", "header", "cookie"})


class FieldError(BaseModel):
    """One field a validation error is about."""

    location: str = Field(
        description='Where the field is: "body", "query", "path", "header" or "cookie".'
    )
    field: str = Field(
        description='The field\'s path within its location, dotted ("items.0.name"); '
        '"" for the whole location, such as a body that is not JSON.'
    )
    message: str = Field(description="What is wrong with it, for a person.")
    code: str = Field(
        description='What is wrong with it, for a program ("missing", "string_too_long"). '
        "New values may be added."
    )


class ErrorResponse(BaseModel):
    """The body of every error the API answers with."""

    code: str = Field(
        description='Stable, machine-readable: "<area>.<what>", such as "http.not_found". '
        "New codes may be added within v1; clients should treat an unknown code by its "
        "HTTP status."
    )
    message: str = Field(description="What went wrong, for a person. Not stable.")
    hint: str | None = Field(description="What to do about it, where there is something to do.")
    retryable: bool = Field(
        description="Whether the same request may succeed later without anything changing."
    )
    fields: list[FieldError] = Field(
        description="The fields a validation error is about; empty for any other error."
    )


#: Every operation's ``default`` response in the OpenAPI schema.
ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    "default": {"model": ErrorResponse, "description": "Error"},
}


class ApiError(BoardtapeError):
    """An error a route answers with: a ``BoardtapeError`` with an HTTP status.

    Subclasses fix ``status_code``, ``code``, ``default_message`` and usually
    ``default_hint``; an instance may override each (``from_error`` does).
    """

    status_code: int = 400
    code = "http.bad_request"
    default_message: ClassVar[str] = "Bad Request"
    default_hint: ClassVar[str | None] = None
    #: Headers every instance sends; ``headers`` adds to them and overrides them.
    default_headers: ClassVar[Mapping[str, str]] = MappingProxyType({})

    def __init__(
        self,
        message: str | None = None,
        *,
        hint: str | None = None,
        retryable: bool | None = None,
        code: str | None = None,
        status_code: int | None = None,
        headers: Mapping[str, str] | None = None,
        fields: Iterable[FieldError] = (),
    ) -> None:
        super().__init__(
            message or self.default_message,
            hint=hint if hint is not None else self.default_hint,
            retryable=retryable,
        )
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.headers = {**self.default_headers, **(headers or {})}
        self.fields = list(fields)

    @classmethod
    def from_error(cls, error: CodedError, *, status_code: int | None = None) -> Self:
        """``error``, a ``BoardtapeError`` or a ``PluginError``, under its own code."""
        fields = error_fields(error)
        return cls(
            fields["message"],
            hint=fields["hint"],
            retryable=fields["retryable"],
            code=fields["code"],
            status_code=status_code,
        )

    def body(self) -> ErrorResponse:
        return ErrorResponse(**error_fields(self), fields=self.fields)


class NotFound(ApiError):
    status_code = 404
    code = "http.not_found"
    default_message = "Not Found"


class Conflict(ApiError):
    status_code = 409
    code = "http.conflict"
    default_message = "Conflict"


class JobNotRetryable(Conflict):
    """A retry of a job that succeeded: there is nothing to retry (ACT-6)."""

    code = "job.not_retryable"
    default_message = "The job succeeded, so there is nothing to retry."
    default_hint = "Only a failed or cancelled job can be retried."


class JobNotCancellable(Conflict):
    """A cancel of a job that already succeeded or failed (ACT-6)."""

    code = "job.not_cancellable"
    default_message = "The job has already finished, so it cannot be cancelled."
    default_hint = "Only a queued or running job can be cancelled."


class NotSignedIn(ApiError):
    """No actor: the request carries no credential, or none that is valid (AUTH-6)."""

    status_code = 401
    code = "auth.unauthenticated"
    default_message = "Sign in to do this."
    default_hint = "Sign in, or send a valid API key."
    #: RFC 9110 asks a 401 to name the scheme: API keys are ``Bearer`` (AUTH-7).
    default_headers = MappingProxyType({"WWW-Authenticate": 'Bearer realm="Boardtape"'})


class Forbidden(ApiError):
    """An actor that ``boardtape.auth.authorize.authorize()`` refused (AUTH-6)."""

    status_code = 403
    code = "auth.forbidden"
    default_message = "You are not allowed to do this."


class SignInRefused(NotSignedIn):
    """A wrong username or password: one answer for both, so it never says which (AUTH-1)."""

    code = "auth.sign_in_refused"
    default_message = "The username or password is not correct."
    default_hint = "Check both and try again."


class SessionRequired(ApiError):
    """A route of the browser session itself, asked with an API key (AUTH-7).

    Signing out, changing the password, ending sessions and managing API keys
    need a person signed in, not a key: a key that leaked cannot lock its
    owner out or make itself new keys.
    """

    status_code = 403
    code = "auth.session_required"
    default_message = "An API key cannot do this."
    default_hint = "Sign in to Boardtape in a browser to do this."


class HomeAssistantRequired(ApiError):
    """A password reset asked with a Boardtape session or an API key (HA-10, ADR-0032).

    It needs no current password because Home Assistant's sign-in is the
    authority. Everywhere else a password is changed with the current one, or
    reset on the server (CLI-5).
    """

    status_code = 403
    code = "auth.home_assistant_required"
    default_message = "A password can be reset only through Home Assistant."
    default_hint = (
        "In the Home Assistant app, open Boardtape from Home Assistant and use Settings, "
        "Security. Elsewhere, run `boardtape reset-password` on the server."
    )


class ThroughHomeAssistant(ApiError):
    """Boardtape's own sign-in, asked through Home Assistant (ADR-0023 decisions 16 and 17).

    Inside Home Assistant a person is signed in by Home Assistant: there is no
    Boardtape session to start or end, and no Boardtape password to change.
    """

    status_code = 409
    code = "auth.through_home_assistant"
    default_message = "Inside Home Assistant, you are signed in through Home Assistant."
    default_hint = (
        "Sign in and out in Home Assistant. To use a Boardtape password, open "
        "Boardtape at its own address."
    )


class HomeAssistantAdminRequired(ApiError):
    """An Ingress request from a Home Assistant user who is not an administrator (PD-12).

    ADR-0023 decision 14: Home Assistant already refuses such users for an app
    with ``panel_admin: true``; this is the second check.
    """

    status_code = 403
    code = "auth.home_assistant_admin_required"
    default_message = "Only Home Assistant administrators can open Boardtape."
    default_hint = "Ask an administrator of this Home Assistant to open it, or to make you one."


class SetupRequired(ApiError):
    """No administrator yet: every route but health, static assets and setup (SETUP-1)."""

    status_code = 503
    code = "setup.required"
    default_message = "Boardtape is not set up yet."
    default_hint = (
        "Open the setup page on the computer Boardtape runs on to create the "
        "administrator, or run `boardtape create-admin`."
    )


class SetupHostNotAllowed(ApiError):
    """The setup routes reached by a name that is neither loopback nor ``server.base_url``'s.

    The ``Host`` header is the client's to choose, so this is not the control
    (the setup token is, PD-3): it keeps a web page in the operator's browser
    away from the wizard (SETUP-3, ADR-0018).
    """

    status_code = 403
    code = "setup.host_not_allowed"
    default_message = "Setup is only open at a loopback address, or at server.base_url."
    default_hint = (
        "Open Boardtape as http://localhost on the computer it runs on, set server.base_url "
        "to the address you use and restart, or create the administrator with "
        "`boardtape create-admin`."
    )


class SetupTokenRefused(ApiError):
    """A missing, wrong or used setup token: one message for all three (SETUP-4)."""

    status_code = 403
    code = "setup.token_refused"
    default_message = "The setup token is not valid."
    default_hint = (
        "Copy the token from the line that starts with 'Boardtape setup token:' in the log "
        "of `boardtape serve`. After five wrong tokens it stops working: restart Boardtape "
        "for a new one, or run `boardtape create-admin`."
    )


class ValidationFailed(ApiError):
    """The request's fields are not valid; ``fields`` names each one."""

    status_code = 422
    code = "request.invalid"
    default_message = "The request is not valid."
    default_hint = "Correct the fields listed and send it again."


class CurrentPasswordIncorrect(ValidationFailed):
    """Changing a password needs the current one, and this is not it (AUTH-5)."""

    code = "auth.current_password_incorrect"
    default_message = "The current password is not correct."
    default_hint = "Enter the password you sign in with now."


class PasswordAlreadySet(ApiError):
    """A first password for a user who has one: change it instead (ADR-0023 decision 26)."""

    status_code = 409
    code = "auth.password_already_set"
    default_message = "You already have a Boardtape password."
    default_hint = "Change it instead, giving the current one."


class NoPassword(ApiError):
    """Changing the password of a user who has none: set a first one (ADR-0023 decision 26)."""

    status_code = 409
    code = "auth.no_password"
    default_message = "You have no Boardtape password to change."
    default_hint = "Set a first username and password instead."


class UsernameTaken(ValidationFailed):
    """A username another user signs in with."""

    code = "auth.username_taken"
    default_message = "Another user has this username."
    default_hint = "Choose another username."


class HostNotAllowed(ApiError):
    status_code = 400
    code = "request.host_not_allowed"
    default_message = "Host not allowed."
    default_hint = (
        "If this is your Boardtape address, set server.base_url "
        "or add the name to server.allowed_hosts."
    )


class HostMalformed(ApiError):
    """An Ingress request with no ``Host``, more than one, or one that does not parse.

    Through Ingress any single, well-formed name is accepted (ADR-0023
    decision 18), so ``HostNotAllowed``'s hint about the settings would not help.
    """

    status_code = 400
    code = "request.host_malformed"
    default_message = "The Host header is missing, repeated or malformed."


class CrossSiteRefused(ApiError):
    status_code = 403
    code = "request.cross_site"
    default_message = "Cross-site request refused."
    default_hint = "If this is your own web client, add its origin to cors.allowed_origins."


class UnsupportedContentType(ApiError):
    status_code = 415
    code = "request.unsupported_content_type"
    default_message = "Unsupported content type."
    default_hint = "Send JSON (Content-Type: application/json)."


class RequestTooLarge(ApiError):
    status_code = 413
    code = "request.body_too_large"
    default_message = "Request body too large."


class TooManySignInAttempts(ApiError):
    """Sign-in is slowed for now (AUTH-3); ``Retry-After`` says for how many seconds.

    It does not say why: not whether the username or the address had too many
    failures, nor whether the username exists.
    """

    status_code = 429
    code = "auth.too_many_attempts"
    default_message = "Too many sign-in attempts. Try again later."
    retryable = True

    def __init__(self, retry_after: int = 1) -> None:
        self.retry_after = max(1, retry_after)
        unit = "second" if self.retry_after == 1 else "seconds"
        super().__init__(
            hint=f"Wait {self.retry_after} {unit}, then sign in again.",
            headers={"Retry-After": str(self.retry_after)},
        )


class BookmarkletMissing(ApiError):
    """The package was built without the bookmarklet, as a source checkout's is at first."""

    status_code = 503
    code = "bookmarklet.not_built"
    default_message = "This installation of Boardtape has no bookmarklet built into it."
    default_hint = (
        "In a source checkout, build it with `node clients/bookmarklet/build.mjs --template "
        "packages/server/src/boardtape/bookmarklet.txt`. An installed package or image that "
        "lacks it was not built correctly."
    )


class InternalError(ApiError):
    status_code = 500
    code = "server.internal_error"
    default_message = "Internal Server Error"
    default_hint = "The server's log has the details."


#: The code for an ``HTTPException`` (FastAPI's or Starlette's) with each status.
#: Statuses that an ``ApiError`` subclass covers share its code.
HTTP_STATUS_CODES: Mapping[int, str] = {
    400: "http.bad_request",
    401: "http.unauthorized",
    403: "http.forbidden",
    404: NotFound.code,
    405: "http.method_not_allowed",
    406: "http.not_acceptable",
    409: Conflict.code,
    410: "http.gone",
    413: RequestTooLarge.code,
    415: UnsupportedContentType.code,
    422: ValidationFailed.code,
    429: "http.too_many_requests",
    500: InternalError.code,
    501: "http.not_implemented",
    503: "http.service_unavailable",
}
#: Statuses whose ``HTTPException`` is ``retryable``.
RETRYABLE_STATUSES = frozenset({429, 503})


def error_response(error: ApiError) -> JSONResponse:
    """The response for ``error``: its status, its headers and an ``ErrorResponse``."""
    return JSONResponse(
        error.body().model_dump(mode="json"),
        status_code=error.status_code,
        headers=error.headers or None,
    )


def from_http_exception(exc: HTTPException) -> ApiError:
    status = exc.status_code
    code = HTTP_STATUS_CODES.get(status) or (
        "http.server_error" if status >= 500 else "http.client_error"
    )
    message = exc.detail if isinstance(exc.detail, str) and exc.detail else None
    if message is None:
        try:
            message = HTTPStatus(status).phrase
        except ValueError:
            message = "Error"
    return ApiError(
        message,
        code=code,
        status_code=status,
        retryable=status in RETRYABLE_STATUSES,
        headers=exc.headers,
    )


def field_errors(errors: Sequence[Any]) -> list[FieldError]:
    """FastAPI's validation errors as ``FieldError``: never the input they refused (SEC-7)."""
    fields: list[FieldError] = []
    for error in errors:
        loc = tuple(error.get("loc", ()))
        location = str(loc[0]) if loc and loc[0] in LOCATIONS else "body"
        path = loc[1:] if loc and loc[0] in LOCATIONS else loc
        kind = str(error.get("type", "invalid"))
        field = "" if kind == "json_invalid" else ".".join(str(part) for part in path)
        fields.append(
            FieldError(location=location, field=field, message=str(error.get("msg", "")), code=kind)
        )
    return fields


# ---- Handlers --------------------------------------------------------------------


async def api_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, ApiError)
    return error_response(exc)


async def http_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, HTTPException)
    if exc.status_code in (204, 304):  # no body allowed, as Starlette's own handler does
        return Response(status_code=exc.status_code, headers=exc.headers)
    return error_response(from_http_exception(exc))


async def validation_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)
    return error_response(ValidationFailed(fields=field_errors(exc.errors())))


async def internal_error(request: Request, exc: Exception) -> Response:
    """Unhandled exceptions: a JSON 500 with no detail (the traceback goes to the log)."""
    return error_response(InternalError())


def add_error_handlers(app: FastAPI) -> None:
    """Answer every error from a route, validation and the 500 handler with ``ErrorResponse``.

    The ``Exception`` handler is Starlette's ``ServerErrorMiddleware``'s, which
    answers and then re-raises, so the server logs the traceback.
    """
    app.add_exception_handler(ApiError, api_error)
    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(Exception, internal_error)
