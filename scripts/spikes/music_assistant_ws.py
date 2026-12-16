# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Phase 0 spike: Music Assistant's WebSocket API (ADR-0001, issue #14).

A small client for the questions in ADR-0001's Music Assistant spike: what the
server says about itself, how a client authenticates, which provider instances
it lists, and how a `music/sync` scoped to one instance behaves.

    uv run python scripts/spikes/music_assistant_ws.py [--url URL] COMMAND ...

Commands:

    info                       server info and the authenticated user
    call COMMAND [JSON_ARGS]   any API command; prints the result as JSON
    providers                  provider instances, with the fields a picker needs
    find TEXT                  library tracks, albums and audiobooks matching TEXT
    sync PROVIDER --expect TEXT [--absent TEXT] [--media-type T]
                               send a scoped music/sync, time its reply, then
                               poll the library until TEXT appears

The token is read from the file named by `BOARDTAPE_SPIKE_MA_TOKEN_FILE`
(default `~/.config/boardtape-spike/music-assistant-token`), never from the
command line, and is never printed or logged. Every message sent and received
is appended to a JSON Lines transcript (`--log`, default
`music-assistant-transcript.jsonl` in the current directory) with the auth
message's token replaced by `<redacted>`. Keep the transcript out of the
repository; the spike report quotes from it.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from websockets.asyncio.client import ClientConnection, connect

DEFAULT_URL = "ws://127.0.0.1:18095/ws"
DEFAULT_TOKEN_FILE = "~/.config/boardtape-spike/music-assistant-token"
REDACTED = "<redacted>"


class ApiError(RuntimeError):
    pass


class Client:
    def __init__(self, ws: ClientConnection, log: Path) -> None:
        self.ws = ws
        self.log = log
        self.ids = itertools.count(1)
        self.events: list[tuple[float, str, Any]] = []
        self.t0 = time.monotonic()

    def _write(self, direction: str, message: object) -> None:
        with self.log.open("a", encoding="utf-8") as fh:
            entry = {"t": round(time.monotonic() - self.t0, 3), "dir": direction, "msg": message}
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    async def receive(self) -> dict[str, Any]:
        raw = await self.ws.recv()
        message = json.loads(raw)
        self._write("recv", message)
        if "event" in message:
            self.events.append((time.monotonic() - self.t0, message["event"], message.get("data")))
        return message

    async def call(
        self, command: str, args: dict[str, Any] | None = None, *, secret: bool = False
    ) -> Any:
        message_id = str(next(self.ids))
        message = {"message_id": message_id, "command": command, "args": args or {}}
        logged = (
            {**message, "args": dict.fromkeys(message["args"], REDACTED)} if secret else message
        )
        self._write("send", logged)
        await self.ws.send(json.dumps(message))
        parts: list[Any] = []
        while True:
            reply = await self.receive()
            if reply.get("message_id") != message_id:
                continue
            if "error_code" in reply:
                raise ApiError(f"{command}: {reply.get('error_code')} {reply.get('details')}")
            if reply.get("partial"):
                parts.extend(reply.get("result") or [])
                continue
            result = reply.get("result")
            return parts + result if parts and isinstance(result, list) else result


def read_token() -> str:
    path = Path(os.environ.get("BOARDTAPE_SPIKE_MA_TOKEN_FILE", DEFAULT_TOKEN_FILE)).expanduser()
    token = path.read_text(encoding="utf-8").strip()
    if not token:
        raise SystemExit(f"{path} is empty")
    return token


async def open_client(url: str, log: Path) -> tuple[Client, dict[str, Any], Any]:
    ws = await connect(url, max_size=None)
    client = Client(ws, log)
    server_info = await client.receive()  # sent unprompted on connect
    auth = await client.call("auth", {"token": read_token()}, secret=True)
    return client, server_info, auth


def dump(value: object) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True))


async def search_library(client: Client, text: str) -> list[dict[str, Any]]:
    """Library tracks, albums, audiobooks and artists whose name contains ``text``.

    Reads `music/<type>/library_items`, not `music/search`: the server caches
    search results, so a search repeated while a sync runs keeps returning
    what it found the first time.
    """
    wanted = text.casefold()
    hits = []
    for kind in ("tracks", "albums", "audiobooks", "artists"):
        result = await client.call(f"music/{kind}/library_items", {"search": text, "limit": 100})
        items = result.get("items", []) if isinstance(result, dict) else result or []
        for item in items:
            if wanted in str(item.get("name", "")).casefold():
                mappings = item.get("provider_mappings", [])
                hits.append(
                    {
                        "kind": kind,
                        "item_id": item.get("item_id"),
                        "name": item.get("name"),
                        "provider_mappings": [m.get("provider_instance") for m in mappings],
                    }
                )
    return hits


