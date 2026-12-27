#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fail if tool pins drift apart (run in CI lint and before a release; stdlib only).

- bgutil-ytdlp-pot-provider: the exact ``==`` pin in packages/server/pyproject.toml
  equals the version locked in uv.lock
- deploy/versions.env BGUTIL_IMAGE_TAG is ``X.Y.Z-deno@sha256:<digest>`` (the
  flavour ADR-0005 chose; bare tags are the Node image) and its major == that
  plugin's major (plugin/server protocol)
- deploy/compose/.env.example BGUTIL_IMAGE_TAG and the ``${BGUTIL_IMAGE_TAG:-...}``
  default in deploy/compose/compose.yaml == versions.env
- /pyproject.toml ``[tool.uv] required-version = "==X"`` == the ghcr.io/astral-sh/uv
  tag in deploy/docker/Dockerfile, and every packages/*/pyproject.toml
  ``[build-system]`` uv_build range admits X, and renovate.json
  ``constraints.uv`` is ``==X`` (the uv Renovate runs to update uv.lock)
- packages/server/pyproject.toml pins ``boardtape-sdk==<the SDK's version>``
- deploy/docker/Dockerfile: the ``# syntax=`` frontend on line 1 and every external
  image (``FROM``, ``COPY --from=``, ``RUN --mount=...,from=``) is
  ``image:tag@sha256:<digest>`` (heredoc bodies are not instructions and are
  skipped); the build, ffmpeg
  and runtime stages use the same python image (the venv and the ffmpeg
  libraries link against the runtime's libraries); the FFmpeg source is
  ``ADD --checksum=<40-hex commit> https://github.com/FFmpeg/FFmpeg.git#nX.Y[.Z]``,
  the form Renovate's custom manager (renovate.json) can bump
- deploy/docker/licenses/deno-LICENSE.md and bgutil-LICENSE: the Dockerfile copies
  each under a ``# licence text: <URL> sha256:<hex>`` comment; the URL's version
  is the denoland/deno:bin-X.Y.Z tag's and the bgutil plugin's ``==`` pin (Renovate
  bumps each URL with its pin), and the file has that sha256. That the file is the
  text at the URL is checked by scripts/licence_texts.py --check, which needs the
  network; without --check it refreshes both
- deploy/docker/licenses/deno-third-party-notices.txt was generated (its ``deno:``
  line) for the Dockerfile's Deno version, and the Dockerfile copies it to
  /opt/boardtape/licenses/deno/; after a Deno bump, run scripts/deno_notices.py
- deploy/docker/licenses/python-wheel-notices.txt was written (its ``wheel:``
  lines) for the versions uv.lock has, and the Dockerfile copies it to
  /opt/boardtape/licenses/python-wheels/; after such a wheel's version changes,
  establish what the new one compiles in, update WHEELS in scripts/wheel_notices.py
  and run it
- .github/workflows: BuildKit is pinned too. Every docker/setup-buildx-action step
  sets ``driver-opts: image=moby/buildkit:<tag>@sha256:<digest>`` and every ``sbom:``
  input is ``generator=docker/buildkit-syft-scanner:<tag>@sha256:<digest>``, one
  version of each across all workflows (Renovate's regex managers bump them);
  every ``ubuntu-*`` runner label (``runs-on:`` and matrix ``runner:`` values,
  which Renovate does not see) names the same Ubuntu release; every
  ``postgres:`` service image is ``postgres:<tag>@sha256:<digest>``, one pin
  across all workflows
- web/package.json ``packageManager`` is ``pnpm@X.Y.Z+sha512.<hex>`` (corepack
  in the Dockerfile verifies the download against that hash), and its
  ``version`` is the server's in semver (0.1.0a1 -> 0.1.0-alpha.1)
- e2e/package.json ``packageManager`` is pinned the same way and names the same
  pnpm as web/package.json (CI's e2e job installs pnpm from it); its ``version``
  is not checked, since the e2e harness is never published
- deploy/compose/.env.example ``BT_VERSION`` == the server's version,
  except while that is a development version (X.Y.Z.devN, never published)
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = "bgutil-ytdlp-pot-provider"


def env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r'^([A-Z_][A-Z0-9_]*)=("?)([^"]*)\2\s*$', line.strip())
        if m:
            out[m.group(1)] = m.group(3)
    return out


def toml(rel: str) -> dict:
    return tomllib.loads((ROOT / rel).read_text(encoding="utf-8"))


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def locked(name: str) -> str | None:
    for pkg in toml("uv.lock").get("package", []):
        if normalize(pkg.get("name", "")) == normalize(name):
            return pkg.get("version")
    return None


def exact_pin(requirements: list[str], name: str) -> str | None:
    """Return X for a ``name==X`` requirement (extras/markers allowed), else None."""
    for req in requirements:
        m = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(.*?)\s*(?:;.*)?$", req)
        if not m or normalize(m.group(1)) != normalize(name):
            continue
        spec = re.fullmatch(r"==\s*([A-Za-z0-9.+!-]+)", m.group(2))
        return spec.group(1) if spec else None
    return None


def major(version: str) -> str:
    m = re.match(r"^v?([0-9]+)\.", version)
    if not m:
        raise ValueError(f"cannot read a major version from {version!r}")
    return m.group(1)


FROM_LINE = re.compile(r"^FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", re.M | re.I)
#: The bgutil sidecar: an exact release of the -deno flavour, with its index digest.
SIDECAR_TAG = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+-deno@sha256:[0-9a-f]{64}")
PINNED_IMAGE = re.compile(r"[^\s:@]+:[^\s:@]+@sha256:[0-9a-f]{64}")
FFMPEG_ADD = re.compile(
    r"ADD --checksum=[0-9a-f]{40} https://github\.com/FFmpeg/FFmpeg\.git#n\d+\.\d+(?:\.\d+)? \S+"
)
DENO_IMAGE = re.compile(r"^FROM denoland/deno:bin-(\d+\.\d+\.\d+)@", re.M)
DENO_NOTICES = "deploy/docker/licenses/deno-third-party-notices.txt"
DENO_NOTICES_COPY = (
    f"COPY --chmod=644 {DENO_NOTICES} /opt/boardtape/licenses/deno/THIRD_PARTY_NOTICES.txt"
)
DENO_NOTICES_VERSION = re.compile(r"^deno: (\d+\.\d+\.\d+)$", re.M)
WHEEL_NOTICES = "deploy/docker/licenses/python-wheel-notices.txt"
WHEEL_NOTICES_COPY = (
    f"COPY --chmod=644 {WHEEL_NOTICES} "
    "/opt/boardtape/licenses/python-wheels/THIRD_PARTY_NOTICES.txt"
)
WHEEL_LINE = re.compile(r"^wheel: (\S+) (\S+)$", re.M)
#: The comment above a COPY of an upstream licence text (scripts/licence_texts.py).
LICENCE_TEXT = (
    r"^# licence text: https://raw\.githubusercontent\.com/{url} sha256:([0-9a-f]{{64}})\n"
    r"COPY --chmod=644 {path} /opt/boardtape/licenses/{to}$"
)
VERSION = r"(\d+\.\d+\.\d+)"
DENO_LICENCE = "deploy/docker/licenses/deno-LICENSE.md"
DENO_LICENCE_COPY = re.compile(
    LICENCE_TEXT.format(
        url=rf"denoland/deno/v{VERSION}/LICENSE\.md",
        path=re.escape(DENO_LICENCE),
        to=r"deno/LICENSE\.md",
    ),
    re.M,
)
BGUTIL_LICENCE = "deploy/docker/licenses/bgutil-LICENSE"
BGUTIL_LICENCE_COPY = re.compile(
    LICENCE_TEXT.format(
        url=rf"Brainicism/bgutil-ytdlp-pot-provider/{VERSION}/LICENSE",
        path=re.escape(BGUTIL_LICENCE),
        to=r"bgutil-ytdlp-pot-provider/LICENSE",
    ),
    re.M,
)
# COPY --from=<x>, and from=<x> inside RUN --mount=<k=v,...>.
COPY_FROM = re.compile(r"(?:^|\s)--from=(\S+)")
RUN_MOUNT = re.compile(r"(?:^|\s)--mount=(\S+)")


# <<WORD, <<-WORD, <<"WORD", <<'WORD' (not the <<< here-string).
HEREDOC = re.compile(r"""(?<!<)<<(-?)(["']?)([A-Za-z_][A-Za-z0-9_]*)\2""")
HEREDOC_INSTRUCTIONS = {"RUN", "COPY", "ADD"}


def strip_heredocs(dockerfile: str) -> str:
    """Drop heredoc bodies (BuildKit's RUN/COPY/ADD <<WORD ... WORD).

    Their lines are a script's or a file's contents, not Dockerfile
    instructions: a Python ``from json import dumps`` is not a FROM. The
    instruction line itself, with its ``<<WORD``, is kept.
    """
    lines = dockerfile.splitlines(keepends=True)
    out: list[str] = []
    logical: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        out.append(line)
        if line.lstrip().startswith("#"):
            continue  # a comment, also between continuation lines
        logical.append(line.rstrip("\r\n"))
        if logical[-1].endswith("\\"):
            continue
        instruction = " ".join(logical).strip()
        logical = []
        keyword = instruction.split(None, 1)[0].upper() if instruction else ""
        if keyword not in HEREDOC_INSTRUCTIONS:
            continue
        # Several heredocs on one line follow each other, in order. A "<<WORD"
        # with no closing WORD line (inside a quoted string, say) is not a
        # heredoc: its lines stay, rather than hide the rest of the file.
        for dash, _quote, word in HEREDOC.findall(instruction):
            end = next(
                (
                    j
                    for j in range(i, len(lines))
                    if (lines[j].rstrip("\r\n").lstrip("\t") if dash else lines[j].rstrip("\r\n"))
                    == word
                ),
                None,
            )
            if end is not None:
                i = end + 1
    return "".join(out)


def instructions(dockerfile: str) -> list[str]:
    """Logical lines: comments dropped, backslash continuations joined."""
    text = re.sub(r"^\s*#.*\n", "", dockerfile, flags=re.M)
    return [line.strip() for line in re.sub(r"\\\n", " ", text).splitlines() if line.strip()]


SYNTAX_LINE = re.compile(r"#\s*syntax\s*=\s*(\S+)\s*", re.I)


def dockerfile_pins(dockerfile: str) -> list[str]:
    errors: list[str] = []
    first = dockerfile.split("\n", 1)[0]
    syntax = SYNTAX_LINE.fullmatch(first)
    if not syntax or not (
        syntax.group(1).startswith("docker/dockerfile:") and PINNED_IMAGE.fullmatch(syntax.group(1))
    ):
        errors.append(
            "Dockerfile: line 1 must be # syntax=docker/dockerfile:<version>@sha256:<digest>, "
            f"got {first!r}"
        )
    dockerfile = strip_heredocs(dockerfile)
    stages: set[str] = set()
    python: dict[str, str] = {}
    for image, stage in FROM_LINE.findall(dockerfile):
        if image not in stages and not PINNED_IMAGE.fullmatch(image):
            errors.append(f"Dockerfile: FROM {image} is not pinned as image:tag@sha256:<digest>")
        if image.startswith("python:") and stage:
            python[stage] = image
        stages.add(stage)
    # Images pulled in by COPY --from / RUN --mount from= (stage names and stage
    # indexes are fine).
    for line in instructions(dockerfile):
        keyword = line.split(None, 1)[0].upper()
        refs: list[str] = []
        if keyword == "COPY":
            refs = COPY_FROM.findall(line)
        elif keyword == "RUN":
            for mount in RUN_MOUNT.findall(line):
                for kv in mount.strip("\"'").split(","):
                    key, _, value = kv.partition("=")
                    if key == "from":
                        refs.append(value)
        for ref in refs:
            ref = ref.strip("\"'")
            if ref not in stages and not ref.isdigit() and not PINNED_IMAGE.fullmatch(ref):
                errors.append(
                    f"Dockerfile: {keyword} from={ref} is neither a stage nor pinned as "
                    "image:tag@sha256:<digest>"
                )
    if set(python) != {"build", "ffmpeg", "runtime"} or len(set(python.values())) != 1:
        errors.append(f"Dockerfile: build, ffmpeg and runtime must share a python image: {python}")
    adds = re.findall(r"^ADD\s.*FFmpeg.*$", dockerfile, re.M | re.I)
    if len(adds) != 1 or not FFMPEG_ADD.fullmatch(adds[0].strip()):
        errors.append(
            "Dockerfile: expected one ADD --checksum=<40-hex commit> "
            f"https://github.com/FFmpeg/FFmpeg.git#nX.Y[.Z] <dir>, got {adds}"
        )
    deno = DENO_IMAGE.findall(dockerfile)
    if len(deno) != 1:
        errors.append("Dockerfile: expected one FROM denoland/deno:bin-X.Y.Z@sha256:... stage")
    return errors


SETUP_BUILDX = re.compile(r"uses:\s*docker/setup-buildx-action@")
SETUP_BUILDX_PINNED = re.compile(
    r"uses:\s*docker/setup-buildx-action@\S+[^\n]*\n"
    r"[ \t]+with:[ \t]*\n"
    r"[ \t]+driver-opts:[ \t]*image=(\S+)[ \t]*\n"
)
SBOM_INPUT = re.compile(r"^[ \t]+sbom:[ \t]*(.*?)[ \t]*$", re.M)
SBOM_PINNED = re.compile(r"generator=(docker/buildkit-syft-scanner:\S+)")
POSTGRES_IMAGE = re.compile(r"[\"'\s](postgres:[^\"'\s]+)")
RUNNER_LABEL = re.compile(r"^[ \t-]*(?:runs-on|runner):[ \t]*[\"']?(ubuntu-[^\s\"']+)", re.M)
UBUNTU_LABEL = re.compile(r"ubuntu-(\d+\.\d+)(?:-arm)?")


def workflow_pins(workflows: dict[str, str]) -> list[str]:
    """BuildKit, its SBOM scanner and the runner OS, across .github/workflows."""
    errors: list[str] = []
    buildkit: dict[str, list[str]] = {}
    scanner: dict[str, list[str]] = {}
    ubuntu: dict[str, list[str]] = {}
    postgres: dict[str, list[str]] = {}
    for name, text in sorted(workflows.items()):
        for image in POSTGRES_IMAGE.findall(text):
            if not PINNED_IMAGE.fullmatch(image):
                errors.append(
                    f"{name}: service image {image} is not postgres:<tag>@sha256:<digest>"
                )
            postgres.setdefault(image, []).append(name)
        uses = len(SETUP_BUILDX.findall(text))
        pinned = SETUP_BUILDX_PINNED.findall(text)
        if len(pinned) != uses:
            errors.append(
                f"{name}: {uses - len(pinned)} docker/setup-buildx-action step(s) without "
                "with: driver-opts: image=moby/buildkit:<tag>@sha256:<digest> as their first input"
            )
        for image in pinned:
            if not (image.startswith("moby/buildkit:") and PINNED_IMAGE.fullmatch(image)):
                errors.append(
                    f"{name}: BuildKit image {image} is not moby/buildkit:<tag>@sha256:<digest>"
                )
            buildkit.setdefault(image, []).append(name)
        for value in SBOM_INPUT.findall(text):
            m = SBOM_PINNED.fullmatch(value)
            if not m or not PINNED_IMAGE.fullmatch(m.group(1)):
                errors.append(
                    f"{name}: sbom: {value} must be "
                    "generator=docker/buildkit-syft-scanner:<tag>@sha256:<digest>"
                )
            else:
                scanner.setdefault(m.group(1), []).append(name)
        for label in RUNNER_LABEL.findall(text):
            m = UBUNTU_LABEL.fullmatch(label)
            if not m:
                errors.append(f"{name}: runner {label} is not ubuntu-<YY.MM>[-arm]")
            else:
                ubuntu.setdefault(m.group(1), []).append(f"{name} {label}")
    for what, seen in (
        ("moby/buildkit", buildkit),
        ("buildkit-syft-scanner", scanner),
        ("postgres", postgres),
    ):
        if len(seen) > 1:
            errors.append(f"workflows use more than one {what} pin: {seen}")
    if len(ubuntu) > 1:
        errors.append(f"workflows mix Ubuntu runner releases: {ubuntu}")
    return errors


PACKAGE_MANAGER = re.compile(r"pnpm@\d+\.\d+\.\d+\+sha512\.[0-9a-f]{128}")


def _package_manager(package_json: str) -> object:
    try:
        manifest = json.loads(package_json)
    except ValueError:
        return None
    return manifest.get("packageManager") if isinstance(manifest, dict) else None


def package_manager_pin(package_json: str, path: str = "web/package.json") -> list[str]:
    """A package.json's packageManager names pnpm with its sha512 (hex, corepack's form)."""
    value = _package_manager(package_json)
    if not isinstance(value, str) or not PACKAGE_MANAGER.fullmatch(value):
        return [f"{path}: packageManager {value!r} is not pnpm@X.Y.Z+sha512.<128 hex digits>"]
    return []


def package_managers_agree(web_json: str, e2e_json: str) -> list[str]:
    """e2e/package.json is pinned like web/package.json, and to the same pnpm."""
    errors = package_manager_pin(e2e_json, "e2e/package.json")
    web, e2e = _package_manager(web_json), _package_manager(e2e_json)
    if not errors and web != e2e:
        errors.append(
            f"e2e/package.json: packageManager {e2e!r} differs from web/package.json's {web!r}"
        )
    return errors


def compose_version(server_version: str, example: str | None) -> list[str]:
    """deploy/compose/.env.example's BT_VERSION is the release this tree is.

    Between releases the packages carry a development version (X.Y.Z.devN),
    which is never published, and the example keeps naming the release it
    is heading for (or the last one); from the release commit on they agree.
    """
    if re.search(r"\.dev\d*$", server_version):
        return []
    if example != server_version:
        return [
            f"deploy/compose/.env.example BT_VERSION={example}, "
            f"packages/server/pyproject.toml is {server_version}: set it to {server_version}"
        ]
    return []


PEP440_SIMPLE = re.compile(r"(\d+\.\d+\.\d+)(?:(a|b|rc)(\d+))?(?:\.dev(\d+))?")
SEMVER_PRE = {"a": "alpha", "b": "beta", "rc": "rc"}


def semver(version: str) -> str | None:
    """npm's spelling of a PEP 440 X.Y.Z[{a,b,rc}N][.devN]: 0.1.0a1 -> 0.1.0-alpha.1."""
    m = PEP440_SIMPLE.fullmatch(version)
    if not m:
        return None
    release, pre, pre_n, dev = m.groups()
    parts = ([SEMVER_PRE[pre], pre_n] if pre else []) + (["dev", dev] if dev is not None else [])
    return release + ("-" + ".".join(parts) if parts else "")


def web_version(server_version: str, package_json: str) -> list[str]:
    """web/package.json's version is the server's, in semver (the UI ships in its wheel)."""
    want = semver(server_version)
    if want is None:
        return [f"packages/server/pyproject.toml: cannot spell version {server_version} in semver"]
    try:
        manifest = json.loads(package_json)
    except ValueError:
        manifest = None
    have = manifest.get("version") if isinstance(manifest, dict) else None
    if have != want:
        return [f"web/package.json version is {have!r}, expected {want!r} ({server_version})"]
    return []


def version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def admits(specifiers: str, version: str) -> bool:
    """PEP 440 check for plain release versions (X.Y.Z) and simple specifiers."""
    v = version_tuple(version)
    for spec in filter(None, (s.strip() for s in specifiers.split(","))):
        m = re.fullmatch(r"(===|==|!=|~=|<=|>=|<|>)\s*(\d+(?:\.\d+)*)(\.\*)?", spec)
        if not m:
            raise ValueError(f"unsupported specifier {spec!r}")
        op, raw, star = m.groups()
        w = version_tuple(raw)
        n = max(len(v), len(w))
        a, b = v + (0,) * (n - len(v)), w + (0,) * (n - len(w))  # 1.0 == 1.0.0
        if star:
            if op not in ("==", "!="):
                raise ValueError(f"unsupported specifier {spec!r}")
            ok = (a[: len(w)] == w) == (op == "==")
        elif op == "~=":
            ok = a >= b and a[: len(w) - 1] == w[: len(w) - 1]
        else:
            ok = {
                "===": raw == version,
                "==": a == b,
                "!=": a != b,
                "<=": a <= b,
                ">=": a >= b,
                "<": a < b,
                ">": a > b,
            }[op]
        if not ok:
            return False
    return True


def renovate_uv_constraint(renovate: str, uv: str) -> list[str]:
    """renovate.json constraints.uv pins the uv that required-version names.

    Renovate reads ``[tool.uv] required-version`` only from the pyproject.toml it
    is updating; for a dependency in packages/* it would run its newest uv, which
    the workspace refuses, and leave uv.lock stale.
    """
    try:
        constraint = json.loads(renovate).get("constraints", {}).get("uv")
    except (json.JSONDecodeError, AttributeError):
        return ["renovate.json: not a JSON object"]
    if constraint != f"=={uv}":
        return [f'renovate.json constraints.uv is {constraint!r}, expected "=={uv}"']
    return []


def uv_build_ranges(uv: str) -> list[str]:
    """Each packages/*/pyproject.toml [build-system] uv_build requirement admits uv."""
    errors: list[str] = []
    for path in sorted(ROOT.glob("packages/*/pyproject.toml")):
        rel = path.relative_to(ROOT)
        build = tomllib.loads(path.read_text(encoding="utf-8")).get("build-system", {})
        if build.get("build-backend") != "uv_build":
            continue
        reqs = [
            m.group(1)
            for r in build.get("requires", [])
            if (m := re.fullmatch(r"\s*uv[-_.]build\s*([^;]*?)\s*(?:;.*)?", r, re.I))
        ]
        if len(reqs) != 1:
            errors.append(f"{rel}: expected one uv_build requirement, got {reqs}")
            continue
        try:
            ok = admits(reqs[0], uv)
        except ValueError as exc:
            errors.append(f"{rel}: uv_build{reqs[0]}: {exc}")
            continue
        if not ok:
            errors.append(f"{rel}: uv_build{reqs[0]} does not admit required-version {uv}")
    return errors


def licence_text(
    dockerfile: str, copy: re.Pattern[str], rel: str, text: bytes | None, pinned: str | None
) -> list[str]:
    """The image copies the text; its comment names the pinned version and the file's sha256."""
    found = copy.findall(dockerfile)
    if len(found) != 1:
        return [
            f"Dockerfile: expected one COPY --chmod=644 {rel} under the comment "
            '"# licence text: <the pinned version\'s URL> sha256:<hex>" '
            f"(scripts/licence_texts.py), got {len(found)}"
        ]
    ((version, sha256),) = found
    errors: list[str] = []
    if pinned and version != pinned:
        errors.append(
            f"Dockerfile: the licence text URL of {rel} is for {version}, the pin is {pinned}; "
            f"set the URL to {pinned} and run scripts/licence_texts.py"
        )
    if text is None:
        errors.append(f"{rel} is missing; run scripts/licence_texts.py")
    elif hashlib.sha256(text).hexdigest() != sha256:
        errors.append(
            f"{rel} does not have the sha256 the Dockerfile gives; run scripts/licence_texts.py"
        )
    return errors


