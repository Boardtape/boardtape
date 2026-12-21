#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check the built distributions before anything is published (stdlib only).

Usage: check-dist.py <sdk-dist-dir> <server-dist-dir>

Run by release.yml on what it is about to upload, and by CI on every change,
so a packaging mistake surfaces before a tag. Each directory must hold exactly
one wheel and one sdist, and:
  - every wheel and sdist carries LICENSE and NOTICE (PEP 639 license-files);
  - the server wheel ships the built web UI (boardtape/web/index.html) with
    the licence notices of its bundled JavaScript dependencies
    (boardtape/web/licenses.md, from Vite's build.license; React is MIT), and
    the script that cuts the bookmarklet's opener link, loaded first by
    index.html (boardtape/web/cut-opener.js; ADR-0004) by the relative URL the
    server puts under the request's path prefix (ADR-0023);
  - the server wheel ships the built bookmarklet (boardtape/bookmarklet.txt,
    from clients/bookmarklet/build.mjs --template), with its one placeholder for
    the address, which the server's generator fills in (PRD-0001 CFG-7);
  - the server wheel requires exactly the SDK version built alongside it.
"""

from __future__ import annotations

import sys
import tarfile
import zipfile
from email.message import Message
from email.parser import Parser
from pathlib import Path


def one(directory: Path, pattern: str, errors: list[str]) -> Path | None:
    found = sorted(directory.glob(pattern))
    if len(found) != 1:
        errors.append(f"{directory}: expected one {pattern}, found {[p.name for p in found]}")
        return None
    return found[0]


def wheel_metadata(names: list[str], wheel: zipfile.ZipFile) -> tuple[str, Message]:
    dist_info = next(n.split("/", 1)[0] for n in names if n.split("/", 1)[0].endswith(".dist-info"))
    return dist_info, Parser().parsestr(wheel.read(f"{dist_info}/METADATA").decode())


def web_ui_errors(wheel_name: str, names: list[str], wheel: zipfile.ZipFile) -> list[str]:
    if "boardtape/web/index.html" not in names:
        return [f"{wheel_name}: no boardtape/web/index.html (web UI not built in)"]
    if "boardtape/web/licenses.md" not in names:
        return [
            f"{wheel_name}: no boardtape/web/licenses.md "
            "(the bundled JavaScript's licence notices; web/vite.config.ts build.license)"
        ]
    notices = wheel.read("boardtape/web/licenses.md").decode()
    if "## react " not in notices:
        return [f"{wheel_name}: boardtape/web/licenses.md has no notice for react"]
    if "boardtape/web/cut-opener.js" not in names:
        return [f"{wheel_name}: no boardtape/web/cut-opener.js (web/public/; ADR-0004)"]
    if "window.opener = null;" not in wheel.read("boardtape/web/cut-opener.js").decode():
        return [f"{wheel_name}: boardtape/web/cut-opener.js doesn't cut window.opener"]
    if '<script src="./cut-opener.js">' not in wheel.read("boardtape/web/index.html").decode():
        return [f"{wheel_name}: boardtape/web/index.html doesn't load ./cut-opener.js"]
    return []


def bookmarklet_errors(wheel_name: str, names: list[str], wheel: zipfile.ZipFile) -> list[str]:
    if "boardtape/bookmarklet.txt" not in names:
        return [f"{wheel_name}: no boardtape/bookmarklet.txt (the bookmarklet is not built in)"]
    link = wheel.read("boardtape/bookmarklet.txt").decode()
    if not link.startswith("javascript:") or link.count("%22__BOARDTAPE_BASE__%22") != 1:
        return [f"{wheel_name}: boardtape/bookmarklet.txt is not a link with one placeholder"]
    return []


def main(sdk_dir: Path, server_dir: Path) -> int:
    errors: list[str] = []
    versions: dict[str, str] = {}
    requires: list[str] = []
    for label, directory in (("sdk", sdk_dir), ("server", server_dir)):
        wheel = one(directory, "*.whl", errors)
        sdist = one(directory, "*.tar.gz", errors)
        if wheel:
            with zipfile.ZipFile(wheel) as zf:
                names = zf.namelist()
                dist_info, meta = wheel_metadata(names, zf)
                versions[label] = meta["Version"]
                if label == "server":
                    requires = meta.get_all("Requires-Dist") or []
                    errors += web_ui_errors(wheel.name, names, zf)
                    errors += bookmarklet_errors(wheel.name, names, zf)
            for f in ("LICENSE", "NOTICE"):
                if f"{dist_info}/licenses/{f}" not in names:
                    errors.append(f"{wheel.name}: no {dist_info}/licenses/{f}")
        if sdist:
            with tarfile.open(sdist) as tf:
                tops = {Path(n).parts[1] for n in tf.getnames() if len(Path(n).parts) == 2}
            for f in ("LICENSE", "NOTICE", "pyproject.toml"):
                if f not in tops:
                    errors.append(f"{sdist.name}: no top-level {f}")
    if "sdk" in versions and "server" in versions:
        want = f"boardtape-sdk=={versions['sdk']}"
        pins = [r for r in requires if r.split(";")[0].replace(" ", "").lower() == want.lower()]
        if not pins:
            sdk_reqs = [r for r in requires if "sdk" in r.lower()]
            errors.append(f"server wheel must require {want}, has {sdk_reqs}")
    if errors:
        print("dist check failed:\n  " + "\n  ".join(errors))
        return 1
    print(f"dist ok: boardtape-sdk {versions['sdk']}, boardtape {versions['server']}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
