#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Write the third-party notices for the deno binary in the image (stdlib only).

The image copies ``deno`` unchanged from ``denoland/deno:bin-X.Y.Z``, which ships
no notices for the code linked into it. This script collects them into
deploy/docker/licenses/deno-third-party-notices.txt, which the Dockerfile copies to
/opt/boardtape/licenses/deno/. Run it after every Deno bump (scripts/check_pins.py
fails until the file's ``deno:`` line matches the Dockerfile's tag)::

    python3 scripts/deno_notices.py            # needs network access
    GITHUB_TOKEN=... python3 scripts/deno_notices.py   # optional, for API limits

Sources, for the Deno version in the Dockerfile:

- **Rust crates:** every crates.io package in Deno's ``Cargo.lock`` at tag vX.Y.Z.
  Each ``.crate`` is checked against the lock file's sha256 before its root-level
  licence files (LICENSE*, LICENCE*, COPYING*, NOTICE*, COPYRIGHT*, UNLICENSE*)
  are read. A crate without one is listed with the licence and authors its
  Cargo.toml declares. Cargo.lock also names crates that only build Deno or only
  run on other platforms, so the list is a superset of what is linked.
- **V8 and its libraries:** the ``v8`` crate on crates.io carries no licence
  files, so they come from ``denoland/rusty_v8`` at the tag of that crate's
  version: every licence file in its ``v8`` submodule (outside tests and tools),
  and the root licence files of each submodule compiled into the binary
  (``LINKED``). Build-only submodules (``BUILD_ONLY``) are skipped; a submodule in
  neither set stops the script, so a new one gets classified by a person. A linked
  submodule without a licence file of its own (``CHROMIUM_CODE``) gets Chromium's
  LICENSE, which its source headers name, pinned by commit and sha256.

The output is deterministic: identical licence texts are printed once, with the
components that carry them.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import tomllib
import urllib.request
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / "deploy" / "docker" / "Dockerfile"
OUTPUT = ROOT / "deploy" / "docker" / "licenses" / "deno-third-party-notices.txt"

DENO_IMAGE = re.compile(r"^FROM denoland/deno:bin-(\d+\.\d+\.\d+)@", re.M)
VERSION_LINE = re.compile(r"^deno: (\d+\.\d+\.\d+)$", re.M)
LICENCE_NAME = re.compile(r"(?i)^(licen[cs]e|copying|notice|copyright|unlicense)([-._ ].*)?$")
# Source files whose names start like a licence file (V8's copying-phase.cc, say).
CODE_SUFFIXES = frozenset(
    {
        ".c",
        ".cc",
        ".cpp",
        ".cxx",
        ".h",
        ".hh",
        ".hpp",
        ".inc",
        ".rs",
        ".py",
        ".js",
        ".mjs",
        ".ts",
        ".go",
        ".java",
        ".gn",
        ".gni",
        ".sh",
        ".toml",
        ".json",
        ".yml",
        ".yaml",
    }
)
USER_AGENT = "boardtape-deno-notices (+https://github.com/Boardtape/boardtape)"
CRATES_IO = "registry+https://github.com/rust-lang/crates.io-index"

# rusty_v8 submodules compiled into the deno binary.
LINKED = frozenset(
    {
        "v8",
        "third_party/abseil-cpp",
        "third_party/dragonbox/src",
        "third_party/fast_float/src",
        "third_party/fp16/src",
        "third_party/highway/src",
        "third_party/icu",
        "third_party/libc++/src",
        "third_party/libc++abi/src",
        "third_party/libunwind/src",
        "third_party/llvm-libc/src",
        "third_party/partition_alloc",
        "third_party/simdutf",
    }
)
# rusty_v8 submodules that only build it (toolchains, generators, Windows tools).
BUILD_ONLY = frozenset(
    {
        "build",
        "buildtools",
        "third_party/jinja2",
        "third_party/markupsafe",
        "third_party/rust",
        "tools/clang",
        "tools/win",
    }
)
# Linked submodules without a licence file of their own: Chromium code whose
# headers point to Chromium's root LICENSE, pinned here by commit and sha256.
CHROMIUM_LICENSE = (
    "https://raw.githubusercontent.com/chromium/chromium/"
    "249765936393e6222039dfbfc05f8ace9e561f32/LICENSE",
    "368cca1106be99d39ecd32a38d8305585d802a475effb66380b91ffc9bcf709b",
)
CHROMIUM_CODE = frozenset({"third_party/partition_alloc"})
# Parts of the V8 tree that are not compiled into the library.
V8_SKIP = (
    "test/",
    "tools/",
    "testing/",
    "docs/",
    "third_party/colorama/",
    "third_party/googletest/",
)


@dataclass(frozen=True)
class Crate:
    name: str
    version: str
    checksum: str


