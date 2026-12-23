# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""scripts/wheel_notices.py (offline parts) and check_pins' rule for its output."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def notices() -> ModuleType:
    load("deno_notices")  # wheel_notices imports it, as it does when run from scripts/
    return load("wheel_notices")


@pytest.fixture(scope="module")
def pins() -> ModuleType:
    return load("check_pins")


def test_committed_notices_were_written_from_wheels(notices: ModuleType) -> None:
    text = notices.OUTPUT.read_text(encoding="utf-8")
    written = re.findall(r"^wheel: (\S+) (\S+)$", text, re.M)
    assert written == [(w.name, w.version) for w in notices.WHEELS]


def test_every_record_pins_its_sources_by_commit(notices: ModuleType) -> None:
    commit = re.compile(r"[0-9a-f]{40}")
    for wheel in notices.WHEELS:
        assert wheel.sources or wheel.rust, wheel.name
        for source in wheel.sources:
            assert commit.fullmatch(source.commit) and source.files, (wheel.name, source)
        if wheel.rust:
            assert commit.fullmatch(wheel.rust.commit), wheel.name
            assert commit.fullmatch(wheel.rust.rustc_commit), wheel.name


def test_render_is_deterministic_and_lists_what_is_unresolved(notices: ModuleType) -> None:
    n = notices.Notices()
    n.add("lib b (LICENSE), in synthetic 1.0", "Same text\r\n")
    n.add("lib a (LICENSE), in synthetic 1.0", "Same text\n")
    n.undocumented.append("crate-z 0.1.0: MIT; authors not listed; in synthetic 1.0")
    out = notices.render(["wheel: synthetic 1.0"], n)
    assert out.count("Same text") == 1
    assert "  lib a (LICENSE), in synthetic 1.0\n  lib b (LICENSE), in synthetic 1.0" in out
    assert "Not established:" in out and "crate-z 0.1.0" in out
    assert notices.render(["wheel: synthetic 1.0"], n) == out


# ---- check_pins ---------------------------------------------------------------------

DOCKERFILE = (
    "COPY --chmod=644 deploy/docker/licenses/python-wheel-notices.txt "
    "/opt/boardtape/licenses/python-wheels/THIRD_PARTY_NOTICES.txt\n"
)
NOTICES = "Title\n\nwheel: synthetic-wheel 1.2.0\n  found: ...\nwheel: other 3.0\n"
LOCK = {"synthetic-wheel": "1.2.0", "other": "3.0"}


def test_pins_accept_notices_for_the_locked_versions(pins: ModuleType) -> None:
    assert pins.wheel_notices(DOCKERFILE, NOTICES, LOCK) == []


def test_pins_reject_a_version_uv_lock_does_not_have(pins: ModuleType) -> None:
    (error,) = pins.wheel_notices(DOCKERFILE, NOTICES, {**LOCK, "synthetic-wheel": "1.3.0"})
    assert "synthetic-wheel 1.2.0, uv.lock has 1.3.0" in error
    assert "scripts/wheel_notices.py" in error


def test_pins_reject_a_wheel_uv_lock_no_longer_has(pins: ModuleType) -> None:
    (error,) = pins.wheel_notices(DOCKERFILE, NOTICES, {"other": "3.0"})
    assert "uv.lock has None" in error


def test_pins_reject_missing_or_empty_notices(pins: ModuleType) -> None:
    (missing,) = pins.wheel_notices(DOCKERFILE, None, LOCK)
    (empty,) = pins.wheel_notices(DOCKERFILE, "Title\n", LOCK)
    assert "missing" in missing and "names no wheel" in empty


def test_pins_require_the_dockerfile_copy(pins: ModuleType) -> None:
    (error,) = pins.wheel_notices("FROM scratch\n", NOTICES, LOCK)
    assert "COPY --chmod=644" in error
