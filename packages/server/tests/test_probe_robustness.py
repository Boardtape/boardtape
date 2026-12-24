# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""ffprobe: every failure is a one-line ProbeError, and nothing it spawns outlives it."""

import contextlib
import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from boardtape.media.probe import Chapter, ProbeError, describe_exit, killed_by_system, probe


def fake_tool(tmp_path: Path, script: str, name: str = "ffprobe") -> Path:
    tool = tmp_path / name
    tool.write_text("#!/bin/sh\n" + script)
    tool.chmod(0o755)
    return tool


def wait_for_pid(pidfile: Path, timeout: float = 30.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with contextlib.suppress(FileNotFoundError, ValueError):
            return int(pidfile.read_text().strip())
        time.sleep(0.02)
    raise AssertionError("the fake tool never started its child")


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def assert_dies(pid: int, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    try:
        while is_alive(pid):
            assert time.monotonic() < deadline, f"process {pid} outlived the tool's timeout"
            time.sleep(0.02)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)  # never leak a sleeper, even when failing


def wrapper_with_a_grandchild(tmp_path: Path, name: str = "ffprobe") -> tuple[Path, Path]:
    """A wrapper script whose real work (a long sleep) runs in a grandchild."""
    pidfile = tmp_path / f"{name}.grandchild.pid"
    script = f"sleep 60 &\necho $! > '{pidfile}'\nwait\n"
    return fake_tool(tmp_path, script, name), pidfile


# ---- process groups ------------------------------------------------------------------


def test_a_timeout_kills_the_tools_grandchildren(tmp_path, monkeypatch):
    # A generous timeout and deadlines: under a loaded run the wrapper must get to
    # start its grandchild before it is killed, and the kill takes time to land.
    tool, pidfile = wrapper_with_a_grandchild(tmp_path)
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(tool))
    with pytest.raises(ProbeError, match=r"^ffprobe timed out after 3s on 'x\.m4a'$"):
        probe(tmp_path / "x.m4a", timeout=3)
    assert_dies(wait_for_pid(pidfile))


def test_an_interrupt_while_waiting_kills_the_tools_grandchildren(tmp_path, monkeypatch):
    tool, pidfile = wrapper_with_a_grandchild(tmp_path)
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(tool))
    real = subprocess.Popen.communicate
    interrupted: list[int] = []

    def communicate(self, input=None, timeout=None):
        if not interrupted:
            interrupted.append(wait_for_pid(pidfile))
            raise KeyboardInterrupt
        return real(self, input, timeout)

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
    with pytest.raises(KeyboardInterrupt):
        probe(tmp_path / "x.m4a", timeout=30)
    assert_dies(interrupted[0])


# ---- the tool itself -----------------------------------------------------------------


def test_a_missing_ffprobe_names_the_override(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(tmp_path / "nonexistent"))
    with pytest.raises(ProbeError, match=r"not found on PATH; set tools\.ffprobe") as err:
        probe(tmp_path / "x.m4a")
    assert "\n" not in str(err.value)


def test_a_non_executable_ffprobe_is_a_probe_error(tmp_path, monkeypatch):
    tool = fake_tool(tmp_path, "exit 0\n")
    tool.chmod(0o644)
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(tool))
    with pytest.raises(ProbeError, match=r"is not executable; set tools\.ffprobe"):
        probe(tmp_path / "x.m4a")


def test_a_directory_as_ffprobe_is_a_probe_error(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(tmp_path))
    with pytest.raises(ProbeError, match="BOARDTAPE__TOOLS__FFPROBE"):
        probe(tmp_path / "x.m4a")


def test_a_silent_failure_still_says_how_it_failed(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(fake_tool(tmp_path, "exit 3\n")))
    with pytest.raises(ProbeError) as err:
        probe(tmp_path / "x.m4a")
    assert str(err.value) == "ffprobe failed on 'x.m4a' (exit status 3)"


def test_a_killed_ffprobe_names_the_signal(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(fake_tool(tmp_path, "kill -9 $$\n")))
    with pytest.raises(ProbeError) as err:
        probe(tmp_path / "x.m4a")
    assert str(err.value) == "ffprobe failed on 'x.m4a' (killed by signal 9 (SIGKILL))"
    assert err.value.killed  # #432: most likely for want of memory


