# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""SRC-4: no cookie value, PO token or proxy password from a download reaches a published file.

The job log, the server's log, the database and yt-dlp's ``.info.json`` are
searched elsewhere (``test_youtube_settings.py``, ``test_secrets_in_output.py``,
``test_youtube_infojson.py``). This file searches what is left: every file a
YouTube download is published as.

The real pipeline runs end to end, with the built-in YouTube source
configured with a cookie file and a proxy with a user name and password, and
the setlist plugin that turns the recording's own chapters into a tracklist,
so that a CUE sheet and chapters are published too. yt-dlp is the stand-in of
``test_youtube_runner.py``, wrapped by ``WRAPPER``, which then does what the
real yt-dlp can do with the credentials it was given: it writes the cookie
values, a PO token in each format's URL and the proxy's credentials into the
``.info.json``, beside the title, the description and the chapters that
Boardtape reads from it. It also leaves a real, tagged ``.m4a`` and a real
JPEG thumbnail, so the download can be published.

Once the performance is published, every file below the library's root,
hidden ones included, is searched for each secret, plain and in the
encodings a value is commonly written in (``encoded``): its name, its bytes,
and for the ``.m4a`` its decoded tags and chapters. The stand-in's own cookie
value and PO token, which it always prints, are searched for too. Nothing
here contacts the network. All data is synthetic, and the configured secret
values are random for each run.
"""

from __future__ import annotations

import base64
import io
import json
import os
import secrets
import shlex
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from urllib.parse import quote, quote_plus

import httpx
import pytest
from mutagen.mp4 import MP4
from PIL import Image
from pipeline_harness import PLUGINS, clear, make_worker, make_world, wait_for
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_youtube_runner import FAST, STAND_IN, runs

from boardtape.builtin.setlist_youtube import YouTubeChapters
from boardtape.builtin.source_youtube import YouTubeSource
from boardtape.builtin.source_youtube.credentials import cookie_values
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import PerformanceState, PluginInstance, PluginKind
from boardtape.jobs.redact import REDACTOR
from boardtape.media.probe import probe
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape.secrets import SecretsKey, set_secret
from boardtape_sdk import SourceKind, SourceRef
from boardtape_sdk.testing import synthetic_m4a

pytestmark = [
    pytest.mark.ffmpeg,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups"),
]

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")

VIDEO_ID = "BTsrc4leak1"
URL = f"https://www.youtube.com/watch?v={VIDEO_ID}"
DURATION_MS = 8000
TITLE = "Synthetic Artist - Synthetic Secretless Set"
CHAPTERS = ("Synthetic One - First Tune", "Synthetic Two - Second Tune")
PROXY_USER = "synthetic-dj"

#: What the stand-in itself always writes into its ``.info.json`` and prints:
#: its own cookie value and PO token (``fixtures/ytdlp/stand_in.py``).
STAND_IN_COOKIE = "SyntheticCookieValue42"
STAND_IN_POT = "SyntheticPoToken0123456789abcdef"

#: Runs the stand-in yt-dlp, then, for each run that writes an ``.info.json``
#: (the metadata run, ``--skip-download``, and the download), does what the
#: real yt-dlp can: writes the credentials it was given into it, beside the
#: plan's metadata. For a download it leaves a real ``.m4a`` and JPEG in place
#: of the stand-in's placeholder bytes. It keeps a copy of each ``.info.json``
#: as written, before Boardtape scrubs it, outside the job's directory, for the
#: test to check that the secrets were fed in.
WRAPPER = r"""
import base64, json, os, shutil, subprocess, sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

bin_dir = Path(sys.argv[1])
argv = sys.argv[2:]
plan = json.loads((bin_dir / "plan.json").read_text(encoding="utf-8"))
code = subprocess.run([sys.executable, "-I", plan["stand_in"], str(bin_dir), *argv]).returncode


def value_after(option, prefix=""):
    for index, arg in enumerate(argv[:-1]):
        if arg == option and argv[index + 1].startswith(prefix):
            return argv[index + 1][len(prefix):]
    return None


if code != 0 or "--" not in argv or {"--version", "--flat-playlist"} & set(argv):
    sys.exit(code)
