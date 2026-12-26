# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every route that queues work is shown to be idempotent (PRD-0001 API-5).

API-5: "A request that would queue work is idempotent: sending it twice gives
the same resources." Each route that queues work has a test that sends it
twice and checks that the second request queues nothing more: it answers with
the same job, finds nothing left to do, or is refused because the first one
was done. Those tests live beside the route's other tests. This file is the
list of them, and the check that the list is whole:

- every route that changes something (any method but GET and HEAD) is either
  in ``QUEUES_WORK``, with the tests that send it twice, or in
  ``QUEUES_NOTHING``, with the reason;
- each test ``QUEUES_WORK`` names exists;
- the routes in ``NOT_FOR_CLIENTS``, for development only, are in neither
  list, and are not in the published schema;
- a route whose endpoint, or one of its dependencies, calls one of the
  functions that queue jobs (``QUEUEING_CALLS``) is in ``QUEUES_WORK``, and a
  route in ``QUEUES_WORK`` calls one.

The last check reads each endpoint's own code, one level deep: a new way of
queueing work that none of ``QUEUEING_CALLS`` covers is caught only by the
first check, which makes whoever adds a route say which list it belongs to.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi import routing as fastapi_routing
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings

TESTS = Path(__file__).parent

#: Each route that queues work, by operation id, and the tests that send it twice.
QUEUES_WORK: dict[str, tuple[str, ...]] = {
    "jobs_retry": ("test_jobs_api.py::test_retry_is_idempotent",),
    "libraries_relayout": (
        "test_relayout.py::test_the_move_tells_players_the_old_and_the_new_paths",
        "test_relayout.py::test_a_request_while_one_runs_queues_one_behind_it",
    ),
    "libraries_check": ("test_reconcile.py::test_a_check_asked_for_twice_is_one_job",),
    "performances_check": ("test_reconcile.py::test_a_check_asked_for_twice_is_one_job",),
    "performances_republish": ("test_reconcile.py::test_a_republish_asked_for_twice_is_one_job",),
    "performances_download": (
        "test_reconcile.py::test_a_republish_without_its_working_copy_says_so_and_offers_a_download",
        "test_reconcile.py::test_download_again_stands_in_for_the_steps_stalled_behind_a_failed_render",
    ),
    "performances_edit": (
        "test_performance_edits_api.py::test_the_same_values_again_change_nothing_and_queue_nothing",
    ),
    "performances_replace_artwork": (
        "test_performance_edits_api.py::test_a_new_upload_replaces_the_old_file_and_the_same_one_changes_nothing",
    ),
    "performances_remove_artwork": (
        "test_performance_edits_api.py::test_removing_the_upload_twice_queues_one_republish",
    ),
    "performances_delete": ("test_trash.py::test_deleting_twice_is_refused",),
    "performances_restore": ("test_trash.py::test_restoring_twice_queues_one_restore",),
    "tracklists_activate": (
        "test_tracklists_api.py::test_switching_to_another_tracklist_twice_queues_one_republish",
        "test_tracklists_api.py::test_switching_to_the_active_tracklist_records_the_choice_and_queues_nothing",
    ),
    "tracklists_save_edit": (
        "test_tracklists_api.py::test_a_saved_edit_is_a_new_active_tracklist_that_keeps_the_original_and_republishes",
    ),
    "ingest_previews_create": ("test_ingest_api.py::test_a_preview_is_a_job_queued_once",),
    "ingest_previews_confirm": ("test_ingest_api.py::test_confirming_adds_the_item_once",),
    "ingest_previews_subscribe": ("test_subscriptions_api.py::test_subscribing_twice_is_refused",),
    "ingest_tracklists_submit": (
        "test_ingest_tracklists_api.py::test_a_submission_sent_twice_queues_one_import",
    ),
    "ingest_imports_queue": ("test_import_dir.py::test_the_import_route_queues_once",),
    "subscriptions_run": (
        "test_subscriptions_api.py::test_running_a_subscription_twice_queues_one_run",
    ),
}

_ACCOUNT = "changes the signed-in account or its sessions and keys; queues nothing"
_SETTING = "saves a setting or an instance; queues nothing"
_READ = "a request that reads or works something out, and keeps nothing"
_DIRECT = "answers with the result itself, at once; queues nothing"

#: Each route that changes something but queues no work, and why.
QUEUES_NOTHING: dict[str, str] = {
    "setup_create_admin": "creates the first administrator, once; refused after that",
    "auth_sign_in": _ACCOUNT,
    "auth_sign_out": _ACCOUNT,
    "auth_change_password": _ACCOUNT,
    "auth_first_password": _ACCOUNT,
    "auth_reset_password": _ACCOUNT,
    "auth_end_other_sessions": _ACCOUNT,
    "auth_create_key": _ACCOUNT,
    "auth_revoke_key": _ACCOUNT,
    "jobs_cancel": "cancels a job; queues nothing",
    "plugin_instances_create": _SETTING,
    "plugin_instances_update": _SETTING,
    "plugin_instances_delete": _SETTING,
    "plugin_instances_check_health": _DIRECT,
    "plugin_instances_send_test_notification": _DIRECT,
    "youtube_update_yt_dlp": _DIRECT,
    "libraries_create": _SETTING,
    "libraries_update": _SETTING + ": a new layout moves nothing until a relayout is asked for",
    "libraries_preview_layout": _READ,
    "libraries_set_check_schedule": _SETTING + ": the scheduler queues the check later",
    "subscriptions_check_schedule": _READ,
    "subscriptions_delete": "deletes the subscription and its schedule; queues nothing",
    "subscriptions_pause": "pauses the schedule; queues nothing",
    "subscriptions_resume": "resumes the schedule, which queues the next run later",
    "ingest_recognise": _READ,
    "ingest_previews_subscription_estimate": _READ,
    "ingest_tracklists_preview": _READ,
    "ingest_imports_scan": _READ,
    "tracklists_preview_edit": _READ,
}

