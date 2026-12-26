# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""scripts/check_requirements.py (CI lint): each requirement has a check that exists (7.19, S5).

Each test builds a small repository of its own: a PRD, a plan, a list and a few
test files, so that one problem at a time can be made and seen to fail. The
last tests check the real list.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]

PRD = """\
# PRD

- **S1.** A user reaches the Archive.

## 9. Functional requirements

- **ONE-1 (Must).** One thing.
- **ONE-2 (Should).** Another.
- **TWO-1 (Must, provisional).** A figure.
- **TWO-2 (withdrawn in revision 3).** Gone.

### 11.2 Manual release checks

1. A first check.
2. A second check.

### 11.3 Exit criteria
"""

PLAN = """\
| # | Work package | Verify |
|---|---|---|
| 7.2 | Something in M7 | Tests |
| 8.4 | Something in M8 | Tests |
"""

PY_TEST = """\
def test_one_thing():
    pass


class TestGroup:
    def test_inside(self):
        pass
"""

TS_TEST = """\
import { test } from "vitest";

test("one thing works (ONE-1)", () => {});
it('says "hello" | goodbye', () => {});
test(`a title of ${"its own"}`, () => {});
describe("a group", () => {});
test.each([
  ["one", fn([1])],
  ["two", 2],
])("a table row %s (ONE-1)", (name, value) => {});
it.each`
  a    | b
  ${1} | ${2}
`("a tagged table $a", ({ a, b }) => {});
"""

WORKFLOW = """\
name: CI
on: push
jobs:
  lint:
    runs-on: ubuntu-24.04
  e2e:  # browser tests
    runs-on: ubuntu-24.04
"""

REVIEW = "[documentation review](https://github.com/Boardtape/boardtape/issues/1#issuecomment-23)"

ROWS: dict[str, tuple[str, ...]] = {
    "S1": ("Success criterion", "`e2e/tests/s1.spec.ts`"),
    "ONE-1": ("Must", "`packages/server/tests/test_one.py::test_one_thing`"),
    "ONE-2": ("Should", "work package 7.2"),
    "TWO-1": ("Must, provisional", "release check 2"),
}


@pytest.fixture(scope="module")
def checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_requirements", ROOT / "scripts" / "check_requirements.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("check_requirements", module)
    spec.loader.exec_module(module)
    return module


