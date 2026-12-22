#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Write the notices for code compiled into Python wheels in the image (stdlib only).

Some wheels in the image compile in other projects' code (libffi, OpenSSL, libuv,
Rust crates...) but ship only their own licence files. This script collects the
notices of that code into deploy/docker/licenses/python-wheel-notices.txt, which
the Dockerfile copies to /opt/boardtape/licenses/python-wheels/. Run it after
updating ``WHEELS`` for a new locked version (scripts/check_pins.py fails until
every ``wheel:`` line in the file matches uv.lock)::

    python3 scripts/wheel_notices.py            # needs network access
    GITHUB_TOKEN=... python3 scripts/wheel_notices.py   # optional, for API limits

What each wheel compiles in is a person's finding, written in ``WHEELS`` with
how it was established: from the wheel's binaries on amd64 and arm64 (version
strings, symbols, the source paths Rust leaves in a binary) and from the
project's build files at its release tag. A new version needs that finding
again; the script does not make it. From those findings it fetches, pinned by
commit:

- **C libraries:** the licence files named in ``Source.files``, from the
  library's repository at the commit the wheel builds from.
- **Rust crates:** every crates.io package in the project's ``Cargo.lock`` at its
  release tag, each ``.crate`` checked against the lock file's sha256 before its
  root-level licence files are read (as scripts/deno_notices.py does). Cargo.lock
  also names crates that only build the wheel or only run on other platforms, so
  the list is a superset of what is linked.
- **Rust standard library:** the licence files of rust-lang/rust at the commit of
  the rustc that built the wheel (the commit is in the binary's ``/rustc/<commit>/``
  paths), and every crates.io package in that commit's ``library/Cargo.lock``.

The output is deterministic: identical licence texts are printed once, with the
components that carry them.
"""

from __future__ import annotations

import hashlib
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from deno_notices import Crate, Notices, crate_notices, fetch, registry_crates

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "deploy" / "docker" / "licenses" / "python-wheel-notices.txt"
PROBED = (
    "the published 0.1.0b1 image, ghcr.io/boardtape/boardtape@sha256:"
    "5a69ce7def8a4becae2da28f61d3eaa112750f131aac6febe468c520948ea907, linux/amd64 and"
    " linux/arm64, which installs these versions"
)


@dataclass(frozen=True)
class Source:
    """A library compiled into a wheel: its repository at a commit, and its licence files."""

    name: str
    repo: str
    commit: str
    files: tuple[str, ...]


@dataclass(frozen=True)
class CargoLock:
    """A wheel's Rust code: its Cargo.lock at the release tag, and the rustc that built it."""

    repo: str
    commit: str
    path: str
    rustc: str
    rustc_commit: str


@dataclass(frozen=True)
class Wheel:
    name: str
    version: str
    found: str
    sources: tuple[Source, ...] = ()
    rust: CargoLock | None = None


RUST_LICENCES = ("COPYRIGHT", "LICENSE-APACHE", "LICENSE-MIT")

