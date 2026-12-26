#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fail on a PRD-0001 requirement with no check, or a check that does not exist (CI lint).

Stdlib only.

The list is ``docs/requirement-checks.md``: one table row per requirement,
``| ID | Priority | Checks | Note |``. It is checked against the PRD, the
implementation plan and the repository:

- every requirement of the PRD (``- **ID (Priority).**``, and the success
  criteria ``- **S1.**`` to ``S6``) has exactly one row, and the list names no
  other; a withdrawn requirement needs no row;
- each row's priority is the PRD's, so that the list cannot drift from it;
- each row has at least one check, one per line (``<br>`` between them), each
  one of:

  - a test, in backticks: ``path`` or ``path::name``. The path is a test file:
    under ``packages/*/tests/``, the SDK's contract suites in
    ``packages/sdk/src/boardtape_sdk/testing/``, ``web/src/**/*.test.ts(x)``,
    ``e2e/tests/**/*.spec.ts`` or ``clients/bookmarklet/test/``. In Python,
    ``name`` is a function or class defined in it, or ``Class::method``; in
    TypeScript or JavaScript it is the exact title of a ``test(...)``,
    ``it(...)`` or ``describe(...)`` call;
  - a CI job, in backticks: ``.github/workflows/<file>.yml#<job id>``;
  - ``release check N``: one of the manual release checks of PRD section 11.2;
  - ``[documentation review](URL)``: a review of the documentation, where URL is the
    issue comment in this repository that records its dated result;
  - ``work package X.Y``: a row of the implementation plan that brings the check;
  - a test or CI job in another Boardtape repository, in backticks, after that
    repository's name and a colon: ``home-assistant-app:tests/test_x.py::name``
    or ``home-assistant-app:.github/workflows/ci.yml#job``. The repositories
    are those ``docs/requirement-checks-repositories.json`` names, each with
    the commit it is read at and the folder its tests are in. They are checked
    in a checkout given with ``--repository NAME=PATH``, as CI's ``lint`` job
    does. Without one, the reference's form is checked, and the script lists
    the references it could not read.

``--exit M7`` also fails on a **Must** that has neither a test, a CI job, a release
check nor a documentation review, unless it names a work package of a later
milestone: that is the milestone's exit (plan, M7 *Exit*). It also fails on a
row whose *Note* starts with "Partly" and that names no work package, of any priority, so that
a known gap cannot pass an exit unseen. Without it, the script prints how many
**Must** requirements still wait on a work package, and the rows that are only
partly checked with no work package, and which.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIST = Path("docs/requirement-checks.md")
PRD = Path("docs/prd/0001-phase1-v0.1.md")
PLAN = Path("docs/plans/phase1-implementation-plan.md")
#: The other repositories whose tests and CI jobs a row may name.
REPOSITORIES = Path("docs/requirement-checks-repositories.json")

