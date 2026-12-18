# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""release.yml's helpers: .github/scripts/release-notes.py and check-dist.py."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

SCRIPTS = Path(__file__).resolve().parents[3] / ".github" / "scripts"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def release_notes() -> ModuleType:
    return load("release-notes")


@pytest.fixture(scope="module")
def check_dist() -> ModuleType:
    return load("check-dist")


CHANGELOG = """# Changelog

Intro text.

## [0.1.0a2] - 2027-01-10

### Fixed

- Something in [the docs](docs/releasing.md) and [an anchor](#fixed).

## [0.1.0a1] - 2026-12-05

The first pre-release.

### Added

- See [ADR-0001](docs/adr/0001.md) and <https://example.org>.

[0.1.0a2]: https://github.com/Boardtape/boardtape/compare/v0.1.0a1...v0.1.0a2
[0.1.0a1]: https://github.com/Boardtape/boardtape/releases/tag/v0.1.0a1
"""


def test_section_up_to_the_next_heading(release_notes: ModuleType) -> None:
    text = release_notes.notes(CHANGELOG, "0.1.0a2")
    assert text.startswith("### Fixed\n")
    assert "first pre-release" not in text


def test_last_section_drops_link_definitions(release_notes: ModuleType) -> None:
    text = release_notes.notes(CHANGELOG, "v0.1.0a1")
    assert text.startswith("The first pre-release.")
    assert "]: https://" not in text
    assert text.endswith("<https://example.org>.\n")


def test_relative_links_become_absolute(release_notes: ModuleType) -> None:
    base = "https://github.com/Boardtape/boardtape/blob/v0.1.0a2/"
    text = release_notes.notes(CHANGELOG, "0.1.0a2", base)
    assert f"[the docs]({base}docs/releasing.md)" in text
    assert "[an anchor](#fixed)" in text


@pytest.mark.parametrize(
    "heading",
    ["## [0.3.0] - 2027-02-01", "## [v0.3.0]", "## 0.3.0", "## [0.3.0](https://x.example)"],
)
def test_heading_forms(release_notes: ModuleType, heading: str) -> None:
    assert release_notes.notes(f"# C\n\n{heading}\n\nBody.\n", "0.3.0") == "Body.\n"


def test_similar_versions_do_not_match(release_notes: ModuleType) -> None:
    with pytest.raises(SystemExit, match=re.escape("no '## [0.1.0]' section")):
        release_notes.notes(CHANGELOG, "0.1.0")


@pytest.mark.parametrize(
    ("changelog", "message"),
    [
        ("# C\n\n## [0.2.0] - 2027-01-01\n\nOther.\n", re.escape("no '## [0.1.0]' section")),
        ("# C\n\n## [0.1.0] - 2027-01-01\n\n## [0.0.9]\n\nOld.\n", "is empty"),
        ("# C\n\n## [0.1.0] - Unreleased\n\nBody.\n", "still says"),
    ],
)
def test_refuses_missing_empty_or_unreleased(
    release_notes: ModuleType, changelog: str, message: str
) -> None:
    with pytest.raises(SystemExit, match=message):
        release_notes.notes(changelog, "0.1.0")


def wheel(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


def test_server_wheel_must_ship_the_ui_licence_notices(
    check_dist: ModuleType, tmp_path: Path
) -> None:
    index = {"boardtape/web/index.html": '<html><script src="./cut-opener.js"></script></html>'}
    notices = {"boardtape/web/licenses.md": "# Licenses\n\n## react - 19.3.1 (MIT)\n\nMIT\n"}
    cut = {"boardtape/web/cut-opener.js": "window.opener = null;\n"}
    for files, expected in [
        ({}, "no boardtape/web/index.html"),
        (index, "no boardtape/web/licenses.md"),
        ({**index, "boardtape/web/licenses.md": "# Licenses\n"}, "no notice for react"),
        ({**index, **notices}, "no boardtape/web/cut-opener.js"),
        (
            {**index, **notices, "boardtape/web/cut-opener.js": "// empty\n"},
            "doesn't cut window.opener",
        ),
        (
            {**notices, **cut, "boardtape/web/index.html": "<html></html>"},
            "doesn't load ./cut-opener.js",
        ),
        ({**index, **notices, **cut}, None),
    ]:
        path = wheel(tmp_path / "boardtape-0-py3-none-any.whl", files)
        with zipfile.ZipFile(path) as zf:
            errors = check_dist.web_ui_errors(path.name, zf.namelist(), zf)
        if expected is None:
            assert errors == []
        else:
            assert len(errors) == 1 and expected in errors[0], errors


def test_ffmpeg_source_reads_the_dockerfile_pin(tmp_path: Path) -> None:
    """ffmpeg-source.sh finds the tag and commit (no network in --print-pin)."""
    script = SCRIPTS / "ffmpeg-source.sh"
    dockerfile = SCRIPTS.parents[1] / "deploy" / "docker" / "Dockerfile"
    real = subprocess.run(
        ["bash", str(script), "--print-pin", str(dockerfile)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert real[0].startswith("n") and len(real[1]) == 40

    fake = tmp_path / "Dockerfile"
    fake.write_text(
        "FROM scratch\nADD --checksum="
        + "a" * 40
        + " https://github.com/FFmpeg/FFmpeg.git#n8.0.1 /src/ffmpeg\n"
    )
    out = subprocess.run(
        ["bash", str(script), "--print-pin", str(fake)], capture_output=True, text=True, check=True
    ).stdout
    assert out == f"n8.0.1 {'a' * 40}\n"

    fake.write_text("FROM scratch\n")
    missing = subprocess.run(["bash", str(script), "--print-pin", str(fake)], capture_output=True)
    assert missing.returncode != 0
