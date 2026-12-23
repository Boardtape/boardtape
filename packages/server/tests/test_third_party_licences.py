# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""THIRD_PARTY_LICENSES.md lists every Python package the container image installs.

The image's environment is what ``uv sync --package boardtape --extra postgres
--no-install-package psycopg-binary`` installs from ``uv.lock`` on the image's
Python, on Linux (deploy/docker/Dockerfile). This walks the lock file the same
way, offline, and compares the result with the page's table.

The lock is the committed one. deps.yml re-locks the working tree's uv.lock to
test the newest and the lowest direct versions, which the image is not built
from, so it keeps a copy of the committed lock and names it in IMAGE_UV_LOCK
(not a BOARDTAPE_* name: those are Boardtape's settings).
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

from packaging.markers import Marker
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[3]
DOCKERFILE = ROOT / "deploy" / "docker" / "Dockerfile"
PAGE = ROOT / "THIRD_PARTY_LICENSES.md"
SECTION = "## Python packages in the image"
EXTRA = "postgres"
LEFT_OUT = "psycopg-binary"
MACHINES = ("x86_64", "aarch64")  # the image is built for amd64 and arm64
IMAGE_LOCK = "IMAGE_UV_LOCK"


def image_lock() -> dict:
    """The lock the image is built from: the committed uv.lock."""
    named = os.environ.get(IMAGE_LOCK)
    path = Path(named) if named else ROOT / "uv.lock"
    assert path.is_file(), f"{IMAGE_LOCK}={named}: no such file"
    lock = tomllib.loads(path.read_text(encoding="utf-8"))
    mode = lock.get("options", {}).get("resolution-mode")
    assert named or mode is None, (
        f"uv.lock was re-locked with resolution-mode {mode!r}; the image is built from the"
        f" committed lock, so name a copy of it in {IMAGE_LOCK}"
    )
    return lock


def image_python() -> str:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    versions = set(re.findall(r"^FROM python:(3\.\d+)-slim", dockerfile, re.MULTILINE))
    assert len(versions) == 1, versions
    return versions.pop()


def environments(python: str) -> list[dict[str, str]]:
    return [
        {
            "implementation_name": "cpython",
            "implementation_version": f"{python}.0",
            "os_name": "posix",
            "platform_machine": machine,
            "platform_python_implementation": "CPython",
            "platform_release": "",
            "platform_system": "Linux",
            "platform_version": "",
            "python_full_version": f"{python}.0",
            "python_version": python,
            "sys_platform": "linux",
            "extra": "",
        }
        for machine in MACHINES
    ]


def image_packages() -> set[str]:
    """Every package uv installs into the image from uv.lock, but Boardtape's own."""
    lock = image_lock()
    packages = {package["name"]: package for package in lock["package"]}
    workspace = {name for name, package in packages.items() if "editable" in package["source"]}
    envs = environments(image_python())

    def applies(dependency: dict) -> bool:
        marker = dependency.get("marker")
        return marker is None or any(Marker(marker).evaluate(env) for env in envs)

    seen: set[tuple[str, tuple[str, ...]]] = set()
    queue: list[tuple[str, tuple[str, ...]]] = [("boardtape", (EXTRA,))]
    while queue:
        name, extras = queue.pop()
        if (name, extras) in seen:
            continue
        seen.add((name, extras))
        package = packages[name]
        dependencies = list(package.get("dependencies", []))
        for extra in extras:
            dependencies += package.get("optional-dependencies", {}).get(extra, [])
        queue += [(d["name"], tuple(d.get("extra", []))) for d in dependencies if applies(d)]
    return {name for name, _ in seen} - workspace - {LEFT_OUT}


def listed_packages() -> set[str]:
    page = PAGE.read_text(encoding="utf-8")
    section = page.split(SECTION, 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| ([^|]+?) \| [^|]+ \|$", section, re.MULTILINE)
    return {canonicalize_name(row) for row in rows if row not in ("Package", "---")}


def test_the_image_installs_as_this_test_assumes() -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert f"--package boardtape --extra {EXTRA} --no-install-package {LEFT_OUT}" in dockerfile


def test_every_package_in_the_image_has_its_row_and_no_other() -> None:
    installed, listed = image_packages(), listed_packages()
    assert sorted(installed - listed) == [], "packages in the image with no row"
    assert sorted(listed - installed) == [], "rows for packages the image does not install"


def test_the_walk_follows_markers_and_extras() -> None:
    installed = image_packages()
    assert {"psycopg", "uvloop", "yt-dlp-ejs", "brotli"} <= installed  # extras and markers
    assert not {"colorama", "brotlicffi", "psycopg-binary"} & installed  # Windows, PyPy, left out