def test_an_ordinary_failure_is_not_a_kill(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(fake_tool(tmp_path, "kill -15 $$\n")))
    with pytest.raises(ProbeError) as err:
        probe(tmp_path / "x.m4a")
    assert not err.value.killed


def test_killed_by_system():
    assert killed_by_system(-signal.SIGKILL)
    assert not killed_by_system(-signal.SIGTERM)
    assert not killed_by_system(0) and not killed_by_system(1)


def test_describe_exit():
    assert describe_exit(0) == "exit status 0"
    assert describe_exit(-15) == "killed by signal 15 (SIGTERM)"
    assert describe_exit(-999) == "killed by signal 999"


# ---- what ffprobe prints -------------------------------------------------------------


def fake_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    out = tmp_path / "out.json"
    out.write_text(text)
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(fake_tool(tmp_path, f"cat '{out}'\n")))


@pytest.mark.parametrize(
    "text",
    [
        "[]",  # not an object
        '{"format": {"duration": ' + "9" * 400 + "}}",  # too big for a float
        '{"format": {"duration": {"x": 1}}}',
        '{"format": []}',
        # A short id: pytest exports the test id in PYTEST_CURRENT_TEST, and on
        # Linux one environment string over 128 KiB makes exec fail with E2BIG.
        pytest.param("[" * 100_000 + "]" * 100_000, id="too-deep-to-parse"),
        "not json",
    ],
)
def test_unusable_output_is_a_probe_error(tmp_path, monkeypatch, text):
    fake_output(tmp_path, monkeypatch, text)
    with pytest.raises(ProbeError, match="no duration"):
        probe(tmp_path / "x.m4a")


GOOD = {"start_time": "0", "end_time": "6", "tags": {"title": "One"}}


@pytest.mark.parametrize(
    "chapters",
    [
        [{"start_time": "0", "end_time": "6", "tags": ["not", "a", "dict"]}, GOOD],
        [{"start_time": "9" * 400, "end_time": "6"}, GOOD],  # "inf" once parsed
        [{"start_time": int("9" * 400), "end_time": 6}, GOOD],  # OverflowError
        ["a string", 7, None, GOOD],
    ],
)
def test_malformed_chapter_values_are_skipped(tmp_path, monkeypatch, chapters):
    fake_output(
        tmp_path, monkeypatch, json.dumps({"format": {"duration": "6"}, "chapters": chapters})
    )
    assert probe(tmp_path / "x.m4a").chapters == (Chapter(0.0, 6.0, "One"),)


@pytest.mark.parametrize("chapters", [7, "text", {"start_time": "0"}, True])
def test_a_chapters_value_that_is_not_a_list_means_no_chapters(tmp_path, monkeypatch, chapters):
    fake_output(
        tmp_path, monkeypatch, json.dumps({"format": {"duration": "6"}, "chapters": chapters})
    )
    assert probe(tmp_path / "x.m4a").chapters == ()


# ---- file names ----------------------------------------------------------------------


def test_a_relative_name_with_a_leading_dash_is_passed_as_a_file(tmp_path, monkeypatch):
    argv = tmp_path / "argv"
    script = f"for a; do last=$a; done\nprintf '%s' \"$last\" > '{argv}'\n"
    script += """echo '{"format": {"duration": "6"}}'\n"""
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(fake_tool(tmp_path, script)))
    monkeypatch.chdir(tmp_path)
    probe(Path("-x.m4a"))
    assert argv.read_text() == f"file:{Path.cwd() / '-x.m4a'}"


@pytest.mark.ffmpeg
@pytest.mark.parametrize("name", ["-Set.m4a", "data:Set.m4a", "-i"])
def test_ffprobe_reads_a_relative_name_that_looks_like_an_option(
    tiny_m4a, tmp_path, monkeypatch, name
):
    monkeypatch.chdir(tmp_path)
    shutil.copyfile(tiny_m4a, name)
    assert abs(probe(Path(name)).duration - 6.0) < 0.2
