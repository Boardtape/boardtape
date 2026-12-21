# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Load plugin classes from entry points; a failing plugin never takes the app down.

An entry point is quarantined (kept out of the app, reported with its error) when:

- importing it raises anything, ``SystemExit`` included (only ``KeyboardInterrupt``
  propagates);
- it is not a class, or the class has no string ``id``, or the ``id`` doesn't
  match :data:`PLUGIN_ID_RE` (1-64 characters of lowercase ASCII letters, digits,
  ``_`` and ``-``, starting with a letter or digit): ids end up in database rows,
  URLs and secret names;
- its ``version`` isn't a non-empty string, ``capabilities`` isn't a frozenset
  of strings, ``config_model`` isn't a pydantic model class or holds a secret
  anywhere but in a top-level ``SecretStr`` field (``secret_fields``), or (for sources)
  the class's default ``rate_limit`` isn't a ``RateLimitPolicy`` (an instance
  may replace it with its own, ADR-0011), or its ``thumbnail_hosts``, if it
  declares any, isn't a frozenset of host names, ``*.`` wildcards and IP
  addresses (``boardtape_sdk.check_hosts``), or, for a plugin of any kind, the
  ``hosts`` it declares on its class are not (ADR-0028): the core needs all of
  them to build and schedule an instance;
- it lacks the lifecycle methods (``health``, ``aclose``), its group's methods,
  or the methods of a capability it declares (``CAPABILITY_METHODS``: for
  ``boardtape.sources``, ``resolve`` when it declares the ``resolve``
  capability; for ``boardtape.setlists``, ``accepts`` + ``import_`` for
  ``import``, ``search`` for ``search``, and at least one of the two), or one
  of them is sync where the protocol says async (or the other way round);
- the entry point's name differs from the class's ``id``;
- its ``requires_sdk`` is missing, not a valid version specifier, or does not
  include the installed ``boardtape-sdk`` (pre-releases count, so dev builds of
  the SDK satisfy ``>=0.1.0.dev0``);
- another entry point in the same group claims the same ``id``. If one of them
  ships with Boardtape itself it is kept; all others are quarantined, so a
  third-party package can't shadow or knock out a first-party plugin.

A distribution whose metadata cannot be read (an ``entry_points.txt`` that is not
UTF-8, a file the server may not read) would make ``entry_points()`` raise for
every plugin. When it does, each distribution is read on its own instead: the
unreadable ones are quarantined with ``group`` empty, since their groups are
unknown, and every other plugin still loads (see :func:`discover`).

