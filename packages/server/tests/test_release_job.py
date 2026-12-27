# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""release.yml's github-release job: draft, attach, compare, publish.

The step's script runs here as the runner runs it, against a stand-in for
``gh`` that keeps its releases in a folder. So these tests check what the
script asks of ``gh`` and in which order, not how GitHub answers: the job
itself only runs for a real tag (docs/releasing.md).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("bash", "jq", "sha256sum", "diff")),
    reason="needs bash, jq, sha256sum and diff",
)

WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "release.yml"
REPO = "example/boardtape"
TAG = "v9.9.9rc1"
SHA = "c" * 40
DIST = {
    "boardtape-9.9.9rc1-py3-none-any.whl": b"server wheel",
    "boardtape-9.9.9rc1.tar.gz": b"server sdist",
    "boardtape_sdk-9.9.9rc1-py3-none-any.whl": b"sdk wheel",
    "boardtape_sdk-9.9.9rc1.tar.gz": b"sdk sdist",
    "ffmpeg-n0.0-source.tar.xz": b"ffmpeg source",
    "ffmpeg-n0.0-source.tar.xz.sha256": b"ffmpeg checksum",
}

# The parts of gh the script uses. Every call is appended to calls.json; a
# request it does not know fails, so a new one in the script shows up here.
FAKE_GH = r'''
import json, os, shutil, sys
from pathlib import Path

state = Path(os.environ["FAKE_GH_STATE"])
repo, args = os.environ["GITHUB_REPOSITORY"], sys.argv[1:]


def read(name, default):
    path = state / name
    return json.loads(path.read_text()) if path.exists() else default


def write(name, value):
    (state / name).write_text(json.dumps(value))


def fail(message):
    print(f"fake gh: {message}", file=sys.stderr)
    sys.exit(1)


write("calls.json", read("calls.json", []) + [args])
config = read("config.json", {})
releases = read("releases.json", [])
tag_ref = config.get("tag")  # {"type": ..., "sha": ...}, or None for no tag


def flags(rest, valued):
    """Options that take a value, the other options, and the positionals."""
    values, switches, positional = {}, set(), []
    while rest:
        arg = rest.pop(0)
        if arg in valued:
            values[arg] = rest.pop(0)
        elif arg.startswith("--"):
            switches.add(arg)
        else:
            positional.append(arg)
    return values, switches, positional


def assets(release):
    return state / "assets" / str(release["id"])


def by_tag(tag):
    found = [r for r in releases if r["tag_name"] == tag]
    if len(found) != 1:
        fail("release not found")
    return found[0]


if args[0] == "api":
    values, switches, (path,) = flags(args[1:], {"--jq"})
    if path == f"repos/{repo}/releases?per_page=100":
        # One page per release: the script must read every page.
        assert switches == {"--paginate"} and not values, args
        for release in releases:
            print(json.dumps([release]))
        if not releases:
            print("[]")
    elif path.startswith(f"repos/{repo}/git/ref/tags/"):
        assert values == {"--jq": '.object | "\\(.type) \\(.sha)"'}, args
        if tag_ref is None or path.rsplit("/", 1)[1] != os.environ["FAKE_GH_TAG"]:
            fail("Not Found (HTTP 404)")
        print(tag_ref["type"], tag_ref["sha"])
    elif path == f"repos/{repo}/git/tags/{(tag_ref or {}).get('sha')}":
        assert tag_ref["type"] == "tag", args
        print("commit", config["tag_commit"])
    elif path.startswith(f"repos/{repo}/releases/tags/"):
        assert values == {"--jq": ".immutable"}, args
        release = by_tag(path.rsplit("/", 1)[1])
        if release["draft"]:
            fail("Not Found (HTTP 404)")
        print(json.dumps(release["immutable"]))
    else:
        fail(f"unexpected request {path}")
    sys.exit(0)

assert args[0] == "release", args
command, tag = args[1], args[2]
values, switches, files = flags(
    args[3:], {"--repo", "--title", "--notes-file", "--dir"}
)
assert values.pop("--repo") == repo, args


def describe(release):
    if "--title" in values:
        release["name"] = values["--title"]
    if "--notes-file" in values:
        release["body"] = Path(values["--notes-file"]).read_text()
    if "--prerelease" in switches:
        release["prerelease"] = True
    if "--prerelease=false" in switches:
        release["prerelease"] = False


if command == "create":
    assert not files, "the script attaches files to a draft, in a second call"
    if "--verify-tag" in switches and tag_ref is None:
        fail("tag doesn't exist in the repo, aborting due to --verify-tag flag")
    release = {
        "id": max((r["id"] for r in releases), default=0) + 1,
        "tag_name": tag,
        "draft": "--draft" in switches,
        "immutable": False,
        "prerelease": False,
    }
    describe(release)
    releases.append(release)
    assets(release).mkdir(parents=True)
elif command == "edit":
    release = by_tag(tag)
    describe(release)
    if "--draft=false" in switches:
        release["draft"] = False
        release["immutable"] = bool(config.get("immutable_releases"))
elif command == "upload":
    release = by_tag(tag)
    if not release["draft"] and release["immutable"]:
        fail("an immutable release takes no new files")
    for number, name in enumerate(files):
        if number == config.get("upload_fails_after"):
            fail("upload failed")
        target = assets(release) / Path(name).name
        if target.exists() and "--clobber" not in switches:
            fail(f"asset under the same name already exists: {target.name}")
        shutil.copyfile(name, target)
elif command == "download":
    release = by_tag(tag)
    names = sorted(p.name for p in assets(release).iterdir())
    if not names:
        fail("no assets to download")
    for name in names:
        shutil.copyfile(assets(release) / name, Path(values["--dir"]) / name)
else:
    fail(f"unexpected command release {command}")
write("releases.json", releases)
'''


