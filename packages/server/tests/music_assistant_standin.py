# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A stand-in Music Assistant server that answers from a recorded exchange.

``fixtures/music_assistant/exchange-2.10.16.jsonl`` holds three sessions with
Music Assistant 2.10.16, one message a line, in the spike client's transcript
format (``{"session", "dir", "msg"}``): a delivery (``delivery``), a listing of
library sources (``sources``) and a refused token (``wrong-token``). Their
shapes are those the Music Assistant spike recorded and its report quotes;
every identifier, name and address in them is synthetic, and the token is
``<redacted>`` (the right one) or ``<redacted-wrong>``.

:class:`StandIn` answers a command with the replies recorded after it, under
the client's own message id. It answers three commands from its own state rather
than the recording, as Music Assistant does: ``providers``, from
:attr:`StandIn.providers`; ``music/sync``, which starts nothing for a
source it does not have or that is not available; and ``tasks/get``, from
:attr:`StandIn.scans`. A command the recording does not hold is answered
with error 999 and kept in :attr:`StandIn.unrecorded`.

``tasks/get`` is not in the recording. Its answers, and a ``music/sync`` that is
answered as usual but scans nothing while the source's only scanning task runs,
follow Music Assistant 2.10.16's source and what 2.11.2 did.

The same stand-in serves an in-memory connection (:meth:`StandIn.connect`,
which a player takes as its ``connect``) or a real WebSocket server on
``127.0.0.1`` (:func:`loopback`). Nothing reaches beyond the machine.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed, ConnectionClosedError
from websockets.http11 import Request, Response

EXCHANGE = Path(__file__).parent / "fixtures" / "music_assistant" / "exchange-2.10.16.jsonl"
RIGHT, WRONG = "<redacted>", "<redacted-wrong>"

type Message = dict[str, Any]


def read_exchange(path: Path = EXCHANGE) -> list[Message]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


def sent_in(session: str, path: Path = EXCHANGE) -> list[Message]:
    """What the client sent in ``session``, each without its message id."""
    return [
        {k: v for k, v in line["msg"].items() if k != "message_id"}
        for line in read_exchange(path)
        if line["session"] == session and line["dir"] == "send"
    ]


def _key(command: str, args: object) -> str:
    return json.dumps([command, args], sort_keys=True, ensure_ascii=False)