#: A requirement in the PRD, and a success criterion.
REQUIREMENT = re.compile(r"^- \*\*([A-Z]+-\d+) \(([^)]+)\)\.\*\*", re.MULTILINE)
CRITERION = re.compile(r"^- \*\*(S\d+)\.\*\*", re.MULTILINE)
SUCCESS = "Success criterion"
#: The manual release checks: the numbered list under "### 11.2".
RELEASE_CHECKS = re.compile(r"^### 11\.2 .*?$(.*?)^#", re.MULTILINE | re.DOTALL)
#: A work package: the first cell of a row in one of the plan's milestone tables.
WORK_PACKAGE_ROW = re.compile(r"^\| (\d+\.\d+) \|", re.MULTILINE)
#: Where a test may be.
TEST_FILE = re.compile(
    r"^(packages/[^/]+/tests/.+\.py"
    r"|packages/sdk/src/boardtape_sdk/testing/.+\.py"
    r"|web/src/.+\.test\.tsx?"
    r"|e2e/tests/.+\.spec\.ts"
    r"|clients/bookmarklet/test/.+\.(?:mjs|js))$"
)
#: A documentation review, with a link to the comment that records its result.
REVIEW = re.compile(
    r"^\[documentation review\]\(https://github\.com/Boardtape/boardtape"
    r"/issues/\d+#issuecomment-\d+\)$"
)
WORKFLOW = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
#: A check in another repository: its name, a colon, and the reference there.
OTHER = re.compile(r"^([a-z][a-z0-9-]*):(?!:)(.+)$")
#: A quoted string: its quote (group 1) and its body (group 2). A backslash is
#: only ever the start of an escape: the other branch cannot match one, so each
#: string has one way to be matched, and a long run of backslashes cannot make
#: the match backtrack exponentially (CodeQL py/redos).
_QUOTED = r"""(["'`])((?:\\.|(?!\1)[^\\])*)\1"""
#: A test's title in TypeScript or JavaScript: test(...), it(...), describe(...),
#: test.describe(...), with .only, .skip, .fixme or .serial.
JS_TITLE = re.compile(
    r"""\b(?:test|it|describe)(?:\.(?:describe|only|skip|fixme|fail|serial|concurrent))*"""
    r"""\(\s*""" + _QUOTED,
    re.DOTALL,
)
#: A table test's title: test.each([...])("title %s", ...) or test.each`...`("title").
JS_EACH_TITLE = re.compile(
    r"""\b(?:test|it|describe)(?:\.(?:describe|only|skip|concurrent))*\.each"""
    r"""(?:\(\s*\[.*?\]\s*\)|`[^`]*`)\s*\(\s*""" + _QUOTED,
    re.DOTALL,
)


@dataclass(frozen=True)
class Requirement:
    id: str
    priority: str

    @property
    def must(self) -> bool:
        return self.priority.startswith("Must")


@dataclass
class Row:
    line: int
    id: str
    priority: str
    checks: list[str]
    note: str = ""

    @property
    def partial(self) -> bool:
        """The row's note says that its checks prove only part of it."""
        return self.note.startswith("Partly")


@dataclass
class Report:
    problems: list[str] = field(default_factory=list)
    #: Must requirements that wait on a work package and have no other check.
    waiting: dict[str, list[str]] = field(default_factory=dict)
    #: Rows only partly checked that name no work package to bring the rest.
    gaps: list[str] = field(default_factory=list)
    #: References to another repository that were not read: it had no checkout.
    unread: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)


# ------------------------------------------------------------------ the documents


def prd_requirements(text: str) -> dict[str, Requirement]:
    """Every requirement and success criterion the PRD defines, withdrawn ones left out."""
    found: dict[str, Requirement] = {}
    for match in REQUIREMENT.finditer(text):
        ident, priority = match.group(1), match.group(2).strip()
        if "withdrawn" not in priority.lower():
            found[ident] = Requirement(ident, priority)
    for match in CRITERION.finditer(text):
        found[match.group(1)] = Requirement(match.group(1), SUCCESS)
    return found


def release_checks(text: str) -> set[int]:
    section = RELEASE_CHECKS.search(text)
    if section is None:
        return set()
    return {int(n) for n in re.findall(r"^(\d+)\. ", section.group(1), re.MULTILINE)}


def work_packages(text: str) -> set[str]:
    return set(WORK_PACKAGE_ROW.findall(text))


def _cells(line: str) -> list[str]:
    """A Markdown table row's cells; ``\\|`` is a ``|`` inside a cell."""
    inner = line.strip()[1:-1] if line.strip().endswith("|") else line.strip()[1:]
    cells = re.split(r"(?<!\\)\|", inner)
    return [c.strip().replace("\\|", "|") for c in cells]


def list_rows(text: str) -> list[Row]:
    """The rows of the list's tables whose first cell is a requirement's ID."""
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.startswith("|"):
            continue
        cells = _cells(line)
        if len(cells) < 3 or not re.fullmatch(r"[A-Z]+-\d+|S\d+", cells[0]):
            continue
        checks = [c.strip() for c in re.split(r"<br\s*/?>", cells[2]) if c.strip()]
        note = cells[3].strip() if len(cells) > 3 else ""
        rows.append(Row(number, cells[0], cells[1], checks, note))
    return rows


# ------------------------------------------------------------------ the checks


