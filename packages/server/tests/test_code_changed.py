# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What CI runs for a change (.github/scripts/code-changed.sh), in throwaway repositories."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / ".github" / "scripts" / "code-changed.sh"

pytestmark = pytest.mark.skipif(
    not (shutil.which("git") and shutil.which("bash")), reason="needs git and bash"
)

EVERYTHING = {"code": "true", "tests": "true"}
SERVER_TESTS = {"code": "false", "tests": "true"}
NOTHING = {"code": "false", "tests": "false"}


def git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test Author",
        "GIT_AUTHOR_EMAIL": "author@example.invalid",
        "GIT_COMMITTER_NAME": "Test Author",
        "GIT_COMMITTER_EMAIL": "author@example.invalid",
    }
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(repo: Path) -> str:
    git(repo, "add", "--all")
    git(repo, "commit", "--allow-empty", "--no-gpg-sign", "-m", "test: a change")
    return git(repo, "rev-parse", "HEAD")


def write(repo: Path, *files: str) -> None:
    for name in files:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{name}\n", encoding="utf-8")


def answers(repo: Path, event: str, base: str = "") -> dict[str, str]:
    output = repo.parent / "github-output"
    output.write_text("", encoding="utf-8")
    env = {**os.environ, "EVENT": event, "MQ_BASE": base, "GITHUB_OUTPUT": str(output)}
    subprocess.run(["bash", str(SCRIPT)], cwd=repo, env=env, check=True, capture_output=True)
    return dict(line.split("=", 1) for line in output.read_text("utf-8").splitlines())


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "--quiet", "--initial-branch=main")
    write(repo, "web/src/kept.ts")
    commit(repo)
    return repo


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (["docs/a.md", "CHANGELOG.md"], NOTHING),
        ([".github/ISSUE_TEMPLATE/bug.yml"], NOTHING),
        (["README.md"], NOTHING),
        (["docs/webhook-player.md"], SERVER_TESTS),
        (["docs/webhook-player.md", "docs/a.md", "README.md"], SERVER_TESTS),
        (["docs/webhook-player.md", "web/src/a.tsx"], EVERYTHING),
        (["docs/a.md", "web/src/a.tsx"], EVERYTHING),
        (["packages/server/README.md"], EVERYTHING),
        (["DESIGN.md"], EVERYTHING),
        ([".github/workflows/ci.yml"], EVERYTHING),
    ],
)
def test_the_changed_files_decide_what_runs(
    repo: Path, files: list[str], expected: dict[str, str]
) -> None:
    base = git(repo, "rev-parse", "HEAD")
    write(repo, *files)
    commit(repo)
    assert answers(repo, "pull_request") == expected
    assert answers(repo, "merge_group", base) == expected


def test_code_moved_into_docs_is_code(repo: Path) -> None:
    (repo / "docs").mkdir()
    git(repo, "mv", "web/src/kept.ts", "docs/kept.ts")
    commit(repo)
    assert answers(repo, "pull_request") == EVERYTHING


def test_any_doubt_runs_everything(repo: Path) -> None:
    base = commit(repo)
    assert answers(repo, "merge_group", base) == EVERYTHING  # an empty diff
    assert answers(repo, "merge_group") == EVERYTHING  # no base
    assert answers(repo, "merge_group", "deadbeef" * 5) == EVERYTHING  # an unknown base
    assert answers(repo, "workflow_dispatch") == EVERYTHING


def test_a_push_to_main_was_tested_in_the_queue(repo: Path) -> None:
    assert answers(repo, "push") == NOTHING