#: Routes outside API-5, and why. Each still queues work, so it is in neither list.
NOT_FOR_CLIENTS: dict[str, str] = {
    "development_fake_jobs_create": "404 unless development.fake_jobs is on, for "
    "development and the browser tests; it queues a new fake job each time on purpose, "
    "and is left out of the published schema",
}

#: The functions an endpoint calls to queue work: the job backend's own two, and
#: the pipeline's helpers that call them.
QUEUEING_CALLS = frozenset(
    {
        "enqueue",
        "retry",
        "enqueue_chain",
        "request_check",
        "request_relayout",
        "request_republish",
        "republish",
        "_republished",
        "download_again",
        "queue_trash_job",
        "after_delete",
        "after_retry",
        "import_files",
        "add_item",
        "run_now",
        "subscribe",
        "queue_notify",
    }
)

READS = frozenset({"GET", "HEAD"})


@pytest.fixture
def apps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[FastAPI]:
    """The application outside Home Assistant and inside it, which adds routes."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")

    def settings(**kw: Any) -> Settings:
        return Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
            **kw,
        )

    return [
        create_app(settings()),
        create_app(settings(home_assistant=HomeAssistantSettings(enabled=True))),
    ]


def api_routes(app: FastAPI) -> Iterator[tuple[APIRoute, Dependant]]:
    """Every API route the app serves, with the dependencies FastAPI runs for it.

    As in ``test_authz_coverage.py``: later FastAPI versions keep an included
    router as one entry of ``app.routes``, and ``iter_route_contexts`` gives
    what it serves.
    """
    contexts = getattr(fastapi_routing, "iter_route_contexts", None)
    found = (
        [(route, route) for route in app.routes]
        if contexts is None
        else [(context.original_route, context) for context in contexts(app.routes)]
    )
    for route, served in found:
        dependant = getattr(served, "dependant", None)
        if isinstance(route, APIRoute) and dependant is not None:
            yield route, dependant


def changing_routes(apps: list[FastAPI]) -> dict[str, list[Callable[..., Any]]]:
    """Each route that changes something, by operation id, with the functions it runs."""
    found: dict[str, list[Callable[..., Any]]] = {}
    for app in apps:
        for route, dependant in api_routes(app):
            if not (route.methods or set()) - READS or route.operation_id is None:
                continue
            if route.operation_id in NOT_FOR_CLIENTS:
                continue
            found[route.operation_id] = [route.endpoint, *calls_of(dependant)]
    return found


def calls_of(dependant: Dependant) -> Iterator[Callable[..., Any]]:
    for dependency in dependant.dependencies:
        if dependency.call is not None:
            yield dependency.call
        yield from calls_of(dependency)


def called_names(function: Callable[..., Any]) -> set[str]:
    """The names a function calls in its own body: ``f(...)`` and ``x.f(...)``."""
    try:
        source = textwrap.dedent(inspect.getsource(inspect.unwrap(function)))
    except (OSError, TypeError):  # a class or a builtin: nothing of ours to read
        return set()
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                names.add(node.func.attr)
            elif isinstance(node.func, ast.Name):
                names.add(node.func.id)
    return names


def queues(functions: list[Callable[..., Any]]) -> set[str]:
    return {name for function in functions for name in called_names(function)} & QUEUEING_CALLS


def test_every_route_that_changes_something_is_listed_once(apps: list[FastAPI]):
    routes = set(changing_routes(apps))
    both = set(QUEUES_WORK) & set(QUEUES_NOTHING)
    assert not both, f"in both lists: {sorted(both)}"
    unlisted = routes - set(QUEUES_WORK) - set(QUEUES_NOTHING)
    assert not unlisted, (
        f"not listed: {sorted(unlisted)}. A route that queues work goes in QUEUES_WORK, with "
        "a test that sends it twice (API-5); any other in QUEUES_NOTHING, with the reason."
    )
    stale = (set(QUEUES_WORK) | set(QUEUES_NOTHING)) - routes
    assert not stale, f"listed but no longer a route: {sorted(stale)}"


def test_the_routes_outside_api_5_are_not_in_the_schema(apps: list[FastAPI]):
    for app in apps:
        published = {
            operation.get("operationId")
            for methods in app.openapi()["paths"].values()
            for operation in methods.values()
        }
        assert published & set(NOT_FOR_CLIENTS) == set()
        served = {route.operation_id for route, _ in api_routes(app)}
        assert set(NOT_FOR_CLIENTS) <= served, "listed but no longer a route"


def test_each_named_test_exists():
    missing: list[str] = []
    for operation, tests in QUEUES_WORK.items():
        assert tests, f"{operation}: no test"
        for test in tests:
            file, name = test.split("::")
            tree = ast.parse((TESTS / file).read_text(encoding="utf-8"))
            defined = {
                node.name
                for node in tree.body
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            }
            if name not in defined:
                missing.append(f"{operation}: {test}")
    assert missing == []


def test_the_routes_that_queue_work_are_the_listed_ones(apps: list[FastAPI]):
    routes = changing_routes(apps)
    unlisted = sorted(
        f"{operation} calls {sorted(queues(functions))}"
        for operation, functions in routes.items()
        if operation not in QUEUES_WORK and queues(functions)
    )
    assert unlisted == [], "these queue work: move them to QUEUES_WORK, with a test"
    idle = sorted(
        operation
        for operation, functions in routes.items()
        if operation in QUEUES_WORK and not queues(functions)
    )
    assert idle == [], "listed in QUEUES_WORK but call none of QUEUEING_CALLS"
