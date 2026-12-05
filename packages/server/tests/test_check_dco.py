# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""CI's DCO check (.github/scripts/check-dco.sh), run against throwaway repositories."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / ".github" / "scripts" / "check-dco.sh"

pytestmark = pytest.mark.skipif(
    not (shutil.which("git") and shutil.which("bash")), reason="needs git and bash"
)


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


def commit(repo: Path, message: str) -> str:
    git(repo, "commit", "--allow-empty", "--no-gpg-sign", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def check(repo: Path, base: str, head: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), base, head], cwd=repo, capture_output=True, text=True
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "--quiet", "--initial-branch=main")
    return tmp_path


SIGNED = "feat: x\n\nSigned-off-by: Test Author <author@example.invalid>"


def test_signed_commits_pass(repo: Path) -> None:
    base = commit(repo, SIGNED)
    commit(repo, SIGNED)
    head = commit(repo, SIGNED)
    result = check(repo, base, head)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "checked 2 commit(s)" in result.stdout


def test_unsigned_commit_fails(repo: Path) -> None:
    base = commit(repo, SIGNED)
    commit(repo, "fix: no trailer")
    head = commit(repo, SIGNED)
    result = check(repo, base, head)
    assert result.returncode == 1
    assert "has no Signed-off-by trailer" in result.stdout
    assert "fix: no trailer" in result.stdout


def test_empty_base_checks_every_reachable_commit(repo: Path) -> None:
    commit(repo, "chore: unsigned root")
    head = commit(repo, SIGNED)
    result = check(repo, "0" * 40, head)
    assert result.returncode == 1
    assert "chore: unsigned root" in result.stdout


def test_invalid_range_fails_instead_of_checking_nothing(repo: Path) -> None:
    """A base that is not in the clone must fail, not report "checked 0 commit(s)"."""
    head = commit(repo, SIGNED)
    result = check(repo, "deadbeef" * 5, head)
    assert result.returncode != 0
    assert "checked 0 commit(s)" not in result.stdout
