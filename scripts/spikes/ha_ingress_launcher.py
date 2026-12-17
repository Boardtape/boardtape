# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Spike #19: a page on another site that opens Home Assistant, as the bookmarklet would.

    uv run python scripts/spikes/ha_ingress_launcher.py [--port 8765]

Serves http://localhost:<port>/, which is a different site from the dev VM
reached through the SSH tunnel at http://127.0.0.1:8124. The page builds
``<Home Assistant URL>#tracklist=v1.<length>.<fnv1a>.<data>`` with synthetic
data of a chosen length, and opens it the two ways ADR-0004's bookmarklet
could: a plain link, or a tab pre-opened on ``about:blank`` and pointed at the
URL after an ``await``, as ``handoff.js`` does. The test app inside Home
Assistant checks the fragment's length and checksum and reports it.

The page then shows what the opener can still see of that tab, and offers to
navigate it to ``/tabnabbed`` here, to test whether the opener link was cut.
Nothing here contacts 1001tracklists or any other outside site.
"""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Ingress spike launcher</title>
<style>body{font:14px/1.4 system-ui,sans-serif;margin:16px} label{display:block;margin:6px 0}
input[type=text]{width:40em} pre{background:#8881;padding:8px}</style>
</head><body>
<h1>Ingress spike launcher (another site)</h1>
<p>Synthetic data only. Opens Home Assistant with a <code>#tracklist=</code> fragment.</p>
<label>Home Assistant origin <input type="text" id="origin" value="http://127.0.0.1:8124"></label>
<label>Path in Home Assistant
  <input type="text" id="path" value="/app/local_boardtape_ingress_spike"></label>
<label>Payload length <select id="size">
  <option value="2000">2 000</option><option value="200000">200 000</option>
  <option value="1000000">1 000 000</option></select></label>
<p><a id="link" target="_blank" rel="opener" href="#">
  open as a link (target=_blank, rel=opener)</a></p>
<p><button id="preopen">open like the bookmarklet (pre-open, then navigate)</button>
<button id="nav">navigate the opened tab to /tabnabbed</button>
<button id="status">check the opened tab</button></p>
<pre id="out">nothing opened</pre>
<script src="/launcher.js"></script>
</body></html>
"""

SCRIPT = b"""'use strict';
let handle = null;
const out = (v) => { document.getElementById('out').textContent = JSON.stringify(v, null, 2); };
function fnv1a(text) {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, '0');
}
function payload(n) {
  const abc = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';
  let s = '', x = 12345;
  for (let i = 0; i < n; i++) {
    x = (Math.imul(x, 1103515245) + 12345) >>> 0;
    s += abc[(x >>> 16) & 63];
  }
  return `v1.${n}.${fnv1a(s)}.${s}`;
}
function target() {
  const origin = document.getElementById('origin').value.replace(/\\/$/, '');
  const path = document.getElementById('path').value;
  const n = Number(document.getElementById('size').value);
  return `${origin}${path}#tracklist=${payload(n)}`;
}
function status(label) {
  if (!handle) return out({ label, handle: null });
  let loc;
  try { loc = handle.location.href; } catch (err) { loc = `throws ${err.name}`; }
  out({ label, closed: handle.closed, location: loc, url_length: target().length });
}
const link = document.getElementById('link');
link.addEventListener('click', () => { link.href = target(); });
link.addEventListener('mousedown', () => { link.href = target(); });
document.getElementById('preopen').onclick = async () => {
  handle = window.open('about:blank', '_blank');
  if (!handle) return out('popup blocked');
  await new Promise((r) => setTimeout(r, 50));
  const url = target();
  handle.location.href = url;
  out({ opened: url.length + ' characters', closed: handle.closed });
};
document.getElementById('status').onclick = () => status('status');
document.getElementById('nav').onclick = () => {
  if (!handle) return out('nothing opened by pre-open');
  try { handle.location.href = `${location.origin}/tabnabbed`; status('navigate attempted'); }
  catch (err) { out({ navigate: `throws ${err.name}: ${err.message}` }); }
};
"""

TABNABBED = b"""<!doctype html><meta charset="utf-8"><title>tabnabbed</title>
<h1>This tab was navigated by the launcher page</h1>
<p>The opener link was not cut.</p>
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        routes = {
            "/": (PAGE, "text/html; charset=utf-8"),
            "/launcher.js": (SCRIPT, "text/javascript"),
            "/tabnabbed": (TABNABBED, "text/html; charset=utf-8"),
        }
        path = self.path.split("?")[0]
        if path not in routes:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        body, kind = routes[path]
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"launcher on http://localhost:{args.port}/")
    server.serve_forever()


if __name__ == "__main__":
    main()