download = "--skip-download" not in argv

url = argv[argv.index("--") + 1]
video_id = parse_qs(urlsplit(url).query)["v"][0]
home = Path(value_after("-P", "home:") or os.getcwd())
if download:
    shutil.copyfile(plan["audio"], home / f"{video_id}.m4a")
    shutil.copyfile(plan["cover"], home / f"{video_id}.jpg")

# The cookies yt-dlp was handed, as it sends and records them.
pairs = []
cookie_file = value_after("--cookies")
lines = Path(cookie_file).read_text(encoding="utf-8").splitlines() if cookie_file else []
for line in lines:
    fields = line.split("\t")
    if line and not line.startswith("#") and len(fields) == 7:
        pairs.append(f"{fields[5]}={fields[6]}")
cookie = "; ".join(pairs)
# The proxy, as yt-dlp was handed it, and as a header with its credentials.
proxy = os.environ.get("all_proxy", "")
credentials = urlsplit(proxy)
basic = base64.b64encode(
    f"{unquote(credentials.username or '')}:{unquote(credentials.password or '')}".encode()
).decode()
pot = plan["pot"]
headers = {
    "Cookie": cookie,
    "Proxy-Authorization": f"Basic {basic}",
    "User-Agent": "synthetic",
}
media_url = (
    "https://rr1---sn-synthetic.googlevideo.invalid/videoplayback"
    f"?id={video_id}&pot={pot}&ip=0.0.0.0"
)

info_path = home / f"{video_id}.info.json"
info = json.loads(info_path.read_text(encoding="utf-8"))
info.update(plan["metadata"])
fmt = {
    "format_id": info.get("format_id", "140"),
    "url": media_url,
    "ext": "m4a",
    "acodec": "mp4a.40.2",
    "vcodec": "none",
    "cookies": cookie,
    "http_headers": headers,
}
info.update(
    url=media_url,
    cookies=cookie,
    http_headers=headers,
    formats=[fmt],
    requested_formats=[fmt],
    requested_downloads=[{**fmt, "filepath": str(home / f"{video_id}.m4a")}],
)
text = json.dumps(info)
info_path.write_text(text, encoding="utf-8")
kind = "download" if download else "metadata"
(bin_dir / f"fed.{kind}.info.json").write_text(text, encoding="utf-8")
sys.exit(0)
"""


# ---------------------------------------------------------------- the secrets


def synthetic(label: str) -> str:
    """A secret value for this run only: random, so no secret-shaped text is committed."""
    return f"src4-{label}-{secrets.token_hex(10)}"


def encoded(value: str) -> dict[str, bytes]:
    """``value`` in each form it could be written to a file in, by the form's name.

    A form that gives the same bytes as one before it, such as the URL-encoded
    form of a value with nothing to encode, is left out.
    """
    raw = value.encode()
    forms = {
        "plain": raw,
        "URL-encoded": quote(value, safe="").encode(),
        "form-encoded": quote_plus(value).encode(),
        "base64": base64.b64encode(raw).rstrip(b"="),
        "base64url": base64.urlsafe_b64encode(raw).rstrip(b"="),
        "hex": raw.hex().encode(),
        "UTF-16LE": value.encode("utf-16-le"),
        "UTF-16BE": value.encode("utf-16-be"),
    }
    unique: dict[str, bytes] = {}
    for name, needle in forms.items():
        if needle not in unique.values():
            unique[name] = needle
    return unique


class Secrets:
    """The run's secrets, by name, each searched for in every form ``encoded`` gives."""

    def __init__(self) -> None:
        self.cookie_sid = synthetic("cookie-sapisid")
        self.cookie_psid = synthetic("cookie-3psid")
        self.pot = synthetic("po-token")
        self.password = synthetic("proxy") + " p@ss/word"
        self.cookies = (
            "# Netscape HTTP Cookie File\n"
            f".youtube.com\tTRUE\t/\tTRUE\t2000000000\tSAPISID\t{self.cookie_sid}\n"
            f".youtube.com\tTRUE\t/\tTRUE\t2000000000\t__Secure-3PSID\t{self.cookie_psid}\n"
        )
        self.by_name: dict[str, str] = {
            "SAPISID cookie value": self.cookie_sid,
            "__Secure-3PSID cookie value": self.cookie_psid,
            "PO token": self.pot,
            "proxy password": self.password,
            "proxy credentials": f"{PROXY_USER}:{self.password}",
            "the stand-in's cookie value": STAND_IN_COOKIE,
            "the stand-in's PO token": STAND_IN_POT,
        }

    def forms(self) -> Iterator[tuple[str, bytes]]:
        for name, value in self.by_name.items():
            for form, needle in encoded(value).items():
                yield f"{name} ({form})", needle


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'boardtape.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url)
    try:
        await migrate.upgrade_async(engine)
        await clear(engine)
        yield engine
        await clear(engine)
    finally:
        await engine.dispose()


