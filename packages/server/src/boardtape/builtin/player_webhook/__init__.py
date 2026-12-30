# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The webhook player: tells an HTTP endpoint that publications changed (PLY-3, PLY-4, SEC-5).

An instance sends one request per batch of changes, in one of two modes.

**Signed JSON** (``mode: signed_json``, the default; PLY-3). A ``POST`` of a
JSON document to ``url``::

    {"id": "<delivery id>", "type": "publications.changed", "timestamp": 1797700000,
     "changes": [{"event": "publication.created", "publication_id": "...",
                  "storage_id": "...", "paths": {...}, "previous_paths": {...}}]}

``type`` is ``test`` for a test notification (PLY-7), whose ``changes`` is
empty. Three headers go with it:

- ``Boardtape-Delivery``: the delivery id, also the document's ``id``;
- ``Boardtape-Timestamp``: when it was sent, in Unix seconds, also its ``timestamp``;
- ``Boardtape-Signature``: ``v1=`` and the lowercase hex HMAC-SHA256, keyed
  with the instance's secret as UTF-8, of the timestamp, a ``.``, and the raw
  body, byte for byte.

A receiver that holds the secret recomputes the signature over the body it
received and compares the two in constant time: a match means this instance
sent it and nothing altered it. It rejects a timestamp more than five minutes
from its own clock, and a delivery id it has already accepted in that time,
so a delivery that is captured and sent again is refused. Every delivery,
retries included, has a new id and timestamp. docs/webhook-player.md shows
a receiver.