def deno_notices(dockerfile: str, notices: str | None) -> list[str]:
    """The generated Deno notices match the Deno pin, and the image ships them."""
    errors = []
    if DENO_NOTICES_COPY not in dockerfile.splitlines():
        errors.append(f"Dockerfile: expected the line {DENO_NOTICES_COPY!r}")
    deno = DENO_IMAGE.findall(dockerfile)
    if notices is None:
        errors.append(f"{DENO_NOTICES} is missing; run scripts/deno_notices.py")
    elif len(deno) == 1:
        found = DENO_NOTICES_VERSION.search(notices[:2000])
        made_for = found.group(1) if found else None
        if made_for != deno[0]:
            errors.append(
                f"{DENO_NOTICES} was generated for Deno {made_for}, the image has {deno[0]}; "
                "run scripts/deno_notices.py and commit the result"
            )
    return errors


def wheel_notices(dockerfile: str, notices: str | None, lock: dict[str, str]) -> list[str]:
    """Each wheel the notices were written for has that version in uv.lock; the image ships them.

    ``lock`` maps normalised package names to their locked versions.
    """
    errors = []
    if WHEEL_NOTICES_COPY not in dockerfile.splitlines():
        errors.append(f"Dockerfile: expected the line {WHEEL_NOTICES_COPY!r}")
    if notices is None:
        errors.append(f"{WHEEL_NOTICES} is missing; run scripts/wheel_notices.py")
        return errors
    wheels = WHEEL_LINE.findall(notices)
    if not wheels:
        errors.append(f"{WHEEL_NOTICES} names no wheel; run scripts/wheel_notices.py")
    for name, version in wheels:
        have = lock.get(normalize(name))
        if have != version:
            errors.append(
                f"{WHEEL_NOTICES} was written for {name} {version}, uv.lock has {have}: "
                "establish what that version compiles in, update WHEELS in "
                "scripts/wheel_notices.py, and run it"
            )
    return errors


