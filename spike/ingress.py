# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""python ingress.py <port> <upstream>: a stand-in for Home Assistant's Ingress.

Two hops that pass an answer on as Core 2026.12.2 and Supervisor 2026.12.4 do:
read whole below 4 194 000 bytes, else streamed without a Content-Length. And a
page that frames the trial page, as Home Assistant's does.
"""

import json
import os
import sys

import aiohttp
from aiohttp import web

PORT, UPSTREAM = int(sys.argv[1]), sys.argv[2]
PREFIX = "/api/hassio_ingress/Synthetic_Token-0123"
# With STATE set, the harness's own session is added, for a browser no script can sign in.
COOKIE = json.load(open(os.environ["STATE"]))["cookie"] if "STATE" in os.environ else None
DROP = {"transfer-encoding", "content-length", "content-type", "content-encoding"}
PARENT = f"""<!doctype html><meta name="viewport" content="width=device-width"><title>Stand-in</title>
<iframe id="app" style="width:100%;height:500px" src="{PREFIX}/api/v1/trial/page.html"></iframe>"""


async def hop(request: web.Request, url: str, last: bool) -> web.StreamResponse:
    headers = {k: v for k, v in request.headers.items() if k.lower() not in {"content-length", "host", "accept-encoding"}}
    if last and COOKIE:
        headers["Cookie"] = COOKIE
    async with request.app["session"].get(
        url, headers=headers, params=request.query, timeout=aiohttp.ClientTimeout(total=None), allow_redirects=False
    ) as result:
        out = {k: v for k, v in result.headers.items() if k.lower() not in DROP}
        out["X-Frame-Options"] = "SAMEORIGIN"
        out["Content-Security-Policy"] = out.get("Content-Security-Policy", "").replace("frame-ancestors 'none'", "frame-ancestors 'self'")
        kind = result.headers.get("Content-Type", "application/octet-stream").partition(";")[0]
        if int(result.headers.get("Content-Length", 1 << 40)) <= 4_194_000:
            return web.Response(headers=out, status=result.status, content_type=kind, body=await result.read())
        response = web.StreamResponse(status=result.status, headers=out)
        response.content_type = kind
        try:
            await response.prepare(request)
            async for data, _ in result.content.iter_chunks():
                await response.write(data)
        except (aiohttp.ClientError, ConnectionError):
            pass
        return response


async def core(request: web.Request) -> web.StreamResponse:
    return await hop(request, f"http://127.0.0.1:{PORT}/ingress/" + request.match_info["path"], False)


async def supervisor(request: web.Request) -> web.StreamResponse:
    return await hop(request, f"{UPSTREAM}/" + request.match_info["path"], True)


async def parent(request: web.Request) -> web.Response:
    return web.Response(text=PARENT.replace("page.html", "page.html?" + request.query_string), content_type="text/html")


async def start(app: web.Application) -> None:
    app["session"] = aiohttp.ClientSession(auto_decompress=False, connector=aiohttp.TCPConnector(limit=0))


app = web.Application()
app.on_startup.append(start)
app.router.add_get("/", parent)
app.router.add_get(PREFIX + "/{path:.*}", core)
app.router.add_get("/ingress/{path:.*}", supervisor)
web.run_app(app, host="127.0.0.1", port=PORT, print=None)