@dataclass
class Notices:
    """Licence texts, each with the components that carry it."""

    texts: dict[str, set[str]] = field(default_factory=dict)
    undocumented: list[str] = field(default_factory=list)

    def add(self, component: str, text: str) -> None:
        self.texts.setdefault(normalise(text), set()).add(component)


def normalise(text: str) -> str:
    """Same text, same section: unify line endings and trailing blanks."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip("\n") + "\n"


def deno_version(dockerfile: str) -> str:
    found = DENO_IMAGE.findall(dockerfile)
    if len(found) != 1:
        raise SystemExit("Dockerfile: expected one FROM denoland/deno:bin-X.Y.Z@sha256:... stage")
    return found[0]


def notices_version(text: str) -> str | None:
    """The ``deno:`` version a generated notices file was made for."""
    match = VERSION_LINE.search(text[:2000])
    return match.group(1) if match else None


def registry_crates(lock: str) -> list[Crate]:
    """crates.io packages in a Cargo.lock, sorted; path and git packages are Deno's own."""
    crates = []
    for package in tomllib.loads(lock).get("package", []):
        source = package.get("source")
        if source is None:
            continue
        if source != CRATES_IO:
            raise SystemExit(f"Cargo.lock: {package['name']} comes from {source}, not crates.io")
        crates.append(Crate(package["name"], package["version"], package["checksum"]))
    return sorted(crates, key=lambda c: (c.name, c.version))


def licence_name(name: str) -> bool:
    return (
        bool(LICENCE_NAME.match(name)) and PurePosixPath(name).suffix.lower() not in CODE_SUFFIXES
    )


def is_licence_file(path: str, root_depth: int = 1) -> bool:
    """A licence file at the root of a package (``root_depth`` leading directories)."""
    parts = PurePosixPath(path).parts
    if len(parts) == root_depth + 1:
        return licence_name(parts[-1])
    # licence directories: LICENSES/MIT.txt, license/APACHE
    return len(parts) == root_depth + 2 and parts[root_depth].lower() in (
        "licenses",
        "licences",
        "license",
    )


def crate_notices(crate: Crate, data: bytes) -> tuple[list[tuple[str, str]], str]:
    """Licence files in a .crate (after checking its sha256), and its declared licence."""
    digest = hashlib.sha256(data).hexdigest()
    if digest != crate.checksum:
        raise SystemExit(
            f"{crate.name} {crate.version}: sha256 {digest} != Cargo.lock {crate.checksum}"
        )
    found: list[tuple[str, str]] = []
    declared = "not declared"
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in sorted(tar.getmembers(), key=lambda m: m.name):
            if not member.isfile():
                continue
            parts = PurePosixPath(member.name).parts
            extracted = tar.extractfile(member)
            if extracted is None:
                continue
            if parts[1:] == ("Cargo.toml",):
                manifest = tomllib.loads(extracted.read().decode("utf-8", "replace"))
                package = manifest.get("package", {})
                licence = package.get("license") or (
                    f"see {package['license-file']}"
                    if "license-file" in package
                    else "not declared"
                )
                authors = ", ".join(package.get("authors", [])) or "authors not listed"
                declared = f"{licence}; {authors}"
            elif is_licence_file(member.name):
                found.append(("/".join(parts[1:]), extracted.read().decode("utf-8", "replace")))
    return found, declared


def fetch(url: str, *, api: bool = False) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    token = os.environ.get("GITHUB_TOKEN")
    if api and token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.read()
        except OSError:
            if attempt == 3:
                raise
    raise AssertionError("unreachable")


def github_json(path: str) -> object:
    return json.loads(fetch(f"https://api.github.com/{path}", api=True))


def gitiles_json(url: str) -> object:
    body = fetch(url).decode("utf-8")
    return json.loads(body.removeprefix(")]}'"))


def submodules(tag: str) -> dict[str, tuple[str, str]]:
    """rusty_v8's submodules at a tag: path -> (repository URL, commit)."""
    tree = github_json(f"repos/denoland/rusty_v8/git/trees/{tag}?recursive=1")
    assert isinstance(tree, dict)
    commits = {e["path"]: e["sha"] for e in tree["tree"] if e["type"] == "commit"}
    gitmodules = fetch(
        f"https://raw.githubusercontent.com/denoland/rusty_v8/{tag}/.gitmodules"
    ).decode()
    urls = dict(re.findall(r"path = (\S+)\s+url = (\S+)", gitmodules))
    unknown = sorted(set(commits) - LINKED - BUILD_ONLY)
    if unknown:
        raise SystemExit(
            f"rusty_v8 {tag}: unclassified submodules {unknown}; add each to LINKED or BUILD_ONLY "
            "in scripts/deno_notices.py"
        )
    missing = sorted(LINKED - set(commits))
    if missing:
        raise SystemExit(f"rusty_v8 {tag}: no submodule at {missing}; update LINKED")
    return {path: (urls[path].removesuffix(".git"), commits[path]) for path in sorted(LINKED)}


