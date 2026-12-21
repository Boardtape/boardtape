# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""*Update yt-dlp now*: a newer yt-dlp under the data directory (SRC-8, ADR-0005).

The bundled yt-dlp is the one in the server's own Python environment. When an
operator asks, :class:`Updater` installs the newest yt-dlp release from the
Python package index into ``<data_dir>/tools/yt-dlp/<version>/``, with the
newest bgutil PO-token plugin of the bundled plugin's major version. It is used
only once it has passed its self-test, and only while it is strictly newer
(PEP 440) than the bundled yt-dlp.

**When it contacts the network.** Only when the operator starts an update, and
only the package index, over HTTPS (SEC-5's exception). Boardtape never checks
for a newer yt-dlp by itself. A request is never redirected, and every file
must be a pure-Python wheel whose SHA-256 the index gives; it is checked
before the wheel is opened. ``development.package_index`` names another index,
for development and the browser tests; plain http is then allowed on that
index's own host only.

**What is installed.** A directory per version::

    tools/yt-dlp/
      active.json           {"version": "<the one in use>"}
      <version>/
        installed.json      what is in it, and when it passed its self-test
        yt-dlp              the launcher
        lib/                yt-dlp's wheel, and yt-dlp-ejs's when it needs another
        plugins/bgutil/     the PO-token plugin's wheel

yt-dlp's other requirements (``requests``, ``websockets`` and the rest) come
from the server's own environment: the launcher runs the server's Python with
``-I`` and puts ``lib`` first on ``sys.path``. A requirement that environment
does not meet stops the update, except for the challenge solver yt-dlp-ejs,
which yt-dlp pins exactly and which is pure Python: the version it needs is
installed beside it. The launcher passes ``--no-plugin-dirs --plugin-dirs
<version>/plugins``, so yt-dlp loads that directory's PO-token plugin and not
the bundled one (the job's ``HOME`` is empty, so nothing else is lost).

**The self-test,** before anything is used: the launcher must print the
version it was installed as, and yt-dlp and the plugin must import, from that
directory, with no network. A version that fails it is deleted, and the one in
use stays.

**Generations.** A successful update makes the new version the one in use and
keeps the version it replaces, if any, as the previous generation; older ones
are deleted. ``supersede`` runs at startup: when the image's yt-dlp is as new
as the one in use or newer, it is deactivated and every installed version is
deleted. Each update and each supersession is written to the audit log by
the caller.

``configure`` tells this module where the tools directory is; the server does
it at startup. Without it (as in most tests) only the bundled yt-dlp exists.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import email.parser
import hashlib
import json
import os
import shutil
import signal
import stat
import sys
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Final, Literal
from urllib.parse import urljoin, urlsplit

import httpx
from packaging.markers import default_environment
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.tags import Tag, sys_tags
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from .argv import subprocess_env
from .versions import PLUGIN_PACKAGE, SOLVER_PACKAGE, package_version

__all__ = [
    "PYPI",
    "TOOLS_DIR",
    "YTDLP_PACKAGE",
    "Installed",
    "Outcome",
    "UpdateError",
    "Updater",
    "active",
    "bundled_version",
    "configure",
    "configured_root",
    "effective",
    "installed_for",
    "supersede",
]

#: The Python package index, in its simple API (PEP 503, PEP 691).
PYPI: Final = "https://pypi.org/simple/"
#: Below the data directory.
TOOLS_DIR: Final = Path("tools") / "yt-dlp"
YTDLP_PACKAGE: Final = "yt-dlp"
ACTIVE: Final = "active.json"
MANIFEST: Final = "installed.json"
LAUNCHER: Final = "yt-dlp"
#: An update builds the new version in a directory whose name starts with this.
STAGING: Final = ".staging-"

#: PEP 691's JSON form of a project page.
_JSON_TYPE: Final = "application/vnd.pypi.simple.v1+json"
#: A project page larger than this is refused.
MAX_PAGE_BYTES: Final = 16 * 1024 * 1024
#: A wheel larger than this is refused, and so is one that unpacks to more than
#: ``MAX_UNPACKED_BYTES``.
MAX_WHEEL_BYTES: Final = 64 * 1024 * 1024
MAX_UNPACKED_BYTES: Final = 256 * 1024 * 1024
#: Seconds for one request to the index.
REQUEST_TIMEOUT: Final = 60.0
#: Seconds the self-test's programs have, each. yt-dlp's first start is slow.
SELF_TEST_TIMEOUT: Final = 60.0

_REINSTALL_HINT = "Wait for the next Boardtape image, which brings a newer yt-dlp."

#: What the self-test imports, as the image's smoke test does.
_SELF_TEST = """\
import importlib.metadata as md, json, sys
lib, plugins = sys.argv[1:3]
sys.path[0:0] = [lib, plugins]
import yt_dlp
import yt_dlp_plugins.extractor.getpot_bgutil
import yt_dlp_plugins.extractor.getpot_bgutil_http as http
names = ("yt-dlp", "yt-dlp-ejs", "bgutil-ytdlp-pot-provider")
versions = {}
for name in names:
    try:
        versions[name] = md.version(name)
    except md.PackageNotFoundError:
        pass
print(json.dumps({"versions": versions, "files": [yt_dlp.__file__, http.__file__]}))
"""


class UpdateError(Exception):
    """Why an update did not happen; nothing was changed."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        hint: str | None = None,
        retryable: bool = False,
        status: int = 409,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.retryable = retryable
        #: The HTTP status a route answers with: 409 for a refusal, 502 for the index.
        self.status = status


@dataclass(frozen=True)
class Installed:
    """One installed version: what ``installed.json`` says of it."""

    version: str
    directory: Path
    #: When it passed its self-test, aware.
    installed_at: dt.datetime
    #: Each package in it, by name, with its version: yt-dlp and the plugin, and
    #: yt-dlp-ejs when it needed another.
    packages: Mapping[str, str] = field(default_factory=dict)

    @property
    def executable(self) -> Path:
        return self.directory / LAUNCHER


@dataclass(frozen=True)
class Outcome:
    """What an update did."""

    #: ``installed``, ``not_newer`` (the index has nothing newer than the
    #: bundled yt-dlp) or ``current`` (the newest is already in use).
    outcome: Literal["installed", "not_newer", "current"]
    #: The newest release on the index.
    newest: str
    bundled: str | None
    #: The yt-dlp now in use: the new one, or what was used before.
    used: str | None
    #: The version it replaced, kept as the previous generation.
    replaced: str | None = None
    installed: Installed | None = None


# ----------------------------------------------------------------- where it is

_root: Path | None = None


def configure(root: Path | None) -> None:
    """Where the tools directory is, ``<data_dir>/tools/yt-dlp``; None for none."""
    global _root
    _root = Path(os.path.abspath(root)) if root is not None else None


def configured_root() -> Path | None:
    return _root


def bundled_version() -> str | None:
    """The yt-dlp in the server's own environment, which the image bundles."""
    return package_version(YTDLP_PACKAGE)


def _version(text: object) -> Version | None:
    if not isinstance(text, str):
        return None
    try:
        return Version(text)
    except InvalidVersion:
        return None


def _newer(version: str, than: str | None) -> bool:
    mine, other = _version(version), _version(than)
    return mine is not None and other is not None and mine > other


def _read_json(path: Path) -> Any:
    try:
        with path.open("rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None
            return json.loads(file.read(1024 * 1024))
    except (OSError, ValueError):
        return None


def _manifest(directory: Path) -> Installed | None:
    data = _read_json(directory / MANIFEST)
    if not isinstance(data, dict):
        return None
    version, at, packages = data.get("version"), data.get("installed_at"), data.get("packages")
    if (
        _version(version) is None
        or directory.name != version
        or not isinstance(at, str)
        or not isinstance(packages, dict)
        or packages.get(YTDLP_PACKAGE) != version
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in packages.items())
    ):
        return None
    try:
        installed_at = dt.datetime.fromisoformat(at)
    except ValueError:
        return None
    if installed_at.tzinfo is None:
        return None
    found = Installed(str(version), directory, installed_at, dict(packages))
    launcher = found.executable
    if not (launcher.is_file() and os.access(launcher, os.X_OK)):
        return None
    return found


def active(root: Path | None = None) -> Installed | None:
    """The version ``active.json`` names, if it is installed whole; whether newer or not."""
    root = root or _root
    if root is None:
        return None
    data = _read_json(root / ACTIVE)
    version = data.get("version") if isinstance(data, dict) else None
    if _version(version) is None or "/" in str(version) or str(version).startswith("."):
        return None
    return _manifest(root / str(version))


def effective(root: Path | None = None) -> Installed | None:
    """The installed version to use instead of the bundled one, or None.

    One that passed its self-test (it has a manifest) and is strictly newer
    than the bundled yt-dlp. With no bundled yt-dlp to compare, none.
    """
    found = active(root)
    if found is None or not _newer(found.version, bundled_version()):
        return None
    return found


def installed_for(executable: Path | None, root: Path | None = None) -> Installed | None:
    """The installed version whose launcher ``executable`` is, or None."""
    root = root or _root
    if executable is None or root is None or executable.name != LAUNCHER:
        return None
    directory = executable.parent
    if directory.parent != root:
        return None
    return _manifest(directory)


# ----------------------------------------------------------------- the index


@dataclass(frozen=True)
class _Wheel:
    name: str
    version: Version
    filename: str
    url: str
    sha256: str


def _allowed(url: str, index: str) -> bool:
    """https anywhere; http only on the index's own host, when the index is http."""
    parts, home = urlsplit(url), urlsplit(index)
    if parts.username is not None or parts.password is not None or not parts.hostname:
        return False
    if parts.scheme == "https":
        return True
    return parts.scheme == "http" and home.scheme == "http" and parts.netloc == home.netloc


def _pure(tags: frozenset[Tag], supported: frozenset[Tag]) -> bool:
    return any(t.abi == "none" and t.platform == "any" and t in supported for t in tags)


def _python_ok(requires: object) -> bool:
    if not requires:
        return True
    if not isinstance(requires, str):
        return False
    try:
        return default_environment()["python_full_version"] in SpecifierSet(requires)
    except InvalidSpecifier:
        return False


class _Index:
    """A PEP 691 simple index, read over one client that never follows a redirect."""

    def __init__(self, url: str, client: httpx.AsyncClient) -> None:
        self.url = url if url.endswith("/") else url + "/"
        self.client = client
        self._supported = frozenset(sys_tags())

    def _unreachable(self, what: str, why: str) -> UpdateError:
        return UpdateError(
            "yt_dlp.index_unavailable",
            f"The package index did not give {what}: {why}",
            hint="Check that this server can reach pypi.org over HTTPS, then try again.",
            retryable=True,
            status=502,
        )

    async def _get(self, url: str, what: str, limit: int, accept: str) -> bytes:
        if not _allowed(url, self.url):
            raise self._unreachable(what, f"{url} is not an HTTPS address")
        try:
            async with self.client.stream(
                "GET", url, headers={"Accept": accept}, follow_redirects=False
            ) as answer:
                if answer.is_redirect:
                    raise self._unreachable(
                        what, f"it redirected to {answer.headers.get('location')}"
                    )
                if answer.status_code != 200:
                    raise self._unreachable(what, f"it answered {answer.status_code}")
                size = int(answer.headers.get("content-length") or 0)
                if size > limit:
                    raise self._unreachable(what, f"it is larger than {limit >> 20} MiB")
                body = bytearray()
                async for chunk in answer.aiter_bytes():
                    body += chunk
                    if len(body) > limit:
                        raise self._unreachable(what, f"it is larger than {limit >> 20} MiB")
                return bytes(body)
        except httpx.HTTPError as exc:
            raise self._unreachable(what, type(exc).__name__) from None

    async def wheels(self, project: str) -> list[_Wheel]:
        """Every pure-Python, final, unyanked wheel of ``project`` this Python can run."""
        name = canonicalize_name(project)
        page = urljoin(self.url, f"{name}/")
        body = await self._get(page, f"the releases of {project}", MAX_PAGE_BYTES, _JSON_TYPE)
        try:
            data = json.loads(body)
            files = data["files"]
            if not isinstance(files, list):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            raise self._unreachable(
                f"the releases of {project}", "its answer is not PEP 691 JSON"
            ) from None
        found: list[_Wheel] = []
        for entry in files:
            if not isinstance(entry, dict) or entry.get("yanked"):
                continue
            filename, url, hashes = entry.get("filename"), entry.get("url"), entry.get("hashes")
            if not (
                isinstance(filename, str) and isinstance(url, str) and isinstance(hashes, dict)
            ):
                continue
            sha256 = hashes.get("sha256")
            if not isinstance(sha256, str) or len(sha256) != 64:
                continue
            try:
                wheel_name, version, _build, tags = parse_wheel_filename(filename)
            except (InvalidWheelFilename, InvalidVersion):
                continue
            if wheel_name != name or version.is_prerelease or version.is_devrelease:
                continue
            if not _pure(tags, self._supported) or not _python_ok(entry.get("requires-python")):
                continue
            found.append(_Wheel(name, version, filename, urljoin(page, url), sha256.lower()))
        return sorted(found, key=lambda w: w.version, reverse=True)

    async def download(self, wheel: _Wheel, into: Path) -> Path:
        """The wheel, in ``into``, once its SHA-256 matches the index's."""
        body = await self._get(wheel.url, wheel.filename, MAX_WHEEL_BYTES, "*/*")
        if hashlib.sha256(body).hexdigest() != wheel.sha256:
            raise UpdateError(
                "yt_dlp.hash_mismatch",
                f"{wheel.filename} from the package index is not the file the index describes.",
                hint="Try again later. If it goes on, report it to the Boardtape project.",
                retryable=True,
                status=502,
            )
        path = into / PurePosixPath(wheel.filename).name
        path.write_bytes(body)
        return path


# ----------------------------------------------------------------- wheels on disk


def _unpack(wheel: Path, into: Path) -> None:
    """Every regular file of ``wheel`` under ``into``, never outside it; no ``.data``."""
    total = 0
    with zipfile.ZipFile(wheel) as archive:
        for member in archive.infolist():
            name = PurePosixPath(member.filename)
            if member.is_dir():
                continue
            mode = member.external_attr >> 16
            if (
                name.is_absolute()
                or ".." in name.parts
                or "\\" in member.filename
                or stat.S_IFMT(mode) not in (0, stat.S_IFREG)  # a link, say
            ):
                raise UpdateError(
                    "yt_dlp.bad_wheel",
                    f"{wheel.name} holds a file Boardtape will not unpack: {member.filename}",
                    hint=_REINSTALL_HINT,
                )
            if name.parts[0].endswith(".data"):
                continue  # scripts, manual pages and shell completions: not needed
            total += member.file_size
            if total > MAX_UNPACKED_BYTES:
                raise UpdateError(
                    "yt_dlp.bad_wheel",
                    f"{wheel.name} unpacks to more than {MAX_UNPACKED_BYTES >> 20} MiB.",
                    hint=_REINSTALL_HINT,
                )
            target = into.joinpath(*name.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, target.open("wb") as out:
                shutil.copyfileobj(source, out)


def _requirements(wheel: Path) -> list[Requirement]:
    """What ``wheel`` requires with its ``default`` extra, on this Python."""
    with zipfile.ZipFile(wheel) as archive:
        names = [n for n in archive.namelist() if n.count("/") == 1]
        metadata = next((n for n in names if n.endswith(".dist-info/METADATA")), None)
        if metadata is None:
            raise UpdateError(
                "yt_dlp.bad_wheel", f"{wheel.name} has no METADATA.", hint=_REINSTALL_HINT
            )
        text = archive.read(metadata).decode("utf-8", "replace")
    message = email.parser.Parser().parsestr(text, headersonly=True)
    found: list[Requirement] = []
    for line in message.get_all("Requires-Dist") or []:
        try:
            requirement = Requirement(line)
        except InvalidRequirement:
            raise UpdateError(
                "yt_dlp.bad_wheel",
                f"{wheel.name} has a requirement Boardtape cannot read: {line}",
                hint=_REINSTALL_HINT,
            ) from None
        marker = requirement.marker
        if marker is None or marker.evaluate({"extra": "default"}):
            found.append(requirement)
    return found


def _quoted(text: str) -> str:
    """``text`` as one shell word that is also a Python string literal: always quoted."""
    return "'" + text.replace("'", "'\"'\"'") + "'"


def _launcher(directory: Path) -> Path:
    """The ``yt-dlp`` of ``directory``: the server's Python, isolated, with its own code first.

    It finds ``lib`` and ``plugins`` beside itself, so it runs from wherever its
    directory is: the self-test runs it before the directory is moved into place.
    """
    python = sys.executable
    if not python or any(c in python for c in "\\\n\r"):
        raise UpdateError(
            "yt_dlp.no_python",
            "The server's own Python has a path the launcher cannot name.",
            hint="Run Boardtape from a Python whose path has no backslash or line break.",
        )
    # A shell script that Python also reads: sh runs the second line, which
    # starts the server's Python on this file; Python reads that line as a
    # string. A shebang naming Python would break on a path with spaces, or a
    # long one.
    text = (
        "#!/bin/sh\n"
        f'"exec" {_quoted(python)} "-I" "$0" "$@"\n'
        "# Written by Boardtape's Update yt-dlp now (SRC-8): the yt-dlp of this\n"
        "# directory, with the PO-token plugin beside it and no other plugin.\n"
        "import os, sys\n"
        "here = os.path.dirname(os.path.realpath(__file__))\n"
        "sys.path.insert(0, os.path.join(here, 'lib'))\n"
        "sys.argv[1:1] = ['--no-plugin-dirs', '--plugin-dirs', os.path.join(here, 'plugins')]\n"
        "from yt_dlp import main\n"
        "main()\n"
    )
    path = directory / LAUNCHER
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


async def _output(args: list[str], env: dict[str, str], cwd: str) -> tuple[int | None, str]:
    """A program's exit code (None if it did not end in time) and its stdout."""
    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
    except OSError:
        return None, ""
    try:
        async with asyncio.timeout(SELF_TEST_TIMEOUT):
            stdout, _ = await process.communicate()
    except TimeoutError:
        return None, ""
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
    return process.returncode, stdout.decode("utf-8", "replace")


def _self_test_failed(why: str) -> UpdateError:
    return UpdateError(
        "yt_dlp.self_test_failed",
        f"The new yt-dlp failed its self-test, so it is not used: {why}",
        hint="The yt-dlp in use is unchanged. Try again after the next yt-dlp release, "
        "or wait for the next Boardtape image.",
    )


async def _self_test(directory: Path, packages: Mapping[str, str]) -> None:
    """The launcher says its version, and yt-dlp and the plugin import from ``directory``."""
    version = packages[YTDLP_PACKAGE]
    with tempfile.TemporaryDirectory(prefix="boardtape-self-test-") as cwd:
        env = subprocess_env(Path(cwd), os.environ)
        code, out = await _output(
            [str(directory / LAUNCHER), "--ignore-config", "--version"], env, cwd
        )
        said = out.strip().splitlines()[0].strip() if out.strip() else ""
        if code != 0 or _version(said) != Version(version):
            raise _self_test_failed(
                f"it did not say its version {version}"
                + (f" (it said {said!r})" if said and code == 0 else "")
            )
        code, out = await _output(
            [
                sys.executable,
                "-I",
                "-c",
                _SELF_TEST,
                str(directory / "lib"),
                str(directory / "plugins" / "bgutil"),
            ],
            env,
            cwd,
        )
    try:
        found = json.loads(out.strip().splitlines()[-1]) if code == 0 else None
    except (ValueError, IndexError):
        found = None
    if not isinstance(found, dict):
        raise _self_test_failed("yt-dlp or its PO-token plugin did not import")
    files = [Path(f) for f in found.get("files", []) if isinstance(f, str)]
    if len(files) != 2 or not all(f.is_relative_to(directory) for f in files):
        raise _self_test_failed("yt-dlp or its PO-token plugin was not the one just installed")
    versions = found.get("versions", {})
    for name, wanted in packages.items():
        if versions.get(name) != wanted:
            raise _self_test_failed(f"{name} {versions.get(name)} imported, not {wanted}")


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    """``data`` at ``path``, replacing it whole or not at all."""
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _delete(directory: Path) -> None:
    shutil.rmtree(directory, ignore_errors=True)


def _generations(root: Path) -> list[Path]:
    """Every installed version's directory, and what an interrupted update left."""
    return [
        p
        for p in root.iterdir()
        if p.is_dir() and (_version(p.name) is not None or p.name.startswith(STAGING))
    ]


# ----------------------------------------------------------------- the update


class Updater:
    """*Update yt-dlp now*, one at a time, into ``root`` (``<data_dir>/tools/yt-dlp``)."""

    def __init__(
        self,
        root: Path,
        index_url: str = PYPI,
        *,
        client: Callable[[], httpx.AsyncClient] | None = None,
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        self.root = Path(os.path.abspath(root))
        self.index_url = index_url
        self._client = client or (
            lambda: httpx.AsyncClient(
                timeout=REQUEST_TIMEOUT,
                follow_redirects=False,
                headers={"User-Agent": "Boardtape (Update yt-dlp now)"},
            )
        )
        self._clock = clock
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self._lock.locked()

    async def update(self) -> Outcome:
        """Install the newest yt-dlp if it is newer than both the bundled one and the one in use."""
        if self._lock.locked():
            raise UpdateError(
                "yt_dlp.update_running",
                "An update of yt-dlp is already running.",
                hint="Wait for it to finish, then check again.",
                retryable=True,
            )
        async with self._lock, self._client() as client:
            return await self._update(_Index(self.index_url, client))

    async def _update(self, index: _Index) -> Outcome:
        bundled = bundled_version()
        current = active(self.root)
        used = current.version if current and _newer(current.version, bundled) else bundled
        releases = await index.wheels(YTDLP_PACKAGE)
        if not releases:
            raise index._unreachable(
                "the releases of yt-dlp", "it lists no wheel this server can use"
            )
        newest = releases[0]
        if not _newer(str(newest.version), bundled):
            return Outcome("not_newer", str(newest.version), bundled, used)
        if current is not None and _version(current.version) == newest.version:
            return Outcome("current", str(newest.version), bundled, used)
        plugin = await self._plugin(index)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        for leftover in self.root.iterdir():
            if leftover.is_dir() and leftover.name.startswith(STAGING):
                await asyncio.to_thread(
                    _delete, leftover
                )  # from an update the server did not finish
        staging = Path(tempfile.mkdtemp(prefix=STAGING, dir=self.root))
        try:
            installed = await self._install(index, newest, plugin, staging)
        except BaseException:
            await asyncio.to_thread(_delete, staging)
            raise
        replaced = current.version if current is not None else None
        target = self.root / installed.version
        await asyncio.to_thread(_delete, target)  # left by an update the server did not finish
        os.replace(staging, target)
        _write_json(self.root / ACTIVE, {"version": installed.version})
        for directory in _generations(self.root):
            if directory.name not in {installed.version, replaced}:
                await asyncio.to_thread(_delete, directory)
        final = _manifest(target)
        assert final is not None  # written whole above
        return Outcome("installed", installed.version, bundled, installed.version, replaced, final)

    async def _plugin(self, index: _Index) -> _Wheel:
        """The newest PO-token plugin of the bundled plugin's major version."""
        bundled = _version(package_version(PLUGIN_PACKAGE))
        if bundled is None:
            raise UpdateError(
                "yt_dlp.no_plugin",
                f"{PLUGIN_PACKAGE} is not installed with Boardtape, so the update does not "
                "know which major version of it the PO-token sidecar needs.",
                hint="Boardtape's image has it; on a bare-metal install, install Boardtape again.",
            )
        same_major = [
            w for w in await index.wheels(PLUGIN_PACKAGE) if w.version.major == bundled.major
        ]
        if not same_major:
            raise index._unreachable(
                f"a {PLUGIN_PACKAGE} {bundled.major}.x", "it lists no wheel this server can use"
            )
        return same_major[0]

    async def _install(
        self, index: _Index, ytdlp: _Wheel, plugin: _Wheel, staging: Path
    ) -> Installed:
        downloads = staging / ".downloads"
        downloads.mkdir()
        wheel = await index.download(ytdlp, downloads)
        packages = {YTDLP_PACKAGE: str(ytdlp.version), PLUGIN_PACKAGE: str(plugin.version)}
        extra: list[_Wheel] = []
        for requirement in _requirements(wheel):
            name = canonicalize_name(requirement.name)
            have = package_version(name)
            if have is not None and requirement.specifier.contains(have, prereleases=True):
                continue
            if name != SOLVER_PACKAGE:
                raise UpdateError(
                    "yt_dlp.needs_newer_boardtape",
                    f"yt-dlp {ytdlp.version} needs {requirement}, and this installation of "
                    f"Boardtape has {f'{name} {have}' if have else f'no {name}'}.",
                    hint=_REINSTALL_HINT,
                )
            fits = [
                w
                for w in await index.wheels(name)
                if requirement.specifier.contains(w.version, prereleases=False)
            ]
            if not fits:
                raise UpdateError(
                    "yt_dlp.needs_newer_boardtape",
                    f"yt-dlp {ytdlp.version} needs {requirement}, which the package index "
                    "has no wheel of for this server.",
                    hint=_REINSTALL_HINT,
                )
            extra.append(fits[0])
            packages[name] = str(fits[0].version)
        # Off the event loop: a wheel holds hundreds of files.
        await asyncio.to_thread(_unpack, wheel, staging / "lib")
        for each in extra:
            await asyncio.to_thread(_unpack, await index.download(each, downloads), staging / "lib")
        bgutil = await index.download(plugin, downloads)
        await asyncio.to_thread(_unpack, bgutil, staging / "plugins" / "bgutil")
        await asyncio.to_thread(_delete, downloads)
        _launcher(staging)
        await _self_test(staging, packages)
        installed_at = self._clock()
        _write_json(
            staging / MANIFEST,
            {
                "version": str(ytdlp.version),
                "installed_at": installed_at.isoformat(),
                "packages": packages,
            },
        )
        return Installed(str(ytdlp.version), self.root / str(ytdlp.version), installed_at, packages)


# ----------------------------------------------------------------- supersession


async def supersede(root: Path | None = None) -> Installed | None:
    """At startup: deactivate and delete an installed yt-dlp the bundled one has caught up with.

    Returns the version deactivated, for the audit log; None when there was
    nothing to do. A version in use that is still newer is left alone.
    """
    root = root or _root
    if root is None or not root.is_dir():
        return None
    found = active(root)
    if found is not None and _newer(found.version, bundled_version()):
        return None
    (root / ACTIVE).unlink(missing_ok=True)
    for directory in _generations(root):
        await asyncio.to_thread(_delete, directory)
    return found