"Ships with Boardtape" is decided by the code, not by the distribution name
(any package can call itself ``boardtape``, and an entry point may have no
distribution at all): the entry point must name a module in
``boardtape.builtin``, and the class it loads must be defined in a module of
that package, be that module's attribute of the same name, and that module's
file must live in the package's directory (see :func:`is_first_party`).
"""

from __future__ import annotations

import importlib.util
import inspect
import logging
import os
import re
import sys
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from importlib.metadata import Distribution, EntryPoint, distributions, entry_points

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel

import boardtape_sdk
from boardtape_sdk import RateLimitPolicy, check_hosts

from .secret_fields import unsupported_secrets

log = logging.getLogger(__name__)

GROUPS = ("boardtape.sources", "boardtape.setlists", "boardtape.storage", "boardtape.players")
#: The package that holds the plugins shipped with Boardtape.
BUILTIN_PACKAGE = "boardtape.builtin"
#: What a plugin id looks like, e.g. ``youtube``, ``music_assistant`` or ``1001tracklists``.
PLUGIN_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")

LIFECYCLE = ("health", "aclose")
GROUP_METHODS: dict[str, tuple[str, ...]] = {
    "boardtape.sources": ("claims", "discover", "metadata", "download"),
    "boardtape.setlists": (),
    "boardtape.storage": (
        "create_marker",
        "check_marker",
        "put",
        "get",
        "stat",
        "move",
        "delete",
        "trash",
        "restore",
        "purge",
        "iter_objects",
        "local_path",
        "presign_get",
    ),
    "boardtape.players": ("wants", "notify"),
}
SOURCE_CAPABILITY_METHODS: dict[str, tuple[str, ...]] = {
    "resolve": ("resolve",),
}
SETLIST_CAPABILITY_METHODS: dict[str, tuple[str, ...]] = {
    "import": ("accepts", "import_"),
    "search": ("search",),
}
#: The methods each capability adds to its group's, for a plugin that declares it.
CAPABILITY_METHODS: dict[str, dict[str, tuple[str, ...]]] = {
    "boardtape.sources": SOURCE_CAPABILITY_METHODS,
    "boardtape.setlists": SETLIST_CAPABILITY_METHODS,
}
# How each method is called. Anything not listed here is a coroutine (async def).
SYNC_METHODS = frozenset({"claims", "accepts", "local_path", "wants"})
# Return an async iterator: an async generator, or a plain function returning one.
ITERATOR_METHODS = frozenset({"discover", "iter_objects"})


@dataclass(frozen=True)
class LoadedPlugin:
    group: str
    name: str
    cls: type
    #: The distribution's name, for messages only: never trusted (see is_first_party).
    distribution: str | None
    #: Shipped with Boardtape (see :func:`is_first_party`).
    first_party: bool = False


@dataclass(frozen=True)
class QuarantinedPlugin:
    #: Empty for a distribution whose metadata could not be read: its groups are unknown.
    group: str
    name: str
    value: str
    error: str
    #: The class's version if it got that far, else its distribution's; None when unknown.
    version: str | None = None


class PluginRejected(Exception):
    """The entry point loaded but is not a usable plugin."""


def sdk_version() -> Version:
    return Version(boardtape_sdk.__version__)


def _required_methods(group: str, cls: type) -> tuple[str, ...]:
    required = LIFECYCLE + GROUP_METHODS.get(group, ())
    by_capability = CAPABILITY_METHODS.get(group, {})
    capabilities = getattr(cls, "capabilities", frozenset())
    kinds = [c for c in by_capability if c in capabilities]
    if group == "boardtape.setlists" and not kinds:
        raise PluginRejected("a setlist plugin must declare the 'import' or 'search' capability")
    for kind in kinds:
        required += by_capability[kind]
    return required


def _method_problem(name: str, method: object) -> str | None:
    if not callable(method):
        return "missing"
    if name in ITERATOR_METHODS:
        if inspect.iscoroutinefunction(method):
            return "async def (must return an async iterator)"
        return None
    if name in SYNC_METHODS:
        if inspect.iscoroutinefunction(method) or inspect.isasyncgenfunction(method):
            return "async (must be a plain def)"
        return None
    if not inspect.iscoroutinefunction(method):
        return "not async def"
    return None


def _check_attributes(group: str, ep: EntryPoint, obj: type) -> None:
    version = getattr(obj, "version", None)
    if not isinstance(version, str) or not version.strip():
        raise PluginRejected(f"{ep.value} does not declare a string 'version'")
    capabilities = getattr(obj, "capabilities", None)
    if not isinstance(capabilities, frozenset) or not all(isinstance(c, str) for c in capabilities):
        raise PluginRejected(f"{ep.value}: 'capabilities' must be a frozenset of strings")
    config_model = getattr(obj, "config_model", None)
    if not (isinstance(config_model, type) and issubclass(config_model, BaseModel)):
        raise PluginRejected(f"{ep.value}: 'config_model' must be a pydantic model class")
    unsupported = unsupported_secrets(config_model)
    if unsupported:
        raise PluginRejected(
            f"{ep.value}: config_model field(s) {', '.join(unsupported)} hold a secret Boardtape "
            "cannot store: declare each secret as a top-level SecretStr field"
        )
    if group == "boardtape.sources" and not isinstance(
        getattr(obj, "rate_limit", None), RateLimitPolicy
    ):
        raise PluginRejected(f"{ep.value}: a source must declare a RateLimitPolicy 'rate_limit'")
    if hasattr(obj, "hosts"):
        try:
            check_hosts(getattr(obj, "hosts", None))
        except ValueError as exc:
            raise PluginRejected(f"{ep.value}: 'hosts': {exc}") from None
    if group == "boardtape.sources" and hasattr(obj, "thumbnail_hosts"):
        try:
            check_hosts(getattr(obj, "thumbnail_hosts", None))
        except ValueError as exc:
            raise PluginRejected(f"{ep.value}: 'thumbnail_hosts': {exc}") from None


def _check(group: str, ep: EntryPoint, obj: object) -> type:
    if not isinstance(obj, type):
        raise PluginRejected(f"{ep.value} is a {type(obj).__name__}, not a class")
    plugin_id = getattr(obj, "id", None)
    if not isinstance(plugin_id, str) or not plugin_id:
        raise PluginRejected(f"{ep.value} does not declare a string 'id'")
    if not PLUGIN_ID_RE.fullmatch(plugin_id):
        raise PluginRejected(
            f"{ep.value} has an invalid id {plugin_id!r}: use 1-64 lowercase letters, digits, "
            "'_' or '-', starting with a letter or digit"
        )
    if plugin_id != ep.name:
        raise PluginRejected(f"entry point name {ep.name!r} does not match id {plugin_id!r}")
    requires = getattr(obj, "requires_sdk", None)
    if not isinstance(requires, str) or not requires.strip():
        raise PluginRejected(f"{ep.value} does not declare requires_sdk")
    try:
        spec = SpecifierSet(requires)
    except InvalidSpecifier as exc:
        raise PluginRejected(f"invalid requires_sdk {requires!r}: {exc}") from exc
    try:
        installed = sdk_version()
    except InvalidVersion as exc:
        raise PluginRejected(f"installed boardtape-sdk has no valid version: {exc}") from exc
    if not spec.contains(installed, prereleases=True):
        raise PluginRejected(f"requires boardtape-sdk {requires}, installed is {installed}")
    _check_attributes(group, ep, obj)
    problems = {
        m: problem
        for m in _required_methods(group, obj)
        if (problem := _method_problem(m, getattr(obj, m, None)))
    }
    missing = [m for m, problem in problems.items() if problem == "missing"]
    if missing:
        raise PluginRejected(f"{ep.value} is missing {', '.join(missing)} for {group}")
    if problems:
        detail = "; ".join(f"{m}: {problem}" for m, problem in problems.items())
        raise PluginRejected(f"{ep.value} has methods of the wrong kind for {group}: {detail}")
    return obj


def _in_builtin_package(module: str) -> bool:
    return module.startswith(BUILTIN_PACKAGE + ".")


def _builtin_directory() -> str | None:
    spec = importlib.util.find_spec(BUILTIN_PACKAGE)
    locations = list(spec.submodule_search_locations or []) if spec is not None else []
    return os.path.realpath(locations[0]) if len(locations) == 1 else None


def is_first_party(ep_value: str, cls: type) -> bool:
    """Is ``cls``, loaded from the entry point value ``ep_value``, a built-in plugin?

    Decided by the code, never by the distribution name. All of these must hold:
    ``ep_value`` names a module in ``boardtape.builtin``; ``cls.__module__`` is
    such a module; ``cls`` really is that module's attribute of the same name
    (``__module__`` alone can be set to anything); and the module's file is in
    the directory of the ``boardtape.builtin`` package. Another package's entry
    point may still name a built-in class: it then loads that same class, which
    is harmless.
    """
    module_name = cls.__module__
    if not _in_builtin_package(ep_value.partition(":")[0].strip()):
        return False
    if not _in_builtin_package(module_name):
        return False
    module = sys.modules.get(module_name)
    found: object = module
    for part in cls.__qualname__.split("."):
        found = getattr(found, part, None)
    if found is not cls:
        return False
    directory = _builtin_directory()
    file = getattr(module, "__file__", None)
    if directory is None or not isinstance(file, str):
        return False
    return os.path.realpath(file).startswith(directory + os.sep)


def _version_of(ep: EntryPoint, obj: object) -> str | None:
    """The version to report for a quarantined plugin: never raises, whatever is broken."""
    for read in (
        lambda: getattr(obj, "version", None),
        lambda: ep.dist.version if ep.dist is not None else None,
    ):
        try:
            version = read()
        except KeyboardInterrupt:
            raise
        except BaseException:  # the plugin's own code, or unreadable metadata
            continue
        if isinstance(version, str) and version.strip():
            return version
    return None


def _load(group: str, ep: EntryPoint) -> LoadedPlugin | QuarantinedPlugin:
    obj: object = None
    try:
        obj = ep.load()
        cls = _check(group, ep, obj)
        first_party = is_first_party(ep.value, cls)
        # Reads the distribution's METADATA, which may be missing or not UTF-8.
        dist = ep.dist.name if ep.dist is not None else None
    except KeyboardInterrupt:
        raise
    except BaseException as exc:  # quarantine anything a plugin raises, SystemExit too
        log.warning("quarantined plugin %s:%s: %s", group, ep.name, exc)
        return QuarantinedPlugin(group, ep.name, ep.value, _describe(exc), _version_of(ep, obj))
    return LoadedPlugin(group, ep.name, cls, dist, first_party)


def _dedupe(
    results: list[LoadedPlugin | QuarantinedPlugin],
) -> list[LoadedPlugin | QuarantinedPlugin]:
    claims: dict[tuple[str, str], list[tuple[int, LoadedPlugin]]] = defaultdict(list)
    for index, result in enumerate(results):
        if isinstance(result, LoadedPlugin):
            claims[(result.group, result.name)].append((index, result))
    out = list(results)
    for (group, plugin_id), claimants in claims.items():
        if len(claimants) < 2:
            continue
        # Several first-party claimants are all Boardtape's own code (another
        # package's entry point naming a built-in class loads that class): keep one.
        first_party = [i for i, p in claimants if p.first_party]
        keep = first_party[0] if first_party else None
        owners = ", ".join(str(p.distribution) for _, p in claimants)
        error = f"duplicate plugin id {plugin_id!r} in {group} (provided by {owners})"
        for index, plugin in claimants:
            if index == keep:
                continue
            log.warning("quarantined plugin %s:%s: %s", group, plugin_id, error)
            value = f"{plugin.cls.__module__}:{plugin.cls.__qualname__}"
            out[index] = QuarantinedPlugin(
                group,
                plugin.name,
                value,
                f"PluginRejected: {error}",
                getattr(plugin.cls, "version", None),
            )
    return out


def _where(dist: Distribution) -> str:
    # PathDistribution keeps its .dist-info directory in _path; the public API
    # has no name for a distribution whose metadata can't be read.
    path = getattr(dist, "_path", None)
    return os.fspath(path) if isinstance(path, os.PathLike | str) else repr(dist)


def _read_each_distribution(
    groups: tuple[str, ...], dists: Iterable[Distribution]
) -> tuple[dict[str, list[EntryPoint]], list[QuarantinedPlugin]]:
    """``entry_points()`` one distribution at a time, quarantining unreadable ones.

    As ``entry_points()`` does, only the first distribution of each name on
    ``sys.path`` counts.
    """
    found: dict[str, list[EntryPoint]] = {group: [] for group in groups}
    broken: list[QuarantinedPlugin] = []
    seen: set[str] = set()
    for dist in dists:
        try:
            name = dist.name  # None on Python 3.12 when METADATA is missing
            key = canonicalize_name(name) if isinstance(name, str) else None
            if key is not None and key in seen:
                continue
            eps = list(dist.entry_points)
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            where = _where(dist)
            log.warning("quarantined plugin distribution %s: %s", where, exc)
            broken.append(QuarantinedPlugin("", os.path.basename(where), where, _describe(exc)))
            continue
        if key is not None:
            seen.add(key)
        for ep in eps:
            if ep.group in found:
                found[ep.group].append(ep)
    return found, broken


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def discover(groups: tuple[str, ...] = GROUPS) -> list[LoadedPlugin | QuarantinedPlugin]:
    try:
        by_group = {group: list(entry_points(group=group)) for group in groups}
        broken: list[QuarantinedPlugin] = []
    except KeyboardInterrupt:
        raise
    except Exception:  # one distribution's metadata is unreadable: find out which
        by_group, broken = _read_each_distribution(groups, distributions())
    results: list[LoadedPlugin | QuarantinedPlugin] = [*broken]
    results += [_load(group, ep) for group in groups for ep in by_group[group]]
    return _dedupe(results)