def script() -> str:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    (step,) = [
        s
        for s in workflow["jobs"]["github-release"]["steps"]
        if s.get("name") == "Publish the GitHub Release"
    ]
    # Everything the script reads comes from the environment below.
    assert "${{" not in step["run"]
    assert set(step["env"]) == {"GH_TOKEN", "VERSION", "PRERELEASE"}
    return step["run"]


class Job:
    """One checkout-less job folder: dist/, notes/ and the stand-in's state."""

    def __init__(self, tmp_path: Path) -> None:
        self.work = tmp_path / "work"
        self.state = tmp_path / "state"
        self.bin = tmp_path / "bin"
        for folder in (self.work / "dist", self.work / "notes", self.state / "assets", self.bin):
            folder.mkdir(parents=True)
        for name, content in DIST.items():
            (self.work / "dist" / name).write_bytes(content)
        (self.work / "notes" / "notes.md").write_text("The notes of this run.\n")
        (self.bin / "fake_gh.py").write_text(FAKE_GH)
        gh = self.bin / "gh"
        gh.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{self.bin / "fake_gh.py"}" "$@"\n')
        gh.chmod(0o755)
        self.configure(tag={"type": "commit", "sha": SHA})

    def configure(self, **settings: Any) -> None:
        path = self.state / "config.json"
        config = json.loads(path.read_text()) if path.exists() else {}
        path.write_text(json.dumps(config | settings))

    def release(
        self, *, draft: bool, files: dict[str, bytes], immutable: bool = False, tag: str = TAG
    ) -> None:
        """A release that was there before this run."""
        releases = self.releases()
        number = len(releases) + 1
        releases.append(
            {
                "id": number,
                "tag_name": tag,
                "draft": draft,
                "immutable": immutable,
                "prerelease": True,
                "name": "An earlier title",
                "body": "Earlier notes.\n",
            }
        )
        (self.state / "releases.json").write_text(json.dumps(releases))
        folder = self.state / "assets" / str(number)
        folder.mkdir()
        for name, content in files.items():
            (folder / name).write_bytes(content)

    def releases(self) -> list[dict[str, Any]]:
        path = self.state / "releases.json"
        return json.loads(path.read_text()) if path.exists() else []

    def attached(self, number: int = 1) -> dict[str, bytes]:
        folder = self.state / "assets" / str(number)
        return {p.name: p.read_bytes() for p in folder.iterdir()}

    def calls(self) -> list[list[str]]:
        path = self.state / "calls.json"
        return json.loads(path.read_text()) if path.exists() else []

    def changes(self) -> list[str]:
        """The calls that change a release, as "create", "edit", "upload"."""
        return [c[1] for c in self.calls() if c[0] == "release" and c[1] != "download"]

    def run(self, *, prerelease: str = "true") -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_GH_STATE": str(self.state),
            "FAKE_GH_TAG": TAG,
            "GH_TOKEN": "unused",
            "VERSION": TAG.removeprefix("v"),
            "PRERELEASE": prerelease,
            "GITHUB_REF_NAME": TAG,
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_SHA": SHA,
        }
        # GitHub's default shell for a run step.
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script()],
            cwd=self.work,
            env=env,
            capture_output=True,
            text=True,
        )


@pytest.fixture
def job(tmp_path: Path) -> Job:
    return Job(tmp_path)


