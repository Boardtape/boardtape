# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``moves.whole``: a move that a cancelled job has begun runs to its end.

The worker cancels a stopping handler on every tick until it ends
(``Worker._watch``), so these tests cancel more than once.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from boardtape.pipeline.moves import whole


async def cancel_repeatedly(task: asyncio.Task[None], times: int = 3) -> None:
    """Cancel ``task`` as the worker does, letting it take each cancel in turn."""
    for _ in range(times):
        task.cancel()
        for _ in range(5):
            await asyncio.sleep(0)
        assert not task.done()


async def test_every_cancel_is_waited_out():
    go = asyncio.Event()
    done: list[str] = []

    async def move() -> None:
        await go.wait()
        done.append("moved")

    task = asyncio.create_task(whole(move()))
    await asyncio.sleep(0)
    await cancel_repeatedly(task)
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert done == ["moved"]


async def test_a_move_that_fails_while_the_job_stops_is_logged(caplog: pytest.LogCaptureFixture):
    go = asyncio.Event()

    async def move() -> None:
        await go.wait()
        raise ConnectionError("synthetic: the library went away")

    task = asyncio.create_task(whole(move()))
    await asyncio.sleep(0)
    await cancel_repeatedly(task)
    go.set()
    with caplog.at_level(logging.WARNING), pytest.raises(asyncio.CancelledError):
        await task
    (record,) = [r for r in caplog.records if r.name == "boardtape.pipeline.moves"]
    assert record.exc_info is not None and record.exc_info[0] is ConnectionError


async def test_without_a_cancel_the_result_and_the_error_come_through():
    async def move() -> str:
        return "moved"

    async def fail() -> None:
        raise ConnectionError("synthetic: the library went away")

    assert await whole(move()) == "moved"
    with pytest.raises(ConnectionError):
        await whole(fail())
