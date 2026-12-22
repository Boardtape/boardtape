# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Every ``boardtape`` command, run natively as an operator runs it (PRD-0001 CLI-1, CLI-8).

The installed console script runs in a subprocess, on a native instance in a
temporary folder. The outcomes are those that ``.github/scripts/smoke-test.sh``
checks in the container through ``docker exec``, so a command that behaves
differently in a native install and in the container fails one of the two.
Help and invalid invocations need no server. The rest run in one test, in
order, beside a ``boardtape serve`` of its own on 127.0.0.1: the administrator
that ``create-admin`` makes is the one whose password ``reset-password`` sets,
and ``import-dir`` finds that server. (CI spreads a module's tests over its
workers, so the order cannot be left to separate tests.) Nothing is contacted
beyond 127.0.0.1, and every name is synthetic.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import socket
import subprocess
import sys
import sysconfig
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from boardtape import __version__
from boardtape_sdk.testing import synthetic_m4a

COMMANDS = ("serve", "migrate", "version", "create-admin", "reset-password", "import-dir", "doctor")
ADMIN = "synthetic-admin"
PASSWORD = "synthetic-password-0123"
NEW_PASSWORD = "synthetic-password-4567"
IMPORTED = "Synthetic Artist - Native Set [SyntheticN1].m4a"
START_SECONDS = 60


def _console_script() -> Path:
    """The ``boardtape`` that installing the package puts beside this Python."""
    script = Path(sysconfig.get_path("scripts")) / "boardtape"
    if not script.exists():
        script = Path(sys.executable).parent / "boardtape"
    assert script.exists(), f"no boardtape console script beside {sys.executable}"
    return script


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@dataclass
class Native:
    folder: Path
    env: dict[str, str]
    base: str
    imports: Path

    def run(
        self, *args: str, input: str = "", env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(_console_script()), *args],
            input=input,
            capture_output=True,
            text=True,
            cwd=self.folder,
            env={**self.env, **(env or {})},
            timeout=120,
            check=False,
        )

    def api(self, method: str, path: str, body: object = None, jar=None) -> tuple[int, object]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"{self.base}{path}", data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        handlers = [urllib.request.HTTPCookieProcessor(jar)] if jar is not None else []
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(request, timeout=10) as answer:
                raw = answer.read()
                return answer.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            raw = error.read()
            return error.code, json.loads(raw) if raw else None


def _instance(folder: Path) -> Native:
    imports = folder / "import"
    imports.mkdir()
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("BOARDTAPE")}
    env |= {
        "BOARDTAPE__DATA_DIR": str(folder / "data"),
        "BOARDTAPE__SERVER__HOST": "127.0.0.1",
        "BOARDTAPE__SERVER__PORT": str(port),
        "BOARDTAPE__IMPORTS__ROOTS": json.dumps([str(imports)]),
        "PYTHONUNBUFFERED": "1",
    }
    return Native(folder, env, f"http://127.0.0.1:{port}", imports)


@pytest.fixture
def native(tmp_path: Path) -> Native:
    """A native instance with an import root; no server."""
    return _instance(tmp_path)


@pytest.fixture
def served(native: Native) -> Iterator[Native]:
    """``native``, with its ``boardtape serve`` running and its worker started."""
    folder = native.folder
    log = (folder / "serve.log").open("w")
    serve = subprocess.Popen(
        [str(_console_script()), "serve"], cwd=folder, env=native.env, stdout=log, stderr=log
    )
    try:
        deadline = time.monotonic() + START_SECONDS
        while True:
            assert serve.poll() is None, (folder / "serve.log").read_text()
            try:
                status, body = native.api("GET", "/api/v1/system/health")
                if status == 200 and isinstance(body, dict) and body.get("worker") == "running":
                    break
            except OSError:
                pass
            assert time.monotonic() < deadline, (folder / "serve.log").read_text()
            time.sleep(0.2)
        yield native
    finally:
        serve.terminate()
        try:
            serve.wait(timeout=20)
        except subprocess.TimeoutExpired:
            serve.kill()
            serve.wait()
        log.close()


def _ok(result: subprocess.CompletedProcess[str], status: int, text: str) -> str:
    out = result.stdout + result.stderr
    assert result.returncode == status, out
    assert text in out, out
    return out


def test_root_help_lists_every_command_and_no_completion(native: Native):
    out = _ok(native.run("--help"), 0, "Usage: boardtape")
    for command in COMMANDS:
        assert f" {command} " in out
    assert "completion" not in out


