# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""scripts/deno_notices.py (offline parts) and check_pins' rule for its output."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import sys
import tarfile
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
    return load("deno_notices")


@pytest.fixture(scope="module")
def pins() -> ModuleType:
    return load("check_pins")


def crate_bytes(files: dict[str, str]) -> bytes:
    """A synthetic .crate: a gzipped tar with one top-level directory."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"synthetic-1.0.0/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# ---- which files are licence files ------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "c-1.0/LICENSE",
        "c-1.0/LICENSE-MIT",
        "c-1.0/LICENSE-APACHE",
        "c-1.0/license.txt",
        "c-1.0/LICENCE.md",
        "c-1.0/COPYING",
        "c-1.0/NOTICE",
        "c-1.0/UNLICENSE",
        "c-1.0/COPYRIGHT",
        "c-1.0/LICENSES/MIT.txt",
    ],
)
def test_licence_files_are_found(notices: ModuleType, path: str) -> None:
    assert notices.is_licence_file(path)


@pytest.mark.parametrize(
    "path",
    [
        "c-1.0/src/LICENSE",  # not at the crate root
        "c-1.0/copying-phase.cc",  # V8 source whose name starts like COPYING
        "c-1.0/notice.rs",
        "c-1.0/license.json",
        "c-1.0/README.md",
        "c-1.0/licensed_thing.txt",
    ],
)
def test_other_files_are_not(notices: ModuleType, path: str) -> None:
    assert not notices.is_licence_file(path)


def test_v8_tree_skips_tests_and_tools(notices: ModuleType) -> None:
    assert notices._v8_licence("third_party/re2/LICENSE")
    assert notices._v8_licence("LICENSE.fdlibm")
    assert not notices._v8_licence("test/mjsunit/third_party/object-keys/LICENSE")
    assert not notices._v8_licence("tools/clang/LICENSE")
    assert not notices._v8_licence("src/compiler/turboshaft/copying-phase.h")


# ---- Cargo.lock ------------------------------------------------------------------

LOCK = """
version = 4

[[package]]
name = "deno"
version = "2.9.8"

[[package]]
name = "zeta"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "aa"

[[package]]
name = "alpha"
version = "0.2.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "bb"
"""


def test_registry_crates_skip_workspace_members_and_sort(notices: ModuleType) -> None:
    crates = notices.registry_crates(LOCK)
    assert [(c.name, c.version, c.checksum) for c in crates] == [
        ("alpha", "0.2.0", "bb"),
        ("zeta", "1.0.0", "aa"),
    ]


def test_registry_crates_refuse_other_sources(notices: ModuleType) -> None:
    lock = (
        LOCK
        + '\n[[package]]\nname = "g"\nversion = "0.1.0"\nsource = "git+https://example.invalid/g"\n'
    )
    with pytest.raises(SystemExit, match=r"not crates\.io"):
        notices.registry_crates(lock)


# ---- .crate contents ---------------------------------------------------------------


def test_crate_licence_files_and_declared_licence(notices: ModuleType) -> None:
    data = crate_bytes(
        {
            "Cargo.toml": '[package]\nname = "synthetic"\nlicense = "MIT OR Apache-2.0"\n'
            'authors = ["Synthetic Author"]\n',
            "LICENSE-MIT": "MIT text\r\n",
            "LICENSE-APACHE": "Apache text\n",
            "src/LICENSE": "not at the root\n",
        }
    )
    crate = notices.Crate("synthetic", "1.0.0", hashlib.sha256(data).hexdigest())
    files, declared = notices.crate_notices(crate, data)
    assert files == [("LICENSE-APACHE", "Apache text\n"), ("LICENSE-MIT", "MIT text\r\n")]
    assert declared == "MIT OR Apache-2.0; Synthetic Author"


def test_crate_checksum_is_verified(notices: ModuleType) -> None:
    data = crate_bytes({"LICENSE": "text"})
    crate = notices.Crate("synthetic", "1.0.0", "0" * 64)
    with pytest.raises(SystemExit, match="sha256"):
        notices.crate_notices(crate, data)


# ---- rendering ------------------------------------------------------------------


def test_identical_texts_are_printed_once(notices: ModuleType) -> None:
    n = notices.Notices()
    n.add("crate b 1.0 (LICENSE)", "Same text\r\n\n")
    n.add("crate a 1.0 (LICENSE)", "Same text  \n")
    n.add("crate c 1.0 (LICENSE)", "Other text\n")
    n.undocumented.append("d 0.1.0: MIT; authors not listed")
    out = notices.render("2.9.8", ["header line"], n)
    assert out.count("Same text") == 1
    assert out.index("crate a 1.0") < out.index("crate b 1.0") < out.index("Other text")
    assert "d 0.1.0: MIT; authors not listed" in out
    assert notices.notices_version(out) == "2.9.8"
    assert notices.render("2.9.8", ["header line"], n) == out  # deterministic


def test_committed_notices_match_the_dockerfile(notices: ModuleType) -> None:
    dockerfile = (ROOT / "deploy" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    text = notices.OUTPUT.read_text(encoding="utf-8")
    assert notices.notices_version(text) == notices.deno_version(dockerfile)


# ---- check_pins ---------------------------------------------------------------------

DOCKERFILE = (
    "FROM denoland/deno:bin-2.9.8@sha256:" + "a" * 64 + " AS deno\n"
    "COPY --chmod=644 deploy/docker/licenses/deno-third-party-notices.txt "
    "/opt/boardtape/licenses/deno/THIRD_PARTY_NOTICES.txt\n"
)


def test_pins_accept_matching_notices(pins: ModuleType) -> None:
    assert pins.deno_notices(DOCKERFILE, "Title\n\ndeno: 2.9.8\n") == []


def test_pins_reject_notices_for_another_deno(pins: ModuleType) -> None:
    (error,) = pins.deno_notices(DOCKERFILE, "Title\n\ndeno: 2.9.7\n")
    assert "generated for Deno 2.9.7" in error and "scripts/deno_notices.py" in error


def test_pins_reject_missing_notices(pins: ModuleType) -> None:
    (error,) = pins.deno_notices(DOCKERFILE, None)
    assert "missing" in error


def test_pins_require_the_dockerfile_copy(pins: ModuleType) -> None:
    dockerfile = DOCKERFILE.splitlines()[0] + "\n"
    (error,) = pins.deno_notices(dockerfile, "deno: 2.9.8\n")
    assert "COPY --chmod=644" in error