WHEELS = (
    Wheel(
        "argon2-cffi-bindings",
        "26.2.0",
        "CMakeLists.txt at tag 26.2.0 compiles argon2.c, core.c, encoding.c, thread.c,"
        " blake2/blake2b.c and opt.c or ref.c from the extras/libargon2 submodule, an"
        " untagged commit of P-H-C/phc-winner-argon2 after its 20190702 release; the"
        " Argon2 and BLAKE2b code is in _ffi.abi3.so on both architectures.",
        (
            Source(
                "Argon2 reference implementation",
                "P-H-C/phc-winner-argon2",
                "f57e61e19229e23c4445b85494dbf7c07de721cb",
                ("LICENSE",),
            ),
        ),
    ),
    Wheel(
        "cffi",
        "2.1.1",
        "The release workflow at tag v2.1.1 builds libffi 3.4.6 as a static library,"
        " with ffi_call renamed to cffistatic_ffi_call; that symbol is in"
        " _cffi_backend on both architectures. The binary has no libffi version string,"
        " so the version is the workflow's.",
        (
            Source(
                "libffi 3.4.6",
                "libffi/libffi",
                "3d0ce1e6fcf19f853894862abcbac0ae78a7be60",
                ("LICENSE",),
            ),
        ),
    ),
    Wheel(
        "cryptography",
        "51.0.0",
        "_rust.abi3.so reports OpenSSL 4.1.1, linked statically, on both architectures,"
        " and was built by rustc 1.100.1; every crate it names is in Cargo.lock at tag"
        " 51.0.0.",
        (
            Source(
                "OpenSSL 4.1.1",
                "openssl/openssl",
                "e6d19b7ea82019f3b12f1dc6c291e4d7bda36e39",
                ("LICENSE.txt",),
            ),
        ),
        CargoLock(
            "pyca/cryptography",
            "c7eee4a82e8aaa7d835b894b3e0122d154a4254b",
            "Cargo.lock",
            "1.100.1",
            "20ddd01716a87c0fcf06ae4752d85a4abc15bcdf",
        ),
    ),
    Wheel(
        "httptools",
        "0.9.0",
        "parser.so contains llhttp and url_parser.so contains http-parser's"
        " http_parser_parse_url, on both architectures; at tag v0.9.0 the vendor/llhttp"
        " submodule is llhttp's release/v9.4.3 and vendor/http-parser is http-parser"
        " v2.9.4.",
        (
            Source(
                "llhttp 9.4.3",
                "nodejs/llhttp",
                "0e815792b167a9bd8ace259b95b7da953776c288",
                ("LICENSE", "LICENSE-MIT"),
            ),
            Source(
                "http-parser 2.9.4",
                "nodejs/http-parser",
                "2343fd6b5214b2ded2cdcf76de2bf60903bb90cd",
                ("LICENSE-MIT",),
            ),
        ),
    ),
    Wheel(
        "pydantic-core",
        "2.50.5",
        "_pydantic_core.so was built by rustc 1.100.0 on both architectures; every"
        " crate it names is in pydantic-core/Cargo.lock at tag core-v2.50.5 of"
        " pydantic/pydantic, where pydantic-core is now developed.",
        rust=CargoLock(
            "pydantic/pydantic",
            "1642a816171707dd8c58da6fff8061a59348402c",
            "pydantic-core/Cargo.lock",
            "1.100.0",
            "0ef1bc386059596dada8fb65b50425aab2ea637a",
        ),
    ),
    Wheel(
        "pyyaml",
        "6.0.4",
        "_yaml.so reports libyaml 0.2.6, linked statically, on both architectures; the"
        " release workflow at tag 6.0.4 builds libyaml 0.2.6.",
        (
            Source(
                "libyaml 0.2.6",
                "yaml/libyaml",
                "fc96aa689026e314f2177e69a2903ef045aec571",
                ("License",),
            ),
        ),
    ),
    Wheel(
        "uvloop",
        "0.23.0",
        "loop.so reports libuv 1.52.1 on both architectures; at tag v0.23.0 the"
        " vendor/libuv submodule is libuv v1.52.1.",
        (
            Source(
                "libuv 1.52.1",
                "libuv/libuv",
                "1cfa32ff59c076ffb6ed735bbc8c18361558661f",
                ("LICENSE", "LICENSE-extra"),
            ),
        ),
    ),
    Wheel(
        "watchfiles",
        "1.3.0",
        "_rust_notify.so was built by rustc 1.98.1 on both architectures; every crate it"
        " names is in Cargo.lock at tag v1.3.0.",
        rust=CargoLock(
            "samuelcolvin/watchfiles",
            "e74b8fc7d8d9e35c3b6bb88af0aef5ea82ee815e",
            "Cargo.lock",
            "1.98.1",
            "48a229ceaefd4985c50990b14116b6d856af0985",
        ),
    ),
)

# What could not be established; printed in the file and in THIRD_PARTY_LICENSES.md.
UNRESOLVED = (
    "Which of the crates in each Cargo.lock are linked into the wheel: a binary names"
    " only the crates whose code can panic, so every crates.io package in the lock is"
    " included.",
    "The licence of the utility code Cython copies into the C files it generates, which"
    " httptools, uvloop and PyYAML (and wheels whose compiled code is otherwise their"
    " own, such as SQLAlchemy) are built from: not assessed.",
    "libffi in cffi: the version is taken from cffi's release workflow, because the"
    " binary carries none.",
)


def raw(repo: str, commit: str, path: str) -> bytes:
    return fetch(f"https://raw.githubusercontent.com/{repo}/{commit}/{path}")


