# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""docs/troubleshooting.md lists every error code a job can end with (PRD-0001 DOC-4).

The codes come from three places:

- the ``code`` of every ``BoardtapeError`` subclass in the server;
- the ``CODE`` of every fixed-code error in the plugin SDK;
- the literal codes the built-in plugins give ``PluginError``, found by reading
  their source: ``PluginError("youtube.…", …)``, and ``super().__init__("…", …)``
  in a class of their own that extends it.

Each must appear on the page in backticks, unless only the API, the command line
or startup ends with it, and no job does. Those codes are listed below, each with
the reason.
"""

from __future__ import annotations

import ast
import importlib
import pkgutil
import re
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import boardtape
import boardtape_sdk
from boardtape.errors import BoardtapeError
from boardtape_sdk import PluginError

ROOT = Path(__file__).resolve().parents[3]
PAGE = ROOT / "docs" / "troubleshooting.md"
BUILTIN = ROOT / "packages" / "server" / "src" / "boardtape" / "builtin"

#: Families of codes that only an API answer, the command line or startup carries.
NOT_JOB_PREFIXES = (
    "http.",  # API answers in general
    "auth.",  # signing in, passwords and API keys
    "request.",  # a request the API refuses
    "setup.",  # first-run setup
    "server.",  # the API's answer for an error it has no code for
    "db.",  # migrations, at startup and from the command line
    "secrets.",  # the secrets key, at startup and in doctor
    "schedule.",  # a cron expression or time zone the subscription form refuses
)

#: Single codes that no job ends with, and where they come from instead.
NOT_JOB_CODES = {
    "bookmarklet.not_built": "the API, when the server has no bookmarklet",
    "subscription.exists": "the API, when a library already subscribes to the address",
    "job.not_found": "the jobs API",
    "job.not_cancellable": "the jobs API",
    "job.not_retryable": "the jobs API",
    "job.lease_lost": "the worker, which stops the attempt and records nothing",
    "plugin_instance.config_invalid": "the plugins API; a job gets plugin_instance.unavailable",
    "plugin_instance.downloader_unavailable": "the plugins API, for updating yt-dlp",
    "plugin_instance.library_sources_unavailable": "the plugins API, for a player's sources",
    "music_assistant.unavailable": "the plugins API, listing Music Assistant's sources",
}

_CODE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")


def _import_all(package: ModuleType) -> None:
    for module in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
        importlib.import_module(module.name)


def _subclasses(cls: type) -> Iterator[type]:
    """``cls``'s subclasses in Boardtape's packages, not those other tests define."""
    for sub in cls.__subclasses__():
        if sub.__module__.startswith(("boardtape.", "boardtape_sdk.")):
            yield sub
        yield from _subclasses(sub)


def core_codes() -> dict[str, str]:
    """Each ``BoardtapeError`` subclass's code, and the class that has it."""
    _import_all(boardtape)
    return {sub.code: f"{sub.__module__}.{sub.__qualname__}" for sub in _subclasses(BoardtapeError)}


def sdk_codes() -> dict[str, str]:
    """Each fixed-code SDK error's ``CODE``, and the class that has it."""
    _import_all(boardtape_sdk)
    return {
        vars(sub)["CODE"]: f"{sub.__module__}.{sub.__qualname__}"
        for sub in _subclasses(PluginError)
        if "CODE" in vars(sub)
    }


def _name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_super_init(call: ast.Call) -> bool:
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "__init__"
        and isinstance(func.value, ast.Call)
        and _name(func.value.func) == "super"
    )


def _code_calls(tree: ast.Module) -> Iterator[ast.Call]:
    """``PluginError(...)`` calls, and ``super().__init__(...)`` in its subclasses."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _name(node.func) == "PluginError":
            yield node
        if isinstance(node, ast.ClassDef) and "PluginError" in map(_name, node.bases):
            for inner in ast.walk(node):
                if isinstance(inner, ast.Call) and _is_super_init(inner):
                    yield inner


def builtin_codes() -> dict[str, str]:
    """The literal codes the built-in plugins give ``PluginError``, and where."""
    found: dict[str, str] = {}
    unreadable: list[str] = []
    for path in sorted(BUILTIN.rglob("*.py")):
        where = path.relative_to(ROOT)
        for call in _code_calls(ast.parse(path.read_text(encoding="utf-8"))):
            first = call.args[0] if call.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                found.setdefault(first.value, f"{where}:{call.lineno}")
            else:
                unreadable.append(f"{where}:{call.lineno}")
    assert not unreadable, (
        "These calls give PluginError a code that is not a literal, so this test cannot "
        f"check the page has it: {unreadable}"
    )
    return found


def _not_a_job_code(code: str) -> bool:
    return code.startswith(NOT_JOB_PREFIXES) or code in NOT_JOB_CODES


def test_each_source_of_codes_is_found():
    """A sanity check on the collection: a code from each place is there."""
    assert core_codes()["library.layout_invalid"] == "boardtape.pipeline.layout.LayoutInvalid"
    assert sdk_codes()["plugin.rate_limited"] == "boardtape_sdk.errors.RateLimitedError"
    builtin = builtin_codes()
    assert "youtube.sign_in_required" in builtin
    assert "youtube.process_stuck" in builtin  # from a subclass's super().__init__
    assert "local.io_error" in builtin


def test_every_code_is_well_formed():
    codes = {**core_codes(), **sdk_codes(), **builtin_codes()}
    assert [code for code in codes if not _CODE.match(code)] == []


def test_the_page_lists_every_code_a_job_can_end_with():
    page = PAGE.read_text(encoding="utf-8")
    codes = {**core_codes(), **sdk_codes(), **builtin_codes()}
    missing = {
        code: where
        for code, where in sorted(codes.items())
        if not _not_a_job_code(code) and f"`{code}`" not in page
    }
    assert missing == {}, (
        "docs/troubleshooting.md has no entry for these codes. Add a row for each, or, if "
        "no job can end with it, add it to NOT_JOB_CODES in this test with the reason."
    )


def test_each_listed_exception_is_still_a_code():
    """A code that no longer exists comes off the list, so the list stays true."""
    codes = {**core_codes(), **sdk_codes(), **builtin_codes()}
    assert sorted(set(NOT_JOB_CODES) - set(codes)) == []
    assert [p for p in NOT_JOB_PREFIXES if not any(c.startswith(p) for c in codes)] == []
