#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check the Home Assistant theme variables the UI reads against Home Assistant (stdlib only).

Inside Home Assistant the UI takes Home Assistant's own theme, read from a fixed
list of its CSS variables (ADR-0026). web/src/theme/home-assistant/variables.json
holds that list and names the Home Assistant frontend release it follows
(PRD-0001 HA-13, as change request #193 proposes). Home Assistant makes no
promise that a variable stays, so this fails when a listed variable is no longer
defined in that release's theme sources.

    python3 scripts/check_home_assistant_theme.py                # the list itself
    python3 scripts/check_home_assistant_theme.py --frontend DIR # DIR: the release

DIR is a checkout of home-assistant/frontend at the listed release (CI checks
out only src/resources/theme). Renovate moves the release in a pull request,
whose CI then runs this against the new one.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIST = ROOT / "web" / "src" / "theme" / "home-assistant" / "variables.json"
REPOSITORY = "home-assistant/frontend"
KINDS = {"color", "length", "font", "number"}
NAME = re.compile(r"^--[a-z0-9-]+$")
RELEASE = re.compile(r"^\d{8}\.\d+$")
DEFINITION = re.compile(r"(--[a-z0-9-]+)\s*:")


def check_list(data: dict[str, object]) -> list[str]:
    errors: list[str] = []
    if data.get("repository") != REPOSITORY:
        errors.append(f"repository must be {REPOSITORY!r}")
    if not RELEASE.match(str(data.get("release", ""))):
        errors.append("release must be a Home Assistant frontend release tag, such as 20261125.7")
    variables = data.get("variables")
    if not isinstance(variables, dict) or not variables:
        return [*errors, "variables must be a non-empty map of name to kind"]
    for name, kind in variables.items():
        if not NAME.match(name):
            errors.append(f"{name!r}: not a CSS custom property name")
        if kind not in KINDS:
            errors.append(f"{name}: kind {kind!r} is not one of {sorted(KINDS)}")
    return errors


def defined_in(frontend: Path) -> set[str]:
    theme = frontend / "src" / "resources" / "theme"
    if not theme.is_dir():
        raise SystemExit(f"{theme}: missing; check out {REPOSITORY} with src/resources/theme")
    names: set[str] = set()
    for path in theme.rglob("*.ts"):
        names.update(DEFINITION.findall(path.read_text(encoding="utf-8")))
    return names


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--frontend", type=Path, metavar="DIR", help=f"{REPOSITORY} at the listed release"
    )
    args = parser.parse_args()
    data = json.loads(LIST.read_text(encoding="utf-8"))
    errors = check_list(data)
    if args.frontend and not errors:
        defined = defined_in(args.frontend)
        for name in data["variables"]:
            if name not in defined:
                errors.append(
                    f"{name}: not defined in {REPOSITORY} {data['release']} src/resources/theme; "
                    "find what replaced it and update variables.json and theme/home-assistant.css"
                )
    for error in errors:
        print(f"error: {LIST.relative_to(ROOT)}: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