@pytest.mark.parametrize("command", COMMANDS)
def test_help_reads_no_settings(native: Native, command: str):
    unreadable = {"BOARDTAPE__SERVER__PORT": "not-a-port"}
    out = _ok(native.run(command, "--help", env=unreadable), 0, f"Usage: boardtape {command}")
    assert "completion" not in out


def test_unreadable_settings_are_one_line(native: Native):
    result = native.run("migrate", env={"BOARDTAPE__SERVER__PORT": "not-a-port"})
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.startswith("error: invalid configuration: server.port:")
    assert result.stderr.count("\n") == 1


@pytest.mark.parametrize(
    ("args", "text"),
    [
        (("not-a-command",), "No such command 'not-a-command'"),
        (("migrate", "--not-an-option"), "No such option: --not-an-option"),
        (("serve", "--port", "70000"), "Invalid value for '--port'"),
    ],
)
def test_invalid_invocations_exit_2(native: Native, args: tuple[str, ...], text: str):
    _ok(native.run(*args), 2, text)


def test_every_command_beside_a_running_server(served: Native):
    native = served
    _ok(native.run("version"), 0, f"boardtape {__version__}")
    _ok(native.run("migrate"), 0, "to revision")
    _ok(native.run("migrate", "--check"), 0, "Database models match the migrations")
    doctor = _ok(native.run("doctor"), 0, "Boardtape diagnostics")
    assert "Worker            running" in doctor

    # create-admin makes the first administrator, and only the first.
    first = native.run("create-admin", ADMIN, "--password-stdin", input=f"{PASSWORD}\n")
    _ok(first, 0, f"Created the administrator '{ADMIN}'")
    second = native.run("create-admin", "second-admin", "--password-stdin", input=f"{PASSWORD}\n")
    _ok(second, 1, "error: an administrator already exists")

    # reset-password ends the session that the running server holds.
    jar = http.cookiejar.CookieJar()
    signed_in, _ = native.api(
        "POST", "/api/v1/auth/sign-in", {"username": ADMIN, "password": PASSWORD}, jar
    )
    assert signed_in == 204
    assert native.api("GET", "/api/v1/libraries", jar=jar)[0] == 200
    nobody = native.run("reset-password", "nobody", "--password-stdin", input=f"{PASSWORD}\n")
    _ok(nobody, 1, "error: no user named 'nobody'")
    reset = native.run("reset-password", ADMIN, "--password-stdin", input=f"{NEW_PASSWORD}\n")
    _ok(reset, 0, f"Set a new password for '{ADMIN}' and ended 1 session.")
    assert native.api("GET", "/api/v1/libraries", jar=jar)[0] == 401

    # import-dir: refused without an import root; with one, it queues the
    # file and finds the running server.
    jar = http.cookiejar.CookieJar()
    again, _ = native.api(
        "POST", "/api/v1/auth/sign-in", {"username": ADMIN, "password": NEW_PASSWORD}, jar
    )
    assert again == 204
    library_folder = native.folder / "library"
    library_folder.mkdir()
    status, storage = native.api(
        "POST",
        "/api/v1/plugins/instances",
        {"kind": "storage", "plugin": "local", "name": "Synthetic Folder",
         "config": {"root": str(library_folder)}},
        jar,
    )  # fmt: skip
    assert status == 201 and isinstance(storage, dict), storage
    status, library = native.api(
        "POST",
        "/api/v1/libraries",
        {"name": "Synthetic Sets", "storage_instance_id": storage["id"]},
        jar,
    )
    assert status == 201, library
    (native.imports / IMPORTED).write_bytes(synthetic_m4a(3000))
    folder = str(native.imports)
    unset = {"BOARDTAPE__IMPORTS__ROOTS": "[]"}
    no_root = native.run("import-dir", folder, "--library", "Synthetic Sets", env=unset)
    _ok(no_root, 1, "error: No import root is set up")
    dry = _ok(native.run("import-dir", folder, "--library", "Synthetic Sets", "--dry-run"), 0, "")
    assert "Would import 1 file:" in dry and "Dry run: nothing was queued." in dry
    out = _ok(native.run("import-dir", folder, "--library", "Synthetic Sets"), 0, "Queued 1 job:")
    assert f"One is running at {native.base}, and its worker will start them." in out