def _table(rows: dict[str, tuple[str, ...]]) -> str:
    lines = ["| Requirement | Priority | Checks | Note |", "|---|---|---|---|"]
    lines += [
        f"| {ident} | {row[0]} | {row[1]} | {''.join(row[2:])} |" for ident, row in rows.items()
    ]
    return "# Checks\n\n" + "\n".join(lines) + "\n"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    files = {
        "docs/prd/0001-phase1-v0.1.md": PRD,
        "docs/plans/phase1-implementation-plan.md": PLAN,
        "docs/requirement-checks.md": _table(ROWS),
        "packages/server/tests/test_one.py": PY_TEST,
        "web/src/one.test.tsx": TS_TEST,
        "e2e/tests/s1.spec.ts": TS_TEST,
        ".github/workflows/ci.yml": WORKFLOW,
        "scripts/helper.py": "def test_not_a_test(): pass\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    return tmp_path


def _with(repo: Path, **rows: tuple[str, ...] | None) -> Path:
    table = dict(ROWS)
    for ident, row in rows.items():
        ident = ident.replace("_", "-")
        if row is None:
            del table[ident]
        else:
            table[ident] = row
    (repo / "docs/requirement-checks.md").write_text(_table(table))
    return repo


def _problems(checker: ModuleType, repo: Path, exit_of: int | None = None) -> list[str]:
    return checker.check(repo, exit_of=exit_of).problems


def test_a_complete_list_passes(checker: ModuleType, repo: Path) -> None:
    report = checker.check(repo)
    assert report.problems == []
    assert report.counts["requirements"] == 4  # the withdrawn one is not counted
    assert report.counts["musts"] == 2
    assert report.waiting == {}


def test_a_requirement_with_no_entry_fails(checker: ModuleType, repo: Path) -> None:
    problems = _problems(checker, _with(repo, ONE_1=None))
    assert problems == ["docs/requirement-checks.md: ONE-1 (Must) has no entry"]


def test_an_entry_for_no_requirement_fails(checker: ModuleType, repo: Path) -> None:
    problems = _problems(checker, _with(repo, ONE_9=("Must", "release check 1")))
    assert len(problems) == 1
    assert "ONE-9 is not a requirement" in problems[0]


def test_a_withdrawn_requirement_needs_no_entry_and_may_not_have_one(
    checker: ModuleType, repo: Path
) -> None:
    problems = _problems(checker, _with(repo, TWO_2=("withdrawn", "release check 1")))
    assert len(problems) == 1
    assert "TWO-2 is not a requirement" in problems[0]


def test_a_requirement_listed_twice_fails(checker: ModuleType, repo: Path) -> None:
    listed = repo / "docs/requirement-checks.md"
    listed.write_text(listed.read_text() + "| ONE-1 | Must | release check 1 | |\n")
    problems = _problems(checker, repo)
    assert len(problems) == 1
    assert "ONE-1 is listed again" in problems[0]


def test_a_priority_that_is_not_the_prd_s_fails(checker: ModuleType, repo: Path) -> None:
    problems = _problems(checker, _with(repo, ONE_2=("Must", "work package 7.2")))
    assert problems == [
        "docs/requirement-checks.md:7: ONE-2 is 'Should' in the PRD, not 'Must'",
    ]


def test_a_row_with_no_check_fails(checker: ModuleType, repo: Path) -> None:
    problems = _problems(checker, _with(repo, ONE_1=("Must", "")))
    assert len(problems) == 1
    assert "ONE-1 has no check" in problems[0]


@pytest.mark.parametrize(
    ("check", "problem"),
    [
        ("`packages/server/tests/test_one.py::test_missing`", "has no test test_missing"),
        ("`packages/server/tests/test_two.py`", "test_two.py does not exist"),
        ("`packages/server/tests/test_one.py::TestGroup::test_other`", "no test TestGroup::"),
        ("`scripts/helper.py::test_not_a_test`", "scripts/helper.py is not a test file"),
        ("`../outside/tests/test_x.py`", "is not a test file"),
        ("`web/src/one.test.tsx::no such title`", "has no test titled 'no such title'"),
        ("`web/src/one.test.tsx::a title of its own`", "has no test titled"),
        ("`.github/workflows/ci.yml#docker`", "has no job 'docker'"),
        ("`.github/workflows/other.yml#lint`", "other.yml does not exist"),
        ("`docs/process.md#lint`", "is not a workflow"),
        ("release check 3", "has no release check 3"),
        ("work package 9.1", "has no work package 9.1"),
        ("documentation review", "is not a check"),
        ("[documentation review]()", "does not link to the comment"),
        (
            "[documentation review](https://github.com/Boardtape/boardtape/issues/1)",
            "does not link",
        ),
        (
            "[documentation review](https://example.com/issues/1#issuecomment-2)",
            "does not link to the comment",
        ),
        ("tested by hand", "is not a check"),
        ("packages/server/tests/test_one.py", "is not a check"),
    ],
)
def test_a_check_that_does_not_exist_fails(
    checker: ModuleType, repo: Path, check: str, problem: str
) -> None:
    problems = _problems(checker, _with(repo, ONE_1=("Must", check)))
    assert len(problems) == 1, problems
    assert problem in problems[0]


@pytest.mark.parametrize(
    "check",
    [
        "`packages/server/tests/test_one.py`",
        "`packages/server/tests/test_one.py::TestGroup`",
        "`packages/server/tests/test_one.py::TestGroup::test_inside`",
        "`packages/server/tests/test_one.py::test_inside`",
        "`web/src/one.test.tsx::one thing works (ONE-1)`",
        '`web/src/one.test.tsx::says "hello" \\| goodbye`',
        "`web/src/one.test.tsx::a group`",
        "`web/src/one.test.tsx::a table row %s (ONE-1)`",
        "`web/src/one.test.tsx::a tagged table $a`",
        "`.github/workflows/ci.yml#e2e`",
        "release check 1<br>`e2e/tests/s1.spec.ts`",
        REVIEW,
    ],
)
def test_each_kind_of_check_is_found(checker: ModuleType, repo: Path, check: str) -> None:
    assert _problems(checker, _with(repo, ONE_1=("Must", check))) == []


@pytest.mark.parametrize("call", ['test("', "test.each([])('", "it.each`a`(`"])
def test_a_long_run_of_backslashes_is_read_quickly(checker: ModuleType, call: str) -> None:
    # Each "\\a" could once be matched in two ways, so the time doubled with
    # each one (CodeQL py/redos), and 40 of them would have taken days.
    run = "\\a" * 50_000
    started = time.monotonic()
    assert checker._js_titles(call + run) == set()  # never closed: no title
    assert checker._js_titles(call + run + call[-1] + ")") == {"a" * 50_000}
    assert time.monotonic() - started < 1


def test_every_check_of_a_row_is_checked(checker: ModuleType, repo: Path) -> None:
    check = "`packages/server/tests/test_one.py::test_one_thing`<br>release check 7"
    problems = _problems(checker, _with(repo, ONE_1=("Must", check)))
    assert len(problems) == 1
    assert "has no release check 7" in problems[0]


def test_a_must_that_waits_on_a_work_package_is_reported(checker: ModuleType, repo: Path) -> None:
    report = checker.check(_with(repo, ONE_1=("Must", "work package 7.2")))
    assert report.problems == []
    assert report.waiting == {"ONE-1": ["7.2"]}
    assert "  7.2: ONE-1" in list(checker.summary(report))


def test_at_a_milestone_s_exit_a_must_needs_a_check_or_a_later_work_package(
    checker: ModuleType, repo: Path
) -> None:
    waiting_on_m7 = _with(repo, ONE_1=("Must", "work package 7.2"))
    problems = _problems(checker, waiting_on_m7, exit_of=7)
    assert len(problems) == 1
    assert "ONE-1 is a Must with no check at the exit of M7" in problems[0]
    assert _problems(checker, waiting_on_m7, exit_of=6) == []
    assert _problems(checker, _with(repo, ONE_1=("Must", "work package 8.4")), exit_of=7) == []
    assert _problems(checker, _with(repo, ONE_1=("Must", REVIEW)), exit_of=7) == []
    _with(repo, ONE_1=ROWS["ONE-1"])
    # A Should may wait on any work package.
    assert _problems(checker, repo, exit_of=7) == []


PARTLY = "Partly: the screen is not checked."


@pytest.mark.parametrize(("ident", "priority"), [("ONE-1", "Must"), ("ONE-2", "Should")])
def test_at_an_exit_a_partly_checked_row_needs_a_work_package(
    checker: ModuleType, repo: Path, ident: str, priority: str
) -> None:
    def row(checks: str, note: str = PARTLY) -> Path:
        return _with(repo, **{ident.replace("-", "_"): (priority, checks, note)})

    test = "`packages/server/tests/test_one.py::test_one_thing`"
    report = checker.check(row(test))
    assert report.problems == []
    assert report.gaps == [ident]
    assert any("1 row is only partly checked" in line for line in checker.summary(report))
    problems = _problems(checker, row(test), exit_of=7)
    assert len(problems) == 1
    assert f"{ident} is only partly checked at the exit of M7" in problems[0]
    assert _problems(checker, row(f"{test}<br>work package 8.4"), exit_of=7) == []
    # A note that does not start with "Partly" is not a gap.
    assert _problems(checker, row(test, "The rest is release check 2's."), exit_of=7) == []


APP = "home-assistant-app"
APP_ENTRY = {
    "repository": "Boardtape/home-assistant-app",
    "commit": "0123456789abcdef0123456789abcdef01234567",
    "tests": "tests/",
}


def _other_repository(repo: Path, tmp_path: Path, entry: dict[str, str] | None = None) -> Path:
    """Name the app's repository in ``repo``, and make a checkout of it."""
    (repo / "docs/requirement-checks-repositories.json").write_text(
        json.dumps({APP: entry or APP_ENTRY})
    )
    checkout = tmp_path / "app-checkout"
    (checkout / "tests").mkdir(parents=True)
    (checkout / "tests/test_entrypoint.py").write_text(PY_TEST)
    (checkout / ".github/workflows").mkdir(parents=True)
    (checkout / ".github/workflows/ci.yml").write_text(WORKFLOW)
    return checkout


@pytest.mark.parametrize(
    "check",
    [
        f"`{APP}:tests/test_entrypoint.py::test_one_thing`",
        f"`{APP}:tests/test_entrypoint.py::TestGroup::test_inside`",
        f"`{APP}:tests/test_entrypoint.py`",
        f"`{APP}:.github/workflows/ci.yml#lint`",
    ],
)
def test_a_check_in_another_repository_is_read_in_its_checkout(
    checker: ModuleType, repo: Path, tmp_path: Path, check: str
) -> None:
    checkout = _other_repository(repo, tmp_path)
    _with(repo, ONE_1=("Must", check))
    report = checker.check(repo, exit_of=7, checkouts={APP: checkout})
    assert report.problems == []
    assert report.unread == []
    assert report.waiting == {}  # it counts as a check, at an exit too


@pytest.mark.parametrize(
    ("check", "problem"),
    [
        (
            f"`{APP}:tests/test_entrypoint.py::test_missing`",
            f"{APP}: tests/test_entrypoint.py has no test test_missing",
        ),
        (f"`{APP}:tests/test_gone.py`", f"{APP}: tests/test_gone.py does not exist"),
        (
            f"`{APP}:.github/workflows/ci.yml#gone`",
            f"{APP}: .github/workflows/ci.yml has no job 'gone'",
        ),
        (f"`{APP}:scripts/helper.py`", f"{APP}: scripts/helper.py is not a test file"),
        (f"`{APP}:tests/../secret.py`", "is not a test file"),
        ("`elsewhere:tests/test_entrypoint.py`", "names no repository 'elsewhere'"),
    ],
)
def test_a_check_in_another_repository_that_does_not_exist_fails(
    checker: ModuleType, repo: Path, tmp_path: Path, check: str, problem: str
) -> None:
    checkout = _other_repository(repo, tmp_path)
    _with(repo, ONE_1=("Must", check))
    problems = checker.check(repo, checkouts={APP: checkout}).problems
    assert len(problems) == 1
    assert problem in problems[0]


def test_without_a_checkout_another_repository_s_checks_are_listed_as_unread(
    checker: ModuleType, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _other_repository(repo, tmp_path)
    check = f"`{APP}:tests/test_entrypoint.py::test_missing`"
    _with(repo, ONE_1=("Must", check))
    report = checker.check(repo)
    assert report.problems == []
    assert report.unread == [check]
    assert checker.main(["--root", str(repo)]) == 0
    assert "1 checks in other repositories were not read" in capsys.readouterr().out
    # Its form is still checked.
    _with(repo, ONE_1=("Must", f"`{APP}:scripts/helper.py`"))
    assert "is not a test file" in checker.check(repo).problems[0]


def test_a_checkout_of_a_repository_the_list_does_not_name_fails(
    checker: ModuleType, repo: Path, tmp_path: Path
) -> None:
    checkout = _other_repository(repo, tmp_path)
    problems = checker.check(repo, checkouts={"elsewhere": checkout}).problems
    assert problems == [
        "--repository elsewhere: docs/requirement-checks-repositories.json names no such repository"
    ]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"commit": "main"}, "commit is not a full commit id"),
        ({"tests": "../tests/"}, "is not a folder such as tests/"),
        ({"tests": None}, "has no 'tests'"),
    ],
)
def test_the_repositories_file_is_checked(
    checker: ModuleType, repo: Path, tmp_path: Path, change: dict[str, str | None], problem: str
) -> None:
    entry = {k: v for k, v in {**APP_ENTRY, **change}.items() if v is not None}
    _other_repository(repo, tmp_path, entry)
    problems = checker.check(repo).problems
    assert len(problems) == 1
    assert problem in problems[0]


def test_main_reads_a_checkout_given_with_repository(
    checker: ModuleType, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _other_repository(repo, tmp_path)
    _with(repo, ONE_1=("Must", f"`{APP}:tests/test_entrypoint.py::test_missing`"))
    assert checker.main(["--root", str(repo), "--repository", f"{APP}={checkout}"]) == 1
    assert "has no test test_missing" in capsys.readouterr().err


def test_main_exits_1_with_the_problems_and_0_with_the_summary(
    checker: ModuleType, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert checker.main(["--root", str(repo)]) == 0
    assert "4 requirements, 2 of them Must" in capsys.readouterr().out
    _with(repo, ONE_1=None)
    assert checker.main(["--root", str(repo), "--exit", "M7"]) == 1
    assert "ONE-1 (Must) has no entry" in capsys.readouterr().err


def test_the_real_list_names_every_requirement_and_every_check_exists(
    checker: ModuleType,
) -> None:
    report = checker.check(ROOT)
    assert report.problems == []
    assert report.counts["requirements"] >= 186
