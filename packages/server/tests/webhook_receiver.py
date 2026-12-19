# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A test receiver for the webhook player's signed JSON (PLY-3).

It verifies a delivery the way the README tells a receiver to, written here
from that description and not from the player's code, so a test that passes
shows that the documented check accepts what the player sends:

1. ``Boardtape-Signature`` is ``v1=`` and the hex HMAC-SHA256, keyed with the
   secret, of ``Boardtape-Timestamp``, a ``.``, and the raw body;
2. the timestamp is within ``tolerance`` seconds of the receiver's clock;
3. the delivery id has not been accepted before (within the tolerance);
4. the body's ``id`` and ``timestamp`` are the headers'.

``Receiver`` is an ``httpx.MockTransport`` handler. ``loopback`` serves
it on ``127.0.0.1`` from a thread, for a test of the bytes on a real socket.
Nothing here reaches beyond the machine.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx


class Rejected(Exception):
    """A delivery the receiver refuses; the message says which check failed."""


@dataclass
class Receiver:
    """Verifies and records signed deliveries; answers ``status``, or 401 when it rejects one."""

    secret: str
    clock: Callable[[], float] = time.time
    tolerance: int = 300
    status: int = 204
    response_headers: dict[str, str] = field(default_factory=dict)
    accepted: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)
    seen: dict[str, int] = field(default_factory=dict)

    def verify(self, headers: Mapping[str, str], body: bytes) -> dict[str, Any]:
        """The delivery's document, if it passes every check; else ``Rejected``."""
        lowered = {name.lower(): value for name, value in headers.items()}
        try:
            timestamp = int(lowered["boardtape-timestamp"])
            delivery = lowered["boardtape-delivery"]
            signatures = lowered["boardtape-signature"]
        except (KeyError, ValueError):
            raise Rejected("missing or malformed headers") from None
        expected = hmac.new(
            self.secret.encode("utf-8"), str(timestamp).encode() + b"." + body, hashlib.sha256
        ).hexdigest()
        given = [s.strip().removeprefix("v1=") for s in signatures.split(",") if "v1=" in s]
        if not any(hmac.compare_digest(expected, g) for g in given):
            raise Rejected("bad signature")
        now = self.clock()
        if abs(now - timestamp) > self.tolerance:
            raise Rejected("stale timestamp")
        self.seen = {d: t for d, t in self.seen.items() if abs(now - t) <= self.tolerance}
        if delivery in self.seen:
            raise Rejected("replayed delivery")
        document = json.loads(body)
        if document.get("id") != delivery or document.get("timestamp") != timestamp:
            raise Rejected("the body does not match the headers")
        self.seen[delivery] = timestamp
        return document

    def receive(self, headers: Mapping[str, str], body: bytes) -> int:
        """Verify and record one delivery; the status to answer with."""
        try:
            self.accepted.append(self.verify(headers, body))
        except Rejected as exc:
            self.rejected.append(str(exc))
            return 401
        return self.status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status = self.receive(request.headers, request.read())
        return httpx.Response(status, headers=self.response_headers)


@contextmanager
def loopback(receiver: Receiver) -> Iterator[str]:
    """Serve ``receiver`` on ``127.0.0.1`` from a thread; yields its URL."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            status = receiver.receive(dict(self.headers.items()), body)
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/hooks/boardtape"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