def wrap(text: str, first: str = "", rest: str = "") -> str:
    return textwrap.fill(
        text,
        79,
        initial_indent=first,
        subsequent_indent=rest,
        break_long_words=False,
        break_on_hyphens=False,
    )


def render(header: list[str], notices: Notices) -> str:
    out = [
        "Third-party notices for code compiled into Python wheels in the Boardtape image",
        "",
        "Generated by scripts/wheel_notices.py; do not edit by hand. Each wheel's own",
        "licence is in its .dist-info directory under /opt/boardtape/venv, and",
        "THIRD_PARTY_LICENSES.md lists them.",
        "",
        *header,
        "",
        "Not established:",
        *(wrap(line, "  - ", "    ") for line in UNRESOLVED),
        "",
    ]
    sections = sorted(notices.texts.items(), key=lambda item: (sorted(item[1])[0], item[0]))
    for text, components in sections:
        out += ["=" * 79, "Applies to:"]
        out += [f"  {c}" for c in sorted(components)]
        out += ["-" * 79, text.rstrip("\n"), ""]
    if notices.undocumented:
        out += [
            "=" * 79,
            "Crates that ship no licence file (licence and authors from Cargo.toml):",
            "",
        ]
        out += [f"  {line}" for line in sorted(notices.undocumented)]
        out.append("")
    return "\n".join(out)


def main() -> int:
    notices = Notices()
    header = [wrap(f"Found by inspecting {PROBED}, and each project's source at its tag."), ""]
    used_by: dict[Crate, set[str]] = {}
    rustc_seen: dict[str, set[str]] = {}

    for wheel in WHEELS:
        label = f"{wheel.name} {wheel.version}"
        header += [f"wheel: {wheel.name} {wheel.version}", wrap(wheel.found, "  found: ", "    ")]
        for source in wheel.sources:
            header.append(f"  compiles in: {source.name}, {source.repo} @ {source.commit}")
            for path in source.files:
                text = raw(source.repo, source.commit, path).decode("utf-8", "replace")
                notices.add(f"{source.name} ({path}), in {label}", text)
        if wheel.rust:
            lock = raw(wheel.rust.repo, wheel.rust.commit, wheel.rust.path)
            crates = registry_crates(lock.decode("utf-8"))
            header += [
                f"  Rust crates: {len(crates)} crates.io packages in {wheel.rust.path},"
                f" {wheel.rust.repo} @ {wheel.rust.commit},"
                f" sha256 {hashlib.sha256(lock).hexdigest()}",
                f"  Rust standard library: rustc {wheel.rust.rustc},"
                f" rust-lang/rust @ {wheel.rust.rustc_commit}",
            ]
            for crate in crates:
                used_by.setdefault(crate, set()).add(label)
            rustc_seen.setdefault(wheel.rust.rustc_commit, set()).add(label)

    for commit, wheels in sorted(rustc_seen.items()):
        users = ", ".join(sorted(wheels))
        for path in RUST_LICENCES:
            text = raw("rust-lang/rust", commit, path).decode("utf-8", "replace")
            notices.add(
                f"Rust standard library, rust-lang/rust @ {commit} ({path}), in {users}", text
            )
        lock = raw("rust-lang/rust", commit, "library/Cargo.lock")
        for crate in registry_crates(lock.decode("utf-8")):
            used_by.setdefault(crate, set()).update(f"{w} (standard library)" for w in wheels)

    def one(crate: Crate) -> tuple[Crate, list[tuple[str, str]], str]:
        url = f"https://static.crates.io/crates/{crate.name}/{crate.name}-{crate.version}.crate"
        return (crate, *crate_notices(crate, fetch(url)))

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(one, sorted(used_by, key=lambda c: (c.name, c.version))))
    for crate, files, declared in results:
        users = ", ".join(sorted(used_by[crate]))
        for path, text in files:
            notices.add(f"crate {crate.name} {crate.version} ({path}), in {users}", text)
        if not files:
            notices.undocumented.append(f"{crate.name} {crate.version}: {declared}; in {users}")

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render(header, notices), encoding="utf-8")
    print(
        f"wrote {OUTPUT.relative_to(ROOT)}: {len(WHEELS)} wheels, {len(used_by)} crates,"
        f" {len(notices.texts)} licence texts, {len(notices.undocumented)} crates without one"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