@pytest.mark.parametrize("annotated", [False, True])
def test_first_run_publishes_only_after_every_file_is_attached(job: Job, annotated: bool) -> None:
    job.configure(immutable_releases=True)
    if annotated:
        job.configure(tag={"type": "tag", "sha": "a" * 40}, tag_commit=SHA)

    done = job.run()

    assert done.returncode == 0, done.stderr
    (release,) = job.releases()
    assert release["draft"] is False and release["prerelease"] is True
    assert release["name"] == "Boardtape 9.9.9rc1"
    assert release["body"] == "The notes of this run.\n"
    assert job.attached() == DIST
    # A draft first; the files; read back; and only then published.
    calls = [
        c[:2] + [a for a in c if a.startswith("--draft")] for c in job.calls() if c[0] == "release"
    ]
    assert calls == [
        ["release", "create", "--draft"],
        ["release", "upload"],
        ["release", "download"],
        ["release", "edit", "--draft=false"],
    ]
    (create,) = [c for c in job.calls() if c[:2] == ["release", "create"]]
    assert "--verify-tag" in create
    assert f"published the release for {TAG} (immutable: true)" in done.stdout


def test_a_stable_version_is_not_a_prerelease(job: Job) -> None:
    done = job.run(prerelease="false")

    assert done.returncode == 0, done.stderr
    (release,) = job.releases()
    assert release["draft"] is False and release["prerelease"] is False


def test_a_failed_upload_leaves_a_draft_and_a_rerun_finishes_it(job: Job) -> None:
    job.configure(upload_fails_after=2)

    failed = job.run()

    assert failed.returncode != 0
    (release,) = job.releases()
    assert release["draft"] is True
    assert len(job.attached()) == 2
    assert job.changes() == ["create", "upload"]

    job.configure(upload_fails_after=None)
    done = job.run()

    assert done.returncode == 0, done.stderr
    (release,) = job.releases()
    assert release["draft"] is False
    assert job.attached() == DIST
    assert job.changes() == ["create", "upload", "edit", "upload", "edit"]


def test_a_draft_gets_this_runs_notes_and_files(job: Job) -> None:
    stale = next(iter(DIST))
    job.release(draft=True, files={stale: b"from an earlier attempt"})

    done = job.run()

    assert done.returncode == 0, done.stderr
    (release,) = job.releases()
    assert release["draft"] is False
    assert release["name"] == "Boardtape 9.9.9rc1"
    assert release["body"] == "The notes of this run.\n"
    assert job.attached() == DIST


def test_a_draft_with_a_file_this_run_did_not_build_is_not_published(job: Job) -> None:
    job.release(draft=True, files={"left-over.txt": b"not from this run"})

    done = job.run()

    assert done.returncode != 0
    assert "it was not published" in done.stdout
    assert "left-over.txt" in done.stdout
    (release,) = job.releases()
    assert release["draft"] is True


@pytest.mark.parametrize("immutable", [True, False])
def test_a_published_release_with_this_runs_files_is_left_alone(job: Job, immutable: bool) -> None:
    job.release(draft=False, immutable=immutable, files=DIST)
    before = job.releases()

    done = job.run()

    assert done.returncode == 0, done.stderr
    assert job.changes() == []
    assert job.releases() == before
    assert job.attached() == DIST
    assert f"(immutable: {str(immutable).lower()}); nothing was changed" in done.stdout


@pytest.mark.parametrize(
    "files",
    [
        pytest.param(DIST | {next(iter(DIST)): b"other bytes"}, id="other-content"),
        pytest.param(dict(list(DIST.items())[1:]), id="one-missing"),
        pytest.param(DIST | {"extra.txt": b"extra"}, id="one-extra"),
        pytest.param({}, id="none"),
    ],
)
def test_a_published_release_with_other_files_fails_and_is_left_alone(
    job: Job, files: dict[str, bytes]
) -> None:
    job.release(draft=False, immutable=True, files=files)
    before = job.releases()

    done = job.run()

    assert done.returncode != 0
    assert "does not have this run's files" in done.stdout
    assert job.changes() == []
    assert job.releases() == before
    assert job.attached() == files


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param(None, id="deleted"),
        pytest.param({"type": "commit", "sha": "d" * 40}, id="moved"),
    ],
)
@pytest.mark.parametrize("draft", [None, True])
def test_nothing_is_made_or_published_unless_the_tag_names_this_commit(
    job: Job, tag: dict[str, str] | None, draft: bool | None
) -> None:
    job.configure(tag=tag)
    if draft:
        job.release(draft=True, files=DIST)
    before = job.releases()

    done = job.run()

    assert done.returncode != 0
    assert f"{TAG} must name the commit this run built" in done.stdout
    assert job.changes() == []
    assert job.releases() == before


def test_two_releases_for_the_tag_are_refused(job: Job) -> None:
    job.release(draft=True, files={})
    job.release(draft=False, files=DIST)

    done = job.run()

    assert done.returncode != 0
    assert "more than one release" in done.stdout
    assert job.changes() == []


def test_another_tags_release_is_not_this_tags(job: Job) -> None:
    job.release(draft=False, files={}, tag="v9.9.9rc10")

    done = job.run()

    assert done.returncode == 0, done.stderr
    assert [r["tag_name"] for r in job.releases() if not r["draft"]] == ["v9.9.9rc10", TAG]
    assert job.attached(2) == DIST
