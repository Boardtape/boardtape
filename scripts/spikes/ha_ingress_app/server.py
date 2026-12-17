# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Spike #19: a minimal Home Assistant app that records what Ingress delivers.

Not Boardtape. A disposable test app for work package 0.8 of the Phase 1 plan,
installed on the dev VM as a local app (see ``config.yaml`` beside this file).
Standard library only, so the image needs nothing but Python.

It serves, on port 8099, behind Home Assistant's Ingress proxy:

    /                  the test page (any unknown path serves it too, so links
                       between "screens" and reloads can be tried)
    /app.js, /app.css  the test page's script and style
    /frame-check       a tiny page that tells its parent it loaded; the test
                       page frames it with each set of response headers
    /events            a server-sent event stream (?interval=S&pad=N&count=N)
    /probe             echoes the request as JSON (GET or POST)
    /cookie            sets one cookie per Path variant
    /redirect          a 302 to a relative, root-absolute or prefixed target
    /log               the last requests, as the app recorded them

Every response but /frame-check carries the response headers chosen by
``?headers=`` (``self`` by default; see HEADER_VARIANTS). The app records each
request: path, query, headers and the peer address. It does not reject a peer
that is not Home Assistant's proxy, so that a forged request can be observed;
a real app must (HA-9). Cookie values and any Authorization header are never
recorded or printed, only their names and lengths.
"""

from __future__ import annotations

import collections
import json
import os
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

PORT = int(os.environ.get("SPIKE_PORT", "8099"))
HERE = Path(__file__).resolve().parent
#: The only address Ingress requests come from, per Home Assistant's app docs.
SUPERVISOR_PROXY = "172.30.32.2"

#: Boardtape's response headers today (packages/server/src/boardtape/api/security.py),
#: and the variants the spike compares them with.
_CSP = "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'"
HEADER_VARIANTS: dict[str, dict[str, str]] = {
    "boardtape": {
        "Content-Security-Policy": f"{_CSP}; frame-ancestors 'none'",
        "Cross-Origin-Opener-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
    },
    "self": {
        "Content-Security-Policy": f"{_CSP}; frame-ancestors 'self'",
        "Cross-Origin-Opener-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    },
    "sameorigin": {
        "Content-Security-Policy": f"{_CSP}; frame-ancestors 'self'",
        "X-Frame-Options": "SAMEORIGIN",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    },
    "none": {"X-Content-Type-Options": "nosniff"},
}
DEFAULT_VARIANT = "self"

REDACTED_HEADERS = {"cookie", "authorization", "x-supervisor-token", "x-hassio-key"}
LOG: collections.deque[dict[str, object]] = collections.deque(maxlen=200)
LOG_LOCK = threading.Lock()
STREAMS: dict[int, dict[str, object]] = {}


def redact_headers(headers: list[tuple[str, str]]) -> list[list[str]]:
    """Header pairs in arrival order, with secret values replaced by their shape."""
    out = []
    for name, value in headers:
        if name.lower() == "cookie":
            parts = [p.strip() for p in value.split(";") if p.strip()]
            shown = "; ".join(
                f"{p.partition('=')[0]}=<{len(p.partition('=')[2])} chars>" for p in parts
            )
            out.append([name, shown])
        elif name.lower() in REDACTED_HEADERS:
            out.append([name, f"<redacted, {len(value)} chars>"])
        else:
            out.append([name, value])
    return out


def ingress_prefix(headers: dict[str, str]) -> str:
    """X-Ingress-Path, or empty when the request did not come through Ingress."""
    value = headers.get("x-ingress-path", "")
    # Only a plain absolute path is used to build URLs; anything else is shown, not used.
    if value.startswith("/") and all(c.isalnum() or c in "/_-" for c in value):
        return value.rstrip("/")
    return ""


class Handler(BaseHTTPRequestHandler):
    server_version = "boardtape-ingress-spike/0.1"
    protocol_version = "HTTP/1.0"

    # The standard library's own access log would print the raw request line only;
    # record() prints a redacted JSON line instead.
    def log_message(self, format: str, *args: object) -> None:
        return

    def record(self, body_length: int | None = None, **extra: object) -> dict[str, object]:
        split = urlsplit(self.path)
        entry: dict[str, object] = {
            "at": round(time.time(), 3),
            "method": self.command,
            "path": split.path,
            "query": split.query,
            "peer": self.client_address[0],
            "from_supervisor": self.client_address[0] == SUPERVISOR_PROXY,
            "headers": redact_headers(list(self.headers.items())),
        }
        if body_length is not None:
            entry["body_length"] = body_length
        entry.update(extra)
        with LOG_LOCK:
            LOG.append(entry)
        print(json.dumps(entry), flush=True)
        return entry

    @property
    def lower_headers(self) -> dict[str, str]:
        return {k.lower(): v for k, v in self.headers.items()}

    def variant(self) -> str:
        query = parse_qs(urlsplit(self.path).query)
        name = query.get("headers", [DEFAULT_VARIANT])[0]
        return name if name in HEADER_VARIANTS else DEFAULT_VARIANT

    def send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra: list[tuple[str, str]] | None = None,
        variant: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in HEADER_VARIANTS[variant or self.variant()].items():
            self.send_header(name, value)
        for name, value in extra or []:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status: int, data: object, extra: list[tuple[str, str]] | None = None):
        body = json.dumps(data, indent=2).encode()
        self.send(status, body, "application/json", extra)

    # --- routes -------------------------------------------------------------

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/app.js":
            self.record()
            self.send(HTTPStatus.OK, (HERE / "app.js").read_bytes(), "text/javascript")
        elif path == "/app.css":
            self.record()
            self.send(HTTPStatus.OK, (HERE / "app.css").read_bytes(), "text/css")
        elif path == "/frame-check.js":
            self.record()
            self.send(HTTPStatus.OK, (HERE / "frame-check.js").read_bytes(), "text/javascript")
        elif path == "/frame-check":
            self.frame_check()
        elif path == "/events":
            self.events()
        elif path == "/probe":
            self.send_json(HTTPStatus.OK, self.record())
        elif path == "/cookie":
            self.cookie()
        elif path == "/redirect":
            self.redirect()
        elif path == "/log":
            self.record()
            with LOG_LOCK:
                entries = list(LOG)
            self.send_json(HTTPStatus.OK, {"streams": list(STREAMS.values()), "requests": entries})
        elif path == "/favicon.ico":
            self.record()
            self.send(HTTPStatus.NOT_FOUND, b"", "text/plain")
        else:
            self.page()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(min(length, 1_048_576)) if length else b""
        entry = self.record(body_length=len(body))
        if urlsplit(self.path).path == "/probe":
            self.send_json(HTTPStatus.OK, entry)
        else:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def page(self) -> None:
        entry = self.record()
        prefix = ingress_prefix(self.lower_headers)
        initial = json.dumps(entry).replace("<", "\\u003c")
        variant = self.variant()
        body = PAGE.format(
            prefix=prefix,
            prefix_attr=quote(prefix, safe="/_-"),
            variant=variant,
            initial=initial,
        ).encode()
        self.send(HTTPStatus.OK, body, "text/html; charset=utf-8", variant=variant)

    def frame_check(self) -> None:
        self.record()
        prefix = quote(ingress_prefix(self.lower_headers), safe="/_-")
        variant = self.variant()
        body = (
            "<!doctype html><meta charset=utf-8><title>frame check</title>"
            f'<script src="{prefix}/frame-check.js" data-variant="{variant}"></script>'
            f"<p>frame-check {variant}</p>"
        ).encode()
        self.send(HTTPStatus.OK, body, "text/html; charset=utf-8", variant=variant)

    def cookie(self) -> None:
        self.record()
        prefix = ingress_prefix(self.lower_headers)
        stamp = str(int(time.time()))
        cookies = [
            f"spike_root={stamp}; Path=/; SameSite=Lax; HttpOnly",
            f"spike_prefix={stamp}; Path={prefix}/; SameSite=Lax; HttpOnly",
            f"spike_default={stamp}; SameSite=Lax; HttpOnly",
            f"spike_strict={stamp}; Path={prefix}/; SameSite=Strict; HttpOnly",
            f"spike_js_visible={stamp}; Path=/; SameSite=Lax",
        ]
        self.send_json(
            HTTPStatus.OK,
            {"set": [c.split(";")[0].split("=")[0] for c in cookies], "set_cookie": cookies},
            extra=[("Set-Cookie", c) for c in cookies],
        )

    def redirect(self) -> None:
        self.record()
        prefix = ingress_prefix(self.lower_headers)
        to = parse_qs(urlsplit(self.path).query).get("to", ["relative"])[0]
        location = {
            "relative": "screen/redirected",
            "root": "/screen/redirected",
            "prefixed": f"{prefix}/screen/redirected",
        }.get(to, "screen/redirected")
        self.send(HTTPStatus.FOUND, b"", "text/plain", extra=[("Location", location)])

    def events(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        interval = min(max(float(query.get("interval", ["1"])[0]), 0.05), 600.0)
        pad = min(int(query.get("pad", ["0"])[0]), 65_536)
        count = int(query.get("count", ["0"])[0])
        stream_id = threading.get_ident()
        opened = time.time()
        state: dict[str, object] = {
            "id": stream_id,
            "opened": round(opened, 3),
            "interval": interval,
            "sent": 0,
            "closed": None,
            "close_reason": None,
        }
        STREAMS[stream_id] = state
        self.record(stream=stream_id, interval=interval, pad=pad)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        for name, value in HEADER_VARIANTS[self.variant()].items():
            self.send_header(name, value)
        self.end_headers()
        seq = 0
        reason = "count reached"
        try:
            self.wfile.write(b"retry: 2000\n\n")
            while count <= 0 or seq < count:
                seq += 1
                data = {"seq": seq, "t": round(time.time() * 1000), "pad": "x" * pad}
                self.wfile.write(f"id: {seq}\nevent: tick\ndata: {json.dumps(data)}\n\n".encode())
                self.wfile.flush()
                state["sent"] = seq
                time.sleep(interval)
        except (BrokenPipeError, ConnectionResetError, OSError) as err:
            reason = type(err).__name__
        state["closed"] = round(time.time(), 3)
        state["close_reason"] = reason
        print(
            json.dumps(
                {
                    "stream_closed": stream_id,
                    "after_s": round(time.time() - opened, 1),
                    "sent": seq,
                    "reason": reason,
                }
            ),
            flush=True,
        )


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Boardtape Ingress spike</title>
<script src="{prefix_attr}/app.js" data-prefix="{prefix_attr}" data-variant="{variant}"></script>
<link rel="stylesheet" href="{prefix_attr}/app.css">
</head>
<body>
<h1>Boardtape Ingress spike</h1>
<p>Not Boardtape. A disposable test app for issue #19. Headers variant: <b>{variant}</b>.</p>
<h2>Screens</h2>
<p>
  <a id="link-relative" href="screen/b">relative screen/b</a> |
  <a id="link-root" href="/screen/b">root-absolute /screen/b</a> |
  <a id="link-prefixed" href="{prefix_attr}/screen/b">prefixed screen/b</a> |
  <button id="push">pushState to screen/c, tell Home Assistant</button>
</p>
<h2>Fragment hand-off</h2><pre id="handoff">reading...</pre>
<h2>Environment</h2><pre id="env">reading...</pre>
<h2>Event stream</h2>
<p><button id="sse-start">start (1 s)</button><button id="sse-slow">start (45 s)</button>
<button id="sse-stop">stop</button></p>
<pre id="sse">not started</pre>
<h2>Requests</h2>
<p><button id="post">POST JSON</button><button id="get">GET probe</button>
<button id="cookie">set cookies</button><button id="redirects">follow redirects</button>
<button id="frames">frame checks</button><button id="cut">cut top.opener</button>
<button id="props">subscribe to Home Assistant properties</button></p>
<pre id="out"></pre>
<h2>This request, as the app received it</h2>
<pre id="initial"></pre>
<script type="application/json" id="initial-data">{initial}</script>
</body>
</html>
"""


def main() -> None:
    print(f"boardtape ingress spike listening on :{PORT}", flush=True)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