def downloaded_m4a() -> bytes:
    """A real ``.m4a``, tagged as yt-dlp's ``--embed-metadata`` tags one, with no secret."""
    out = io.BytesIO(synthetic_m4a(DURATION_MS))
    mp4 = MP4(out)
    if mp4.tags is None:
        mp4.add_tags()
    assert mp4.tags is not None
    mp4.tags["\xa9nam"] = [TITLE]
    mp4.tags["\xa9ART"] = ["Synthetic Uploader"]
    mp4.tags["\xa9cmt"] = [URL]
    mp4.tags["desc"] = ["A synthetic recording for tests."]
    out.seek(0)
    mp4.save(out)
    return out.getvalue()


def thumbnail_jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 36), (40, 120, 200)).save(out, format="JPEG")
    return out.getvalue()


def make_wrapped_stand_in(bin_dir: Path, run: Secrets) -> Path:
    """A ``yt-dlp`` that runs ``WRAPPER`` around the stand-in, recording into ``bin_dir``."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "audio.m4a").write_bytes(downloaded_m4a())
    (bin_dir / "cover.jpg").write_bytes(thumbnail_jpeg())
    (bin_dir / "wrapper.py").write_text(WRAPPER, encoding="utf-8")
    metadata = {
        "title": TITLE,
        "duration": DURATION_MS / 1000,
        "description": "A synthetic recording for tests.\n0:00 First Tune\n0:04 Second Tune",
        "chapters": [
            {"start_time": 0, "end_time": 4, "title": CHAPTERS[0]},
            {"start_time": 4, "end_time": DURATION_MS / 1000, "title": CHAPTERS[1]},
        ],
    }
    plan = {
        "stand_in": str(STAND_IN),
        "audio": str(bin_dir / "audio.m4a"),
        "cover": str(bin_dir / "cover.jpg"),
        "pot": run.pot,
        "metadata": metadata,
    }
    (bin_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    launcher = bin_dir / "yt-dlp"
    command = " ".join(
        shlex.quote(part)
        for part in (sys.executable, "-I", str(bin_dir / "wrapper.py"), str(bin_dir))
    )
    launcher.write_text(f'#!/bin/sh\nexec {command} "$@"\n', encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


# ---------------------------------------------------------------- the search


def every_file(root: Path) -> list[Path]:
    """Every regular file below ``root``, hidden ones and Boardtape's own included."""
    return sorted(Path(folder) / name for folder, _dirs, files in os.walk(root) for name in files)


def decoded_texts(path: Path) -> Iterator[tuple[str, bytes]]:
    """What a player reads from ``path`` beyond its bytes: an ``.m4a``'s tags and chapters."""
    if path.suffix != ".m4a":
        return
    tags = MP4(path).tags
    assert tags is not None, path
    for key, values in tags.items():
        for value in values if isinstance(values, list) else [values]:
            data = bytes(value) if isinstance(value, bytes | bytearray) else str(value).encode()
            yield f"tag {key!r}", data
    for chapter in probe(path).chapters:
        yield f"chapter at {chapter.start}", chapter.title.encode()