def _python_names(source: str) -> tuple[set[str], dict[str, set[str]]]:
    """A module's top-level functions and classes, and each class's methods."""
    tree = ast.parse(source)
    names: set[str] = set()
    methods: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            names.add(node.name)
        elif isinstance(node, ast.ClassDef):
            names.add(node.name)
            methods[node.name] = {
                n.name for n in node.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
            }
    return names, methods


def _js_titles(source: str) -> set[str]:
    titles = set()
    for match in [*JS_TITLE.finditer(source), *JS_EACH_TITLE.finditer(source)]:
        title = match.group(2)
        if match.group(1) == "`" and "${" in title:
            continue  # a title built at run time cannot be named
        titles.add(re.sub(r"\\(.)", r"\1", title))
    return titles


def _workflow_jobs(source: str) -> set[str]:
    jobs: set[str] = set()
    inside = False
    for line in source.splitlines():
        if re.match(r"^jobs:\s*$", line):
            inside = True
        elif inside and re.match(r"^\S", line):
            inside = False
        elif inside and (m := re.match(r"^  ([A-Za-z0-9_-]+):\s*(?:#.*)?$", line)):
            jobs.add(m.group(1))
    return jobs


class Checker:
    """Checks one reference at a time, reading each file once."""

    def __init__(
        self,
        root: Path,
        checks: set[int],
        packages: set[str],
        repositories: dict[str, str] | None = None,
        checkouts: dict[str, Path] | None = None,
    ) -> None:
        self.root = root
        self.release_checks = checks
        self.work_packages = packages
        #: Each other repository's name and the folder its tests are in.
        self.repositories = repositories or {}
        self.checkouts = checkouts or {}
        self.unread: list[str] = []
        self._sources: dict[tuple[Path, str], str | None] = {}

    def _source(self, path: str, root: Path | None = None) -> str | None:
        key = (root or self.root, path)
        if key not in self._sources:
            file = key[0] / path
            self._sources[key] = file.read_text(encoding="utf-8") if file.is_file() else None
        return self._sources[key]

    def kind(self, check: str) -> str:
        """``test``, ``ci``, ``manual``, ``review`` or ``work package``; or raises ValueError."""
        if m := re.fullmatch(r"release check (\d+)", check):
            if int(m.group(1)) not in self.release_checks:
                raise ValueError(f"PRD section 11.2 has no release check {m.group(1)}")
            return "manual"
        if check.startswith("[documentation review]"):
            if not REVIEW.match(check):
                raise ValueError(
                    f"{check!r} does not link to the comment in Boardtape/boardtape that "
                    "records its result"
                )
            return "review"
        if m := re.fullmatch(r"work package (\d+\.\d+)", check):
            if m.group(1) not in self.work_packages:
                raise ValueError(f"the implementation plan has no work package {m.group(1)}")
            return "work package"
        if not (m := re.fullmatch(r"`([^`]+)`", check)):
            raise ValueError(
                f"{check!r} is not a check: give `path`, `path::name`, "
                "`.github/workflows/<file>.yml#<job>`, 'release check N', "
                "'[documentation review](URL)' or 'work package X.Y'"
            )
        reference = m.group(1)
        if other := OTHER.match(reference):
            return self._other(other.group(1), other.group(2), check)
        if "#" in reference and "::" not in reference:
            return self._ci_job(reference)
        self._test(reference)
        return "test"

    def _other(self, repository: str, reference: str, check: str) -> str:
        """A test or CI job in another repository, read in its checkout if there is one."""
        if repository not in self.repositories:
            raise ValueError(f"{REPOSITORIES} names no repository {repository!r}")
        tests = re.compile(rf"^{re.escape(self.repositories[repository])}.+\.py$")
        root = self.checkouts.get(repository)
        ci = "#" in reference and "::" not in reference
        try:
            if ci:
                kind = self._ci_job(reference, root, read=root is not None)
            else:
                self._test(reference, root, tests, read=root is not None)
                kind = "test"
        except ValueError as error:
            raise ValueError(f"{repository}: {error}") from None
        if root is None:
            self.unread.append(check)
        return kind

    def _ci_job(self, reference: str, root: Path | None = None, read: bool = True) -> str:
        path, _, job = reference.partition("#")
        if not WORKFLOW.match(path):
            raise ValueError(f"{path} is not a workflow under .github/workflows/")
        if not job:
            raise ValueError(f"{reference} names no job")
        if not read:
            return "ci"
        source = self._source(path, root)
        if source is None:
            raise ValueError(f"{path} does not exist")
        if job not in _workflow_jobs(source):
            raise ValueError(f"{path} has no job {job!r}")
        return "ci"

    def _test(
        self,
        reference: str,
        root: Path | None = None,
        pattern: re.Pattern[str] = TEST_FILE,
        read: bool = True,
    ) -> None:
        path, _, name = reference.partition("::")
        if path.startswith("/") or ".." in Path(path).parts or not pattern.match(path):
            raise ValueError(f"{path} is not a test file")
        if not read:
            return
        source = self._source(path, root)
        if source is None:
            raise ValueError(f"{path} does not exist")
        if not name:
            return
        if path.endswith(".py"):
            names, methods = _python_names(source)
            owner, _, method = name.partition("::")
            if method:
                if method not in methods.get(owner, set()):
                    raise ValueError(f"{path} has no test {owner}::{method}")
            elif name not in names and not any(name in m for m in methods.values()):
                raise ValueError(f"{path} has no test {name}")
        elif name not in _js_titles(source):
            raise ValueError(f"{path} has no test titled {name!r}")