def sidecar_tag_errors(tag: str, plugin: str | None) -> list[str]:
    """The sidecar tag is an exact -deno release whose major is the plugin's."""
    if not SIDECAR_TAG.fullmatch(tag):
        # No major to compare: report the form alone.
        return [f"deploy/versions.env: BGUTIL_IMAGE_TAG={tag} is not X.Y.Z-deno@sha256:<digest>"]
    if plugin and major(tag) != major(plugin):
        return [f"BGUTIL_IMAGE_TAG {tag} and {PLUGIN} {plugin}: major differs"]
    return []


def main() -> int:
    errors: list[str] = []
    pins = env_file(ROOT / "deploy/versions.env")
    tag = pins.get("BGUTIL_IMAGE_TAG")
    if not tag:
        print("deploy/versions.env: BGUTIL_IMAGE_TAG is missing")
        return 1

    # bgutil plugin: pyproject exact pin == uv.lock, and same major as the sidecar.
    server = toml("packages/server/pyproject.toml")["project"]
    plugin_pin = exact_pin(server.get("dependencies", []), PLUGIN)
    plugin = locked(PLUGIN)
    if plugin_pin is None:
        errors.append(f"packages/server/pyproject.toml: {PLUGIN} must be pinned exactly (==X)")
    if plugin is None:
        errors.append(f"uv.lock: {PLUGIN} is not locked")
    if plugin_pin and plugin and plugin_pin != plugin:
        errors.append(
            f"uv.lock has {PLUGIN} {plugin}, packages/server/pyproject.toml pins {plugin_pin}"
        )
    errors += sidecar_tag_errors(tag, plugin)

    # Copies of the sidecar tag.
    example = env_file(ROOT / "deploy/compose/.env.example").get("BGUTIL_IMAGE_TAG")
    if example != tag:
        errors.append(f"compose/.env.example BGUTIL_IMAGE_TAG={example}, expected {tag}")
    compose = (ROOT / "deploy/compose/compose.yaml").read_text(encoding="utf-8")
    m = re.search(r"\$\{BGUTIL_IMAGE_TAG:-([^}]+)\}", compose)
    if not m or m.group(1) != tag:
        errors.append(
            f"compose/compose.yaml ${{BGUTIL_IMAGE_TAG:-...}} default is {m and m.group(1)}, "
            f"expected {tag}"
        )

    # uv: required-version == the uv image the Dockerfile builds with.
    required = toml("pyproject.toml").get("tool", {}).get("uv", {}).get("required-version", "")
    rm = re.fullmatch(r"==\s*(\S+)", required)
    raw_dockerfile = (ROOT / "deploy/docker/Dockerfile").read_text(encoding="utf-8")
    dockerfile = strip_heredocs(raw_dockerfile)
    dm = re.search(r"^FROM ghcr\.io/astral-sh/uv:([^@\s]+)", dockerfile, re.M)
    if not rm:
        errors.append(f'pyproject.toml [tool.uv] required-version must be "==X", got {required!r}')
    if not dm:
        errors.append("Dockerfile: no FROM ghcr.io/astral-sh/uv:<tag> line")
    if rm and dm and rm.group(1) != dm.group(1):
        errors.append(
            f"pyproject.toml required-version =={rm.group(1)}, Dockerfile uv image {dm.group(1)}"
        )
    if rm:
        errors += uv_build_ranges(rm.group(1))
        errors += renovate_uv_constraint(
            (ROOT / "renovate.json").read_text(encoding="utf-8"), rm.group(1)
        )

    errors += dockerfile_pins(raw_dockerfile)
    notices_path = ROOT / DENO_NOTICES
    errors += deno_notices(
        dockerfile,
        notices_path.read_text(encoding="utf-8") if notices_path.is_file() else None,
    )
    notices_path = ROOT / WHEEL_NOTICES
    errors += wheel_notices(
        dockerfile,
        notices_path.read_text(encoding="utf-8") if notices_path.is_file() else None,
        {
            normalize(p["name"]): p["version"]
            for p in toml("uv.lock").get("package", [])
            if "version" in p
        },
    )
    workflows = {
        str(path.relative_to(ROOT)): path.read_text(encoding="utf-8")
        for path in sorted((ROOT / ".github/workflows").glob("*.y*ml"))
    }
    errors += workflow_pins(workflows)
    web_package = (ROOT / "web/package.json").read_text(encoding="utf-8")
    errors += package_manager_pin(web_package)
    errors += package_managers_agree(
        web_package, (ROOT / "e2e/package.json").read_text(encoding="utf-8")
    )
    deno_pin = DENO_IMAGE.search(dockerfile)
    for copy, rel, pinned in (
        (DENO_LICENCE_COPY, DENO_LICENCE, deno_pin and deno_pin.group(1)),
        (BGUTIL_LICENCE_COPY, BGUTIL_LICENCE, plugin_pin),
    ):
        path = ROOT / rel
        text = path.read_bytes() if path.is_file() else None
        errors += licence_text(dockerfile, copy, rel, text, pinned)

    # The server wheel pins the SDK it was built and tested with.
    sdk_version = toml("packages/sdk/pyproject.toml")["project"]["version"]
    sdk_pin = exact_pin(server.get("dependencies", []), "boardtape-sdk")
    if sdk_pin != sdk_version:
        errors.append(
            f"packages/server/pyproject.toml pins boardtape-sdk=={sdk_pin}, "
            f"packages/sdk is {sdk_version}"
        )
    errors += compose_version(
        server.get("version", ""),
        env_file(ROOT / "deploy/compose/.env.example").get("BT_VERSION"),
    )
    errors += web_version(
        server.get("version", ""), (ROOT / "web/package.json").read_text(encoding="utf-8")
    )

    if errors:
        print("pin drift:\n  " + "\n  ".join(errors))
        return 1
    ffmpeg = re.search(r"FFmpeg\.git#(\S+)", dockerfile)
    deno = DENO_IMAGE.search(dockerfile)
    syntax = SYNTAX_LINE.fullmatch(raw_dockerfile.split("\n", 1)[0])
    buildkit = sorted({i for t in workflows.values() for i in SETUP_BUILDX_PINNED.findall(t)})
    print(
        f"pins ok: {PLUGIN}={plugin}, BGUTIL_IMAGE_TAG={tag}, uv={dm and dm.group(1)}, "
        f"boardtape-sdk={sdk_version}, ffmpeg={ffmpeg and ffmpeg.group(1)}, "
        f"deno={deno and deno.group(1)}, "
        f"syntax={syntax and syntax.group(1).split('@')[0]}, "
        f"buildkit={[b.split('@')[0] for b in buildkit]}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