def leaks(root: Path, run: Secrets) -> list[str]:
    """Each place below ``root`` a secret was found in, as ``file: where: secret (form)``.

    ``where`` is the file's name (its key, which a media library shows), its
    bytes, or one of the tags or chapters ``decoded_texts`` gives.
    """
    found: list[str] = []
    for path in every_file(root):
        key = path.relative_to(root).as_posix()
        places = [("name", key.encode()), ("bytes", path.read_bytes()), *decoded_texts(path)]
        for where, data in places:
            folded = data.lower()
            for secret, needle in run.forms():
                if needle.lower() in folded:
                    found.append(f"{key}: {where}: {secret}")
    return found


# ---------------------------------------------------------------- the test


async def test_no_secret_from_a_download_reaches_a_published_file(
    engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """SRC-4: a published download's audio, tags, chapters, cover and CUE sheet hold no secret."""
    run = Secrets()
    bin_dir = tmp_path / "bin"
    executable = make_wrapped_stand_in(bin_dir, run)
    monkeypatch.setattr("boardtape.builtin.source_youtube.find_ytdlp", lambda: executable)
    monkeypatch.setattr(YouTubeSource, "rate_limit", FAST)
    plugins = [
        *PLUGINS,
        LoadedPlugin("boardtape.sources", "youtube", YouTubeSource, "boardtape", first_party=True),
        LoadedPlugin(
            "boardtape.setlists", "youtube", YouTubeChapters, "boardtape", first_party=True
        ),
    ]
    root = tmp_path / "library"
    try:
        async with httpx.AsyncClient() as http:
            instances = PluginInstances(plugins, SecretsKey.generate(), http)
            world = await make_world(engine, instances, root, tmp_path / "work")
            async with AsyncSession(engine, expire_on_commit=False) as db:
                source = PluginInstance(
                    kind=PluginKind.SOURCE,
                    plugin="youtube",
                    name="Synthetic YouTube",
                    config={
                        "pot_base_url": "http://127.0.0.1:9",
                        "cookies_notice_acknowledged": True,
                        "proxy": "http://proxy.invalid:3128",
                        "proxy_username": PROXY_USER,
                    },
                )
                db.add(source)
                await db.flush()
                await set_secret(db, instances.key, source.id, "cookies", run.cookies)
                await set_secret(db, instances.key, source.id, "proxy_password", run.password)
                await db.commit()
            ref = SourceRef(source="youtube", kind=SourceKind.ITEM, id=VIDEO_ID, url=URL)
            added = await world.pipeline.add_item(
                library_id=world.library_id, source_instance_id=source.id, ref=ref
            )
            worker = make_worker(world)
            await worker.start()
            try:
                performance = await wait_for(
                    engine, added.performance_id, PerformanceState.PUBLISHED
                )
            finally:
                await worker.stop()
            await instances.aclose()
    finally:
        for value in (run.cookies, run.password, *run.by_name.values()):
            REDACTOR.discard(value)

    # The case fed every secret through: yt-dlp was given them, and wrote them.
    assert cookie_values(SecretStr(run.cookies)) == {run.cookie_sid, run.cookie_psid}
    downloads = [r for r in runs(bin_dir) if "--cookies" in r["argv"] and "--" in r["argv"]]
    assert downloads, "yt-dlp was never asked for the download"
    assert {r["env"].get("all_proxy") for r in downloads} == {
        f"http://{PROXY_USER}:{quote(run.password, safe='')}@proxy.invalid:3128"
    }
    basic = base64.b64encode(f"{PROXY_USER}:{run.password}".encode()).decode()
    for kind in ("metadata", "download"):
        fed = (bin_dir / f"fed.{kind}.info.json").read_text(encoding="utf-8")
        for value in (run.cookie_sid, run.cookie_psid, run.pot, f"Basic {basic}"):
            assert value in fed, kind

    # The download was published as audio, a cover and a CUE sheet, with chapters.
    assert performance.title == TITLE
    published = [p.relative_to(root).as_posix() for p in every_file(root)]
    suffixes = sorted(Path(key).suffix for key in published if not Path(key).name.startswith("."))
    assert suffixes == [".cue", ".jpg", ".m4a"], published
    (audio,) = [root / key for key in published if key.endswith(".m4a")]
    assert [c.title for c in probe(audio).chapters] == list(CHAPTERS)

    found = leaks(root, run)
    assert not found, "a secret reached a published file:\n" + "\n".join(found)