def milestone(package: str) -> int:
    return int(package.split(".")[0])


def repositories(root: Path) -> dict[str, str]:
    """The other repositories a row may name, and the folder each one's tests are in.

    Raises ValueError when the file is not as described.
    """
    file = root / REPOSITORIES
    if not file.is_file():
        return {}
    data = json.loads(file.read_text(encoding="utf-8"))
    found: dict[str, str] = {}
    for name, entry in data.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
            raise ValueError(f"{name!r} is not a repository name: lower case, digits and -")
        for key in ("repository", "commit", "tests"):
            if not isinstance(entry.get(key), str):
                raise ValueError(f"{name} has no {key!r}")
        if not re.fullmatch(r"[0-9a-f]{40}", entry["commit"]):
            raise ValueError(f"{name}'s commit is not a full commit id")
        if not re.fullmatch(r"(?:[A-Za-z0-9_.-]+/)+", entry["tests"]) or ".." in entry["tests"]:
            raise ValueError(f"{name}'s tests is not a folder such as tests/")
        found[name] = entry["tests"]
    return found


def check(
    root: Path,
    list_path: Path = LIST,
    exit_of: int | None = None,
    checkouts: dict[str, Path] | None = None,
) -> Report:
    report = Report()
    where = str(list_path)
    try:
        prd = (root / PRD).read_text(encoding="utf-8")
        plan = (root / PLAN).read_text(encoding="utf-8")
        listed = (root / list_path).read_text(encoding="utf-8")
    except OSError as exc:
        report.problems.append(f"cannot read {exc.filename}: {exc.strerror}")
        return report
    try:
        others = repositories(root)
    except (ValueError, AttributeError, json.JSONDecodeError) as exc:
        report.problems.append(f"{REPOSITORIES}: {exc}")
        return report
    for name in checkouts or {}:
        if name not in others:
            report.problems.append(f"--repository {name}: {REPOSITORIES} names no such repository")
    checker = Checker(root, release_checks(prd), work_packages(plan), others, checkouts)
    requirements = prd_requirements(prd)
    seen: dict[str, int] = {}
    kinds = {"test": 0, "ci": 0, "manual": 0, "review": 0, "work package": 0}
    for row in list_rows(listed):
        at = f"{where}:{row.line}"
        if row.id in seen:
            report.problems.append(f"{at}: {row.id} is listed again (first at line {seen[row.id]})")
            continue
        seen[row.id] = row.line
        requirement = requirements.get(row.id)
        if requirement is None:
            report.problems.append(f"{at}: {row.id} is not a requirement of {PRD}")
            continue
        if row.priority != requirement.priority:
            report.problems.append(
                f"{at}: {row.id} is {requirement.priority!r} in the PRD, not {row.priority!r}"
            )
        if not row.checks:
            report.problems.append(f"{at}: {row.id} has no check")
            continue
        found: set[str] = set()
        packages: list[str] = []
        for item in row.checks:
            try:
                kind = checker.kind(item)
            except ValueError as exc:
                report.problems.append(f"{at}: {row.id}: {exc}")
                continue
            found.add(kind)
            kinds[kind] += 1
            if kind == "work package":
                packages.append(item.removeprefix("work package "))
        if requirement.must and found and found <= {"work package"}:
            report.waiting[row.id] = packages
            if exit_of is not None and not any(milestone(p) > exit_of for p in packages):
                report.problems.append(
                    f"{at}: {row.id} is a Must with no check at the exit of M{exit_of}: "
                    f"work package {', '.join(packages)} is not after it"
                )
        if row.partial and not packages:
            report.gaps.append(row.id)
            if exit_of is not None:
                report.problems.append(
                    f"{at}: {row.id} is only partly checked at the exit of M{exit_of}, "
                    "and names no work package for the rest"
                )
    report.unread = checker.unread
    for ident in [i for i in requirements if i not in seen]:
        report.problems.append(f"{where}: {ident} ({requirements[ident].priority}) has no entry")
    musts = [r for r in requirements.values() if r.must]
    report.counts = {
        "requirements": len(requirements),
        "musts": len(musts),
        "musts waiting": sum(1 for r in musts if r.id in report.waiting),
        **{f"{k} checks": v for k, v in kinds.items()},
    }
    return report