async def cmd_info(client: Client, server_info: dict[str, Any], auth: Any) -> None:
    dump({"server_info": server_info, "auth": auth})


async def cmd_providers(client: Client) -> None:
    providers = await client.call("providers")
    keys = sorted({k for p in providers for k in p})
    rows = [
        {
            k: p.get(k)
            for k in (
                "instance_id",
                "domain",
                "name",
                "instance_name",
                "type",
                "available",
                "is_streaming_provider",
            )
        }
        for p in providers
    ]
    dump({"fields": keys, "providers": rows})


async def cmd_sync(client: Client, args: argparse.Namespace) -> int:
    before = await search_library(client, args.expect)
    absent_before = {text: await search_library(client, text) for text in args.absent}
    sync_args: dict[str, Any] = {"providers": [args.provider]}
    if args.media_type:
        sync_args["media_types"] = args.media_type
    sent = time.monotonic()
    reply = await client.call("music/sync", sync_args)
    replied = time.monotonic() - sent
    found_after: float | None = None
    deadline = sent + args.timeout
    hits: list[dict[str, Any]] = []

    # Only items this provider instance holds count, so the same names in
    # another library folder neither satisfy the wait nor block it.
    def ours(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [h for h in items if args.provider in h["provider_mappings"]]

    before = ours(before)
    while time.monotonic() < deadline:
        hits = ours(await search_library(client, args.expect))
        if hits and not before:
            found_after = time.monotonic() - sent
            break
        await asyncio.sleep(args.interval)
    # Let the sync finish, then check what it must not have touched.
    await asyncio.sleep(args.settle)
    absent_after = {text: await search_library(client, text) for text in args.absent}
    since = sent - client.t0
    event_names = sorted({name for t, name, _ in client.events if t >= since})
    completed = [
        t - since for t, name, _ in client.events if t >= since and name == "music_sync_completed"
    ]
    # The last log lines of every sync task the events reported, by task id.
    task_logs: dict[str, list[str]] = {}
    for t, name, data in client.events:
        if t >= since and name == "tasks_updated":
            for task in data or []:
                if str(task.get("id", "")).startswith("music_sync_"):
                    task_logs[task["id"]] = task.get("logs") or []
    summary = {
        "provider": args.provider,
        "sync_args": sync_args,
        "sync_reply_s": round(replied, 3),
        "sync_reply": [
            {k: task.get(k) for k in ("id", "name", "status", "schedule")} for task in reply or []
        ],
        "sync_completed_event_s": [round(t, 3) for t in completed],
        "expected": args.expect,
        "present_before": before,
        "found_after_s": None if found_after is None else round(found_after, 3),
        "hits": hits,
        "absent_before": absent_before,
        "absent_after": absent_after,
        "events_seen": event_names,
        "sync_task_logs": task_logs,
    }
    dump(summary)
    scoped_ok = all(not v for v in absent_after.values())
    return 0 if found_after is not None and scoped_ok else 1


async def run(args: argparse.Namespace) -> int:
    client, server_info, auth = await open_client(args.url, args.log)
    try:
        if args.command == "info":
            await cmd_info(client, server_info, auth)
        elif args.command == "call":
            dump(await client.call(args.api_command, json.loads(args.json_args)))
        elif args.command == "providers":
            await cmd_providers(client)
        elif args.command == "find":
            dump(await search_library(client, args.text))
        elif args.command == "sync":
            return await cmd_sync(client, args)
        return 0
    finally:
        await client.ws.close()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--log", type=Path, default=Path("music-assistant-transcript.jsonl"))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("info")
    sub.add_parser("providers")
    call = sub.add_parser("call")
    call.add_argument("api_command")
    call.add_argument("json_args", nargs="?", default="{}")
    find = sub.add_parser("find")
    find.add_argument("text")
    sync = sub.add_parser("sync")
    sync.add_argument("provider")
    sync.add_argument("--expect", required=True)
    sync.add_argument("--absent", action="append", default=[])
    sync.add_argument("--media-type", action="append", default=[])
    sync.add_argument("--timeout", type=float, default=300)
    sync.add_argument("--interval", type=float, default=0.25)
    sync.add_argument("--settle", type=float, default=10)
    try:
        return asyncio.run(run(parser.parse_args(argv)))
    except ApiError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