def repo_licences(url: str, commit: str, *, recursive: bool) -> list[tuple[str, str]]:
    """Licence files in a repository at a commit: (path, text)."""
    if url.startswith("https://github.com/"):
        repo = url.removeprefix("https://github.com/")
        tree = github_json(f"repos/{repo}/git/trees/{commit}?recursive={int(recursive)}")
        assert isinstance(tree, dict)
        if tree.get("truncated"):
            raise SystemExit(f"{repo}: tree listing truncated; cannot list every licence file")
        paths = [e["path"] for e in tree["tree"] if e["type"] == "blob"]
        raw = f"https://raw.githubusercontent.com/{repo}/{commit}/"
        read = lambda p: fetch(raw + p).decode("utf-8", "replace")  # noqa: E731
    elif url.startswith("https://chromium.googlesource.com/"):
        if recursive:
            raise SystemExit(f"{url}: recursive listing is only implemented for GitHub")
        listing = gitiles_json(f"{url}/+/{commit}/?format=JSON")
        assert isinstance(listing, dict)
        paths = [e["name"] for e in listing["entries"] if e["type"] == "blob"]
        read = lambda p: base64.b64decode(fetch(f"{url}/+/{commit}/{p}?format=TEXT")).decode(  # noqa: E731
            "utf-8", "replace"
        )
    else:
        raise SystemExit(f"{url}: unsupported host")
    wanted = sorted(
        p for p in paths if is_licence_file(p, root_depth=0) or (recursive and _v8_licence(p))
    )
    return [(p, read(p)) for p in wanted]


def chromium_licence() -> str:
    url, sha256 = CHROMIUM_LICENSE
    data = fetch(url)
    if hashlib.sha256(data).hexdigest() != sha256:
        raise SystemExit(f"{url}: sha256 changed; check the text and update CHROMIUM_LICENSE")
    return data.decode("utf-8")


def _v8_licence(path: str) -> bool:
    return not path.startswith(V8_SKIP) and licence_name(PurePosixPath(path).name)


def render(version: str, header: Iterable[str], notices: Notices) -> str:
    out = [
        "Third-party notices for the deno binary in the Boardtape image",
        "",
        f"deno: {version}",
        *header,
        "",
        "Generated by scripts/deno_notices.py; do not edit by hand. Deno's own licence",
        "(MIT) is LICENSE.md in this directory.",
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
    version = deno_version(DOCKERFILE.read_text(encoding="utf-8"))
    lock = fetch(f"https://raw.githubusercontent.com/denoland/deno/v{version}/Cargo.lock")
    crates = registry_crates(lock.decode("utf-8"))
    v8 = [c for c in crates if c.name == "v8"]
    if len(v8) != 1:
        raise SystemExit(f"Deno {version} Cargo.lock: expected one v8 crate, found {len(v8)}")
    tag = f"v{v8[0].version}"
    notices = Notices()

    def one(crate: Crate) -> tuple[Crate, list[tuple[str, str]], str]:
        url = f"https://static.crates.io/crates/{crate.name}/{crate.name}-{crate.version}.crate"
        return (crate, *crate_notices(crate, fetch(url)))

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(one, crates))
    for crate, files, declared in results:
        label = f"crate {crate.name} {crate.version}"
        for path, text in files:
            notices.add(f"{label} ({path})", text)
        if not files and crate.name != "v8":
            notices.undocumented.append(f"{crate.name} {crate.version}: {declared}")

    modules = submodules(tag)
    for path, (url, commit) in modules.items():
        files = repo_licences(url, commit, recursive=path == "v8")
        if not files and path in CHROMIUM_CODE:
            files = [("(Chromium's LICENSE, which its source headers name)", chromium_licence())]
        if not files:
            raise SystemExit(f"rusty_v8 {tag}: no licence file at the root of {path} ({url})")
        for file, text in files:
            notices.add(f"rusty_v8 {tag} {path}/{file}", text)

    header = [
        f"Cargo.lock: denoland/deno v{version}, sha256 {hashlib.sha256(lock).hexdigest()}",
        f"rusty_v8: {tag} (the v8 crate in that Cargo.lock)",
        *(f"  {path}: {url} @ {commit}" for path, (url, commit) in modules.items()),
        f"Build-only rusty_v8 submodules, not included: {', '.join(sorted(BUILD_ONLY))}",
        f"{len(crates)} crates.io packages; Cargo.lock also lists build-time and"
        " other-platform crates.",
    ]
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render(version, header, notices), encoding="utf-8")
    print(
        f"wrote {OUTPUT.relative_to(ROOT)}: {len(notices.texts)} licence texts, "
        f"{len(notices.undocumented)} crates without a licence file"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