def summary(report: Report) -> Iterable[str]:
    c = report.counts
    yield (
        f"{c['requirements']} requirements, {c['musts']} of them Must; "
        f"{c['test checks']} tests, {c['ci checks']} CI jobs, {c['manual checks']} release "
        f"checks, {c['review checks']} documentation reviews and "
        f"{c['work package checks']} work packages named."
    )
    if report.waiting:
        by_package: dict[str, list[str]] = {}
        for ident, packages in report.waiting.items():
            for package in packages:
                by_package.setdefault(package, []).append(ident)
        yield f"{c['musts waiting']} Must requirements wait on a work package:"
        for package in sorted(by_package, key=lambda p: tuple(map(int, p.split(".")))):
            yield f"  {package}: {', '.join(by_package[package])}"
    if report.unread:
        yield (
            f"{len(report.unread)} checks in other repositories were not read, with no "
            "--repository checkout for them (CI's lint job reads them)."
        )
    if report.gaps:
        rows = "1 row is" if len(report.gaps) == 1 else f"{len(report.gaps)} rows are"
        yield (
            f"{rows} only partly checked, with no work package for the rest "
            f"(--exit fails on them): {', '.join(report.gaps)}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--root", type=Path, default=ROOT, help="The repository (default: this one)."
    )
    parser.add_argument("--list", type=Path, default=LIST, help=f"The list (default: {LIST}).")
    parser.add_argument(
        "--exit",
        metavar="MILESTONE",
        type=lambda v: int(v.removeprefix("M")),
        default=None,
        help=(
            "Also fail, at this milestone's exit (such as M7), on a Must with no check "
            "and on a partly checked row with no work package."
        ),
    )
    parser.add_argument(
        "--repository",
        metavar="NAME=PATH",
        action="append",
        default=[],
        help=f"A checkout of a repository {REPOSITORIES} names, at its commit, to read its checks.",
    )
    args = parser.parse_args(argv)
    checkouts: dict[str, Path] = {}
    for value in args.repository:
        name, sep, path = value.partition("=")
        if not sep or not name or not path:
            parser.error(f"--repository {value!r}: give NAME=PATH")
        checkouts[name] = Path(path)
    report = check(args.root, args.list, args.exit, checkouts)
    for problem in report.problems:
        print(problem, file=sys.stderr)
    if report.problems:
        print(f"check_requirements: {len(report.problems)} problems", file=sys.stderr)
        return 1
    for line in summary(report):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