class StandIn:
    """Music Assistant, as far as a player needs it, answering from the recording."""

    def __init__(self, token: str, path: Path = EXCHANGE) -> None:
        self.token = token
        lines = read_exchange(path)
        self.server_info: Message = dict(lines[0]["msg"])
        self.replies: dict[str, list[Message]] = {}
        current: str | None = None
        for line in lines:
            if line["dir"] == "send":
                current = _key(line["msg"]["command"], line["msg"].get("args", {}))
                if current in self.replies:  # recorded in an earlier session: keep the first
                    current = None
                else:
                    self.replies[current] = []
            elif current is not None and "server_id" not in line["msg"]:
                self.replies[current].append(line["msg"])
            if line["dir"] == "recv" and "server_id" in line["msg"]:
                current = None
        recorded = self.replies[_key("providers", {"provider_type": "music"})]
        #: The sources it has; a test may change them.
        self.providers: list[Message] = [dict(p) for p in recorded[-1]["result"]]
        #: The source's scanning tasks: each one's id, and how many more times
        #: ``tasks/get`` says that it is running; 0 for one that is not.
        self.scans: dict[str, int] = {}
        #: How many times ``music/sync`` started a scan, rather than being dropped.
        self.rescans = 0
        #: Every message it received, the token replaced as in the recording.
        self.received: list[Message] = []
        #: Commands it had no recording for.
        self.unrecorded: list[Message] = []
        #: The URL of each connection opened to it.
        self.urls: list[str] = []
        #: A command to answer with this error instead: ``{command: (code, details)}``.
        self.errors: dict[str, tuple[int, str]] = {}
        #: Refuse every connection, as a server that is down.
        self.down = False
        #: Never answer: accept the connection, then say nothing.
        self.silent = False
        #: Close the connection when this command arrives, without answering.
        self.close_on: str | None = None
        #: Send list results in two parts, the first with ``"partial": true``.
        self.partial = False

    # ------------------------------------------------------------ answers

    def opened(self) -> list[Message]:
        return [] if self.silent else [dict(self.server_info)]

    def answer(self, message: Message) -> list[Message]:
        """The messages to send back for ``message``; raises ``ConnectionClosedError`` to close."""
        args = message.get("args") or {}
        command = message.get("command")
        if command == "auth":
            token = args.get("token")
            args = {**args, "token": RIGHT if token == self.token else WRONG}
        self.received.append({**message, "args": args})
        if self.silent:
            return []
        if command == self.close_on:
            raise ConnectionClosedError(None, None)
        message_id = message.get("message_id")
        if command in self.errors:
            code, details = self.errors[command]
            return [{"message_id": message_id, "error_code": code, "details": details}]
        if command == "providers":
            return self._result(message_id, [dict(p) for p in self.providers])
        if command == "tasks/get":
            return [self._task(message_id, str(args.get("task_id")))]
        recorded = self.replies.get(_key(str(command), args))
        if command == "music/sync":
            wanted = set(args.get("providers") or [])
            working = {p["instance_id"] for p in self.providers if p.get("available", True)}
            if not wanted & working:
                # Music Assistant skips a source it does not have, or has not loaded.
                return self._result(message_id, [])
            # Only one scan runs at a time, so of two tasks one is still to come.
            if len(self.scans) != 1 or not any(self.scans.values()):
                self.rescans += 1
        if recorded is None:
            self.unrecorded.append(message)
            return [
                {"message_id": message_id, "error_code": 999, "details": "not in the recording"}
            ]
        replies: list[Message] = []
        for reply in recorded:
            if "event" in reply:
                replies.append(dict(reply))
            elif "result" in reply:
                replies += self._result(message_id, reply["result"])
            else:
                replies.append({**reply, "message_id": message_id})
        return replies

    def _task(self, message_id: object, task_id: str) -> Message:
        """The answer to ``tasks/get``; a scan that runs is one look nearer its end."""
        if task_id not in self.scans:
            return {
                "message_id": message_id,
                "error_code": 3,
                "details": f"Task {task_id} not found",
            }
        left = self.scans[task_id]
        self.scans[task_id] = max(0, left - 1)
        status = "running" if left else "success"
        return {"message_id": message_id, "result": {"id": task_id, "status": status, "logs": []}}

    def _result(self, message_id: object, result: Any) -> list[Message]:
        if self.partial and isinstance(result, list) and len(result) > 1:
            half = len(result) // 2
            return [
                {"message_id": message_id, "result": result[:half], "partial": True},
                {"message_id": message_id, "result": result[half:]},
            ]
        return [{"message_id": message_id, "result": result}]

    def commands(self) -> list[str]:
        return [str(m.get("command")) for m in self.received]

    # ------------------------------------------------------------ in memory

    @asynccontextmanager
    async def connect(self, url: str, open_timeout: float) -> AsyncIterator[_Connection]:
        """A connection to the stand-in, as ``open_connection`` would open one."""
        self.urls.append(url)
        if self.down:
            raise ConnectionRefusedError(111, "Connection refused")
        yield _Connection(self)


class _Connection:
    def __init__(self, stand_in: StandIn) -> None:
        self.stand_in = stand_in
        self.inbox: asyncio.Queue[str | ConnectionClosed] = asyncio.Queue()
        for message in stand_in.opened():
            self.inbox.put_nowait(json.dumps(message))

    async def send(self, message: str, /) -> None:
        try:
            replies = self.stand_in.answer(json.loads(message))
        except ConnectionClosed as closed:
            self.inbox.put_nowait(closed)
            return
        for reply in replies:
            self.inbox.put_nowait(json.dumps(reply, ensure_ascii=False))

    async def recv(self) -> str:
        item = await self.inbox.get()
        if isinstance(item, ConnectionClosed):
            raise item
        return item


# ------------------------------------------------------------ on the loopback


@asynccontextmanager
async def loopback(stand_in: StandIn) -> AsyncIterator[str]:
    """A real WebSocket server on ``127.0.0.1``, at ``/ws``; yields its ``http://`` address."""

    def only_ws(connection: ServerConnection, request: Request) -> Response | None:
        if request.path != "/ws":
            return connection.respond(404, "Not Found\n")
        return None

    async def handler(connection: ServerConnection) -> None:
        for message in stand_in.opened():
            await connection.send(json.dumps(message))
        try:
            async for raw in connection:
                try:
                    replies = stand_in.answer(json.loads(raw))
                except ConnectionClosed:
                    return
                for reply in replies:
                    await connection.send(json.dumps(reply, ensure_ascii=False))
        except ConnectionClosed:
            return

    async with serve(handler, "127.0.0.1", 0, process_request=only_ws) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield f"http://127.0.0.1:{port}"
