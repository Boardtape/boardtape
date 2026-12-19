# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The Compose smoke test's webhook receiver (PRD-0001 PLY-3); standard library only.

It runs in a container of its own on the Compose network, from the Boardtape
image, so the smoke test pulls no other image. The webhook player sends to
``http://receiver:8080/hooks/boardtape``. Each delivery is checked as the
README's *Players* section tells a receiver to, written from that description
and not from the player's code:

1. ``Boardtape-Signature`` is ``v1=`` and the hex HMAC-SHA256, keyed with the
   secret as UTF-8, of ``Boardtape-Timestamp``, a ``.``, and the raw body,
   compared in constant time;
2. the timestamp is within five minutes of this clock;
3. the delivery id has not been accepted before;
4. the body's ``id`` and ``timestamp`` are the headers'.

It answers 204 to a delivery it accepts and 401 to one it rejects.
``GET /deliveries`` answers ``{"accepted": [<document>...], "rejected":
[<reason>...]}``, which the smoke test reads through a port published on
127.0.0.1. The secret is ``SMOKE_WEBHOOK_SECRET``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SECRET = os.environ["SMOKE_WEBHOOK_SECRET"].encode("utf-8")
TOLERANCE = 300
HOOK = "/hooks/boardtape"

accepted: list[dict[str, Any]] = []
rejected: list[str] = []
seen: set[str] = set()
lock = threading.Lock()


def verify(headers: dict[str, str], body: bytes) -> dict[str, Any] | str:
    """The delivery's document, or why it is rejected."""
    lowered = {name.lower(): value for name, value in headers.items()}
    delivery = lowered.get("boardtape-delivery", "")
    stamp = lowered.get("boardtape-timestamp", "")
    signatures = lowered.get("boardtape-signature", "")
    if not delivery or not stamp.isdigit() or not signatures:
        return "missing or malformed headers"
    expected = hmac.new(SECRET, stamp.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
    given = [s.strip()[3:] for s in signatures.split(",") if s.strip().startswith("v1=")]
    if not any(hmac.compare_digest(expected, g) for g in given):
        return "bad signature"
    timestamp = int(stamp)
    if abs(time.time() - timestamp) > TOLERANCE:
        return "stale timestamp"
    if delivery in seen:
        return "replayed delivery"
    document = json.loads(body)
    if document.get("id") != delivery or document.get("timestamp") != timestamp:
        return "the body does not match the headers"
    seen.add(delivery)
    return document


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        status = 404
        if self.path == HOOK:
            with lock:
                result = verify(dict(self.headers.items()), body)
                if isinstance(result, str):
                    rejected.append(result)
                    status = 401
                else:
                    accepted.append(result)
                    status = 204
            print(f"delivery: {status} {result if isinstance(result, str) else 'accepted'}")
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        if self.path != "/deliveries":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        with lock:
            body = json.dumps({"accepted": accepted, "rejected": rejected}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        return None


if __name__ == "__main__":
    # Every interface of its own container: boardtape reaches it by service name.
    print("receiver listening on :8080", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