**Templated request** (``mode: template``; PLY-4). For a media server with a
refresh endpoint of its own: ``method``, ``url``, ``headers`` and ``body`` are
templates in which ``${name}`` is replaced by one of ``TEMPLATE_VARIABLES``
(``$$`` is a literal ``$``): ``secret``, ``delivery_id``, ``timestamp``,
``count`` (the number of changes, 0 for a test) and ``payload`` (the signed
mode's JSON document, unsigned). In ``url`` each value is percent-encoded.
The secret is optional here, and holds the server's token or password, so it
is stored encrypted rather than with the other settings.

**Only the configured address** (SEC-5). ``url`` is validated when the
instance is saved: an absolute ``http`` or ``https`` URL with a host, without
user information or a fragment, and in template mode with no variable before
its path. Every request goes to that scheme, host and port, and a request
whose rendered URL would not is refused. Redirects are never followed. A
private address is allowed: a homelab media server is normally on one.

**Results.** A ``2xx`` answer is delivered. A timeout, a connection that
fails, ``408``, ``425``, ``429`` and ``5xx`` may succeed later, so they are
retryable, with ``Retry-After`` read into ``retry_after_ms``. A redirect and
any other answer are not retryable: the settings need changing. Only the
answer's status is read, never its body, and a detail names the address by
its scheme, host and port only, since a path or query may hold a secret.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from string import Template
from typing import Any, ClassVar, Final, Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationInfo, field_validator

from boardtape_sdk import (
    DeliveryConventions,
    HealthStatus,
    JobContext,
    NotifyResult,
    PluginContext,
    PluginHealth,
    PublishedChange,
    url_host,
)

from .._skeleton import BuiltinPlugin

__all__ = [
    "HEADER_DELIVERY",
    "HEADER_SIGNATURE",
    "HEADER_TIMESTAMP",
    "MIN_SECRET_LENGTH",
    "TEMPLATE_VARIABLES",
    "TYPE_CHANGED",
    "TYPE_TEST",
    "Webhook",
    "WebhookConfig",
]

HEADER_DELIVERY: Final = "Boardtape-Delivery"
HEADER_TIMESTAMP: Final = "Boardtape-Timestamp"
HEADER_SIGNATURE: Final = "Boardtape-Signature"
#: The signature scheme's version, the prefix of ``Boardtape-Signature``'s value.
SIGNATURE_VERSION: Final = "v1"
#: The document's ``type`` for a batch of changes, and for a test notification.
TYPE_CHANGED: Final = "publications.changed"
TYPE_TEST: Final = "test"
#: The shortest secret signed JSON accepts.
MIN_SECRET_LENGTH: Final = 16
#: The names a template may use.
TEMPLATE_VARIABLES: Final = frozenset({"secret", "delivery_id", "timestamp", "count", "payload"})
#: Answers that may succeed if the request is sent again later.
RETRYABLE_STATUS: Final = frozenset({408, 425, 429, 500, 502, 503, 504})
#: The longest ``Retry-After`` taken as given, in milliseconds.
MAX_RETRY_AFTER_MS: Final = 3_600_000
MAX_HEADERS: Final = 20
MAX_HEADER_VALUE: Final = 4096
MAX_BODY: Final = 65_536
#: Headers a template may not set: httpx sets them from the URL and the body.
RESERVED_HEADERS: Final = frozenset({"host", "content-length", "transfer-encoding", "connection"})

_URL = re.compile(
    r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://(?P<authority>[^/?#]*)(?P<rest>.*)$", re.S
)
# RFC 9110's token characters, without "$", so a header name is never a template.
_HEADER_NAME = re.compile(r"^[!#%&'*+.^_`|~0-9A-Za-z-]+$")
_SAMPLE = dict.fromkeys(TEMPLATE_VARIABLES, "0")


class Origin(BaseModel):
    """Where every request of an instance goes: a scheme, a host and a port."""

    model_config = ConfigDict(frozen=True)

    scheme: str
    host: str
    port: int

    def __str__(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        default = {"http": 80, "https": 443}[self.scheme]
        return f"{self.scheme}://{host}" + ("" if self.port == default else f":{self.port}")


def origin_of(url: str) -> Origin:
    """The scheme, host and port of ``url``, which must be an absolute http(s) URL.

    Raises ``ValueError`` with a message for people.
    """
    match = _URL.match(url)
    if match is None:
        raise ValueError("must be an absolute http or https URL, such as http://192.0.2.10:8096/")
    scheme = match["scheme"].lower()
    if scheme not in ("http", "https"):
        raise ValueError("must be an http or https URL")
    authority = match["authority"]
    if "@" in authority:
        raise ValueError(
            "must not hold a user name or password: in template mode, put the credential "
            "in the secret and use ${secret}"
        )
    try:
        parsed = httpx.URL(f"{scheme}://{authority}/")
    except httpx.InvalidURL as exc:
        raise ValueError(f"has a host or port that is not valid ({exc})") from None
    if not parsed.raw_host.removesuffix(b"."):
        raise ValueError("must name a host")
    try:
        host = url_host(str(parsed))
    except ValueError:
        shown = parsed.raw_host.decode("ascii", "replace")
        raise ValueError(
            f"has a host that is not a host name or an IP address: {shown!r}"
        ) from None
    port = parsed.port or {"http": 80, "https": 443}[scheme]
    if not 0 < port < 65536:
        raise ValueError(f"has a port that is not valid ({port})")
    return Origin(scheme=scheme, host=host, port=port)


def _check_template(text: str, what: str) -> str:
    template = Template(text)
    if not template.is_valid():
        raise ValueError(f"{what}: a '$' must start ${{name}} or be written '$$'")
    unknown = sorted(set(template.get_identifiers()) - TEMPLATE_VARIABLES)
    if unknown:
        known = ", ".join(f"${{{name}}}" for name in sorted(TEMPLATE_VARIABLES))
        raise ValueError(f"{what}: unknown variable {', '.join(unknown)}; use {known}")
    return text


def _uses_secret(*texts: str | None) -> bool:
    return any(text and "secret" in Template(text).get_identifiers() for text in texts)


class WebhookConfig(BaseModel):
    """The settings of a webhook player instance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["signed_json", "template"] = Field(
        default="signed_json",
        description=(
            "signed_json sends a signed JSON document that a receiver can verify; template "
            "sends a request of your own design, for a media server's refresh endpoint."
        ),
    )
    url: str = Field(
        title="Address",
        description=(
            "Where requests go: an http or https URL. In template mode, ${name} variables "
            "may appear in its path and query, never in its host. Put a key, token or "
            "password in Secret, not here, and write ${secret} where it belongs."
        ),
        max_length=2048,
    )
    method: Literal["GET", "POST", "PUT", "PATCH"] = Field(
        default="POST", description="Template mode only: the request's method."
    )
    headers: dict[str, str] = Field(
        default_factory=dict,
        description="Template mode only: header names to their values, which may use variables.",
    )
    body: str | None = Field(
        default=None,
        description=(
            "Template mode only: the request's body, which may use variables. Sent as "
            "application/json unless a Content-Type header says otherwise."
        ),
        json_schema_extra={"contentMediaType": "text/plain"},  # several lines, in a form
    )
    secret: SecretStr | None = Field(
        default=None,
        validate_default=True,
        description=(
            "signed_json: the key deliveries are signed with, at least 16 characters, which "
            "the receiver must also hold. template: a token or password, used as ${secret}."
        ),
    )
    timeout_seconds: float = Field(
        title="Time limit in seconds",
        default=10,
        gt=0,
        le=60,
        description="How long to wait for an answer, in seconds.",
    )

    @field_validator("url")
    @classmethod
    def _check_url(cls, url: str, info: ValidationInfo) -> str:
        match = _URL.match(url)
        if match is None:
            origin_of(url)  # raises with the message for this case
            raise AssertionError  # pragma: no cover - origin_of refused it
        if "#" in match["rest"]:
            raise ValueError("must not have a fragment (#...): it is never sent")
        if info.data.get("mode") == "template":
            if "$" in match["scheme"] or "$" in match["authority"]:
                raise ValueError(
                    "may use ${name} variables only in its path and query, so that every "
                    "request goes to the same host (SEC-5)"
                )
            _check_template(match["rest"], "url")
            rendered = match["scheme"] + "://" + match["authority"]
            rendered += Template(match["rest"]).substitute(_SAMPLE)
        else:
            rendered = url
        origin_of(url)
        try:
            httpx.URL(rendered)
        except httpx.InvalidURL as exc:
            raise ValueError(f"is not a valid URL ({exc})") from None
        return url

    @field_validator("headers")
    @classmethod
    def _check_headers(cls, headers: dict[str, str]) -> dict[str, str]:
        if len(headers) > MAX_HEADERS:
            raise ValueError(f"at most {MAX_HEADERS} headers")
        seen: set[str] = set()
        for name, value in headers.items():
            folded = name.lower()
            if not _HEADER_NAME.match(name):
                raise ValueError(f"{name!r} is not a header name")
            if folded in RESERVED_HEADERS:
                raise ValueError(f"{name} is set by Boardtape and cannot be changed")
            if folded in seen:
                raise ValueError(f"{name} is given twice")
            seen.add(folded)
            if len(value) > MAX_HEADER_VALUE:
                raise ValueError(f"{name}: at most {MAX_HEADER_VALUE} characters")
            if any(ch in value for ch in "\r\n\0"):
                raise ValueError(f"{name}: a header value cannot hold a line break")
            _check_template(value, name)
        return headers

    @field_validator("body")
    @classmethod
    def _check_body(cls, body: str | None) -> str | None:
        if body is not None:
            if len(body.encode("utf-8")) > MAX_BODY:
                raise ValueError(f"at most {MAX_BODY} bytes")
            _check_template(body, "body")
        return body

    @field_validator("secret")
    @classmethod
    def _check_secret(cls, secret: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        value = secret.get_secret_value() if secret is not None else ""
        if info.data.get("mode", "signed_json") == "signed_json":
            if len(value) < MIN_SECRET_LENGTH:
                raise ValueError(
                    f"signed JSON needs a secret of at least {MIN_SECRET_LENGTH} characters, "
                    "which the receiver also holds"
                )
        elif not value and _uses_secret(
            info.data.get("url"), info.data.get("body"), *(info.data.get("headers") or {}).values()
        ):
            raise ValueError("the template uses ${secret}, so the secret must be set")
        return secret


class _Refused(Exception):
    """A request this instance will not send; the message says why, for people."""


def _retry_after_ms(value: str | None, now: float) -> int | None:
    """``Retry-After`` (seconds, or an HTTP date) in milliseconds, at most an hour."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        delay = float(value)
    else:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt.UTC)
        delay = when.timestamp() - now
    return max(0, min(int(delay * 1000), MAX_RETRY_AFTER_MS))


class Webhook(BuiltinPlugin):
    """Signed JSON, or a templated request, to one configured address (see the module)."""

    id: ClassVar[str] = "webhook"
    config_model: ClassVar[type[BaseModel]] = WebhookConfig

    def __init__(self, config: BaseModel, context: PluginContext) -> None:
        super().__init__(config, context)
        self.settings: WebhookConfig = (
            config
            if isinstance(config, WebhookConfig)
            else WebhookConfig.model_validate(config.model_dump())
        )
        self.origin: Origin = origin_of(self.settings.url)
        #: The one host it sends to (ADR-0028): its URL's, which a template may not change.
        self.hosts: frozenset[str] = frozenset({self.origin.host})
        #: The clock deliveries are stamped with, in Unix seconds; tests replace it.
        self.clock: Callable[[], float] = time.time
        #: Makes each delivery's id; tests replace it.
        self.new_id: Callable[[], str] = lambda: secrets.token_hex(16)

    async def health(self) -> PluginHealth:
        """Says where it sends, without sending anything: a test notification does that."""
        if self.settings.mode == "signed_json":
            message = f"Sends signed JSON to {self.origin}."
        else:
            message = f"Sends a templated {self.settings.method} request to {self.origin}."
        return PluginHealth(
            status=HealthStatus.OK,
            message=message,
            hint="Send a test notification to check that it arrives.",
        )

    def wants(self) -> DeliveryConventions:
        return DeliveryConventions()

    async def notify(self, changes: Sequence[PublishedChange], ctx: JobContext) -> NotifyResult:
        """One request for ``changes``; an empty batch is a test notification (PLY-7)."""
        delivery_id = self.new_id()
        timestamp = int(self.clock())
        payload = self._payload(changes, delivery_id, timestamp)
        try:
            if self.settings.mode == "signed_json":
                request = self._signed(payload, delivery_id, timestamp)
            else:
                request = self._templated(payload, delivery_id, timestamp, len(changes))
        except _Refused as exc:
            return NotifyResult(delivered=False, detail=str(exc))
        return await self._send(self.context.http, *request)

    # ------------------------------------------------------------ the request

    def _payload(
        self, changes: Sequence[PublishedChange], delivery_id: str, timestamp: int
    ) -> bytes:
        document: dict[str, Any] = {
            "id": delivery_id,
            "type": TYPE_CHANGED if changes else TYPE_TEST,
            "timestamp": timestamp,
            "changes": [change.model_dump(mode="json") for change in changes],
        }
        return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def _sends_secret(self) -> bool:
        """Whether a request carries the secret, or a signature made with it."""
        settings = self.settings
        return settings.mode == "signed_json" or _uses_secret(
            settings.url, settings.body, *settings.headers.values()
        )

    def _secret(self) -> str | None:
        return self.context.secrets.get("secret") or None

    def _signed(
        self, payload: bytes, delivery_id: str, timestamp: int
    ) -> tuple[str, str, dict[str, str], bytes]:
        secret = self._secret()
        if secret is None:
            raise _Refused("No secret is set, so the delivery cannot be signed: set one.")
        digest = hmac.new(
            secret.encode("utf-8"), f"{timestamp}.".encode("ascii") + payload, hashlib.sha256
        ).hexdigest()
        headers = {
            "Content-Type": "application/json",
            HEADER_DELIVERY: delivery_id,
            HEADER_TIMESTAMP: str(timestamp),
            HEADER_SIGNATURE: f"{SIGNATURE_VERSION}={digest}",
        }
        return "POST", self.settings.url, headers, payload

    def _templated(
        self, payload: bytes, delivery_id: str, timestamp: int, count: int
    ) -> tuple[str, str, dict[str, str], bytes]:
        values = {
            "secret": self._secret() or "",
            "delivery_id": delivery_id,
            "timestamp": str(timestamp),
            "count": str(count),
            "payload": payload.decode("utf-8"),
        }
        match = _URL.match(self.settings.url)
        assert match is not None  # the config's validator said so
        encoded = {name: quote(value, safe="") for name, value in values.items()}
        url = match["scheme"] + "://" + match["authority"]
        url += Template(match["rest"]).substitute(encoded)
        try:
            same = origin_of(url) == self.origin
        except ValueError:
            same = False
        if not same:  # pragma: no cover - the percent-encoding above rules it out
            raise _Refused(f"The rendered URL does not go to {self.origin}: not sent.")
        headers: dict[str, str] = {}
        for name, value in self.settings.headers.items():
            rendered = Template(value).substitute(values)
            if any(ch in rendered for ch in "\r\n\0"):
                raise _Refused(
                    f"The {name} header would hold a line break once its variables are "
                    "filled in: not sent. Check the secret."
                )
            headers[name] = rendered
        body = b""
        if self.settings.body is not None:
            body = Template(self.settings.body).substitute(values).encode("utf-8")
            if not any(name.lower() == "content-type" for name in headers):
                headers["Content-Type"] = "application/json"
        return self.settings.method, url, headers, body

    async def _send(
        self,
        http: httpx.AsyncClient,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes,
    ) -> NotifyResult:
        timeout = self.settings.timeout_seconds
        try:
            async with http.stream(
                method,
                url,
                headers=dict(headers),
                content=body or None,
                timeout=timeout,
                follow_redirects=False,
            ) as response:
                status = response.status_code
                retry_after = response.headers.get("retry-after")
        except httpx.TimeoutException:
            return NotifyResult(
                delivered=False,
                retryable=True,
                detail=f"{self.origin} did not answer within {timeout:g} seconds.",
            )
        except httpx.TransportError as exc:
            # The exception's text may hold the URL, and a template's URL may hold
            # the secret: name only the kind of failure.
            return NotifyResult(
                delivered=False,
                retryable=True,
                detail=f"{self.origin} could not be reached ({type(exc).__name__}).",
            )
        return self._result(status, retry_after)

    def _result(self, status: int, retry_after: str | None) -> NotifyResult:
        answered = f"{self.origin} answered HTTP {status}"
        if 200 <= status < 300:
            return NotifyResult(delivered=True, detail=f"{answered}.")
        if 300 <= status < 400:
            return NotifyResult(
                delivered=False,
                detail=f"{answered}, a redirect, which Boardtape does not follow: set the URL "
                "to the address it redirects to.",
            )
        if status in RETRYABLE_STATUS or status >= 500:
            return NotifyResult(
                delivered=False,
                retryable=True,
                retry_after_ms=_retry_after_ms(retry_after, self.clock()),
                detail=f"{answered}.",
            )
        if status in (401, 403) and not self._sends_secret():
            return NotifyResult(
                delivered=False,
                detail=f"{answered}, and the request uses no secret: put the server's key, token "
                "or password in Secret, and write ${secret} where it belongs.",
            )
        if status in (401, 403):
            return NotifyResult(delivered=False, detail=f"{answered}: check the secret.")
        return NotifyResult(delivered=False, detail=f"{answered}: check the settings.")
