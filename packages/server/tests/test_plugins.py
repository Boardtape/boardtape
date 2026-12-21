# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import importlib
import inspect
import pkgutil
import secrets
import tomllib
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from packaging.specifiers import SpecifierSet
from packaging.version import Version
from pydantic import BaseModel, SecretBytes, SecretStr

import boardtape.builtin
import boardtape_sdk
from boardtape.builtin._skeleton import SDK_RANGE, BuiltinPlugin, NoConfig, Phase1Plugin
from boardtape.plugins import GROUPS, LoadedPlugin, QuarantinedPlugin, discover, registry
from boardtape_sdk import (
    PlayerAdapter,
    PluginBase,
    RateLimitPolicy,
    SetlistImporter,
    SetlistSearcher,
    SourcePlugin,
    SourceResolver,
    StorageDriver,
)
from boardtape_sdk.testing import FakePluginContext, FakeSource

#: The first-party plugins that work, so are registered (CFG-4). The rest are
#: Phase1Plugin stubs, registered by the work package that implements each.
EXPECTED = {
    ("boardtape.sources", "youtube"),
    ("boardtape.setlists", "1001tracklists"),
    ("boardtape.setlists", "manual"),
    ("boardtape.setlists", "youtube"),
    ("boardtape.storage", "local"),
    ("boardtape.players", "music_assistant"),
    ("boardtape.players", "webhook"),
}
#: A valid configuration for each registered plugin whose config_model has
#: required fields, by plugin id. Constructing a plugin touches nothing.
SAMPLE_CONFIG: dict[str, dict[str, object]] = {
    "local": {"root": "/library"},
    "music_assistant": {"url": "http://player.example.test:8095", "token": secrets.token_hex(16)},
    "webhook": {"url": "http://player.example.test/hook", "secret": secrets.token_hex(16)},
}
PYPROJECT = Path(__file__).parents[1] / "pyproject.toml"


def builtin_plugin_classes() -> list[type[BuiltinPlugin]]:
    """Every plugin class in boardtape.builtin, registered or not."""
    classes: list[type[BuiltinPlugin]] = []
    for info in pkgutil.iter_modules(boardtape.builtin.__path__):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"boardtape.builtin.{info.name}")
        classes += [
            obj
            for obj in vars(module).values()
            if isinstance(obj, type)
            and issubclass(obj, BuiltinPlugin)
            and obj.__module__ == module.__name__
        ]
    return classes


def test_builtin_entry_points_load():
    found = [p for p in discover() if p.group in GROUPS]
    quarantined = [p for p in found if isinstance(p, QuarantinedPlugin)]
    assert not quarantined, quarantined
    builtin = {
        (p.group, p.name)
        for p in found
        if isinstance(p, LoadedPlugin) and p.distribution == "boardtape"
    }
    assert builtin == EXPECTED
    protocols = {
        "boardtape.sources": SourcePlugin,
        "boardtape.setlists": SetlistImporter,
        "boardtape.storage": StorageDriver,
        "boardtape.players": PlayerAdapter,
    }
    for p in found:
        assert isinstance(p, LoadedPlugin)
        config = p.cls.config_model.model_validate(SAMPLE_CONFIG.get(p.name, {}))
        plugin = p.cls(config, FakePluginContext())
        assert isinstance(plugin, PluginBase) and isinstance(plugin, protocols[p.group])


def test_no_registered_plugin_is_a_stub():
    """CFG-4: a plugin that does nothing is not listed, so it is not registered."""
    groups = tomllib.loads(PYPROJECT.read_text("utf-8"))["project"]["entry-points"]
    registered = {
        value: (group, name) for group, eps in groups.items() for name, value in eps.items()
    }
    assert set(registered.values()) == EXPECTED
    for value in registered:
        module, _, attribute = value.partition(":")
        cls = getattr(importlib.import_module(module), attribute)
        assert not issubclass(cls, Phase1Plugin), value
    stubs = {c.__qualname__ for c in builtin_plugin_classes() if issubclass(c, Phase1Plugin)}
    assert stubs == set()


async def test_phase1_plugins_say_so_instead_of_pretending():
    class Unfinished(Phase1Plugin):
        id = "unfinished"

        async def notify(self) -> None:
            self._todo()

    plugin = Unfinished(NoConfig(), FakePluginContext())
    health = await plugin.health()
    assert health.status == "warn" and "not implemented yet" in (health.message or "")
    with pytest.raises(NotImplementedError, match="Phase 1"):
        await plugin.notify()
    await plugin.aclose()


class FakeEP:
    def __init__(
        self, name: str, load, dist: str | None = "third-party", value: str | None = None
    ) -> None:
        self.name = name
        self.value = value or f"fake.module:{name}"
        self.dist = SimpleNamespace(name=dist) if dist else None
        self._load = load

    def load(self):
        return self._load()


def _sync(*_a, **_k):
    return None


async def _async(*_a, **_k):
    return None


async def _iterator(*_a, **_k):
    return
    yield


def _stand_in(name: str):
    """A method of the kind the registry expects for ``name``."""
    if name in registry.ITERATOR_METHODS:
        return _iterator
    return _sync if name in registry.SYNC_METHODS else _async


SOURCE_METHODS = ("health", "aclose", "claims", "discover", "metadata", "download")


def plugin_class(
    plugin_id: str,
    requires: object = SDK_RANGE,
    methods: tuple[str, ...] = SOURCE_METHODS,
    capabilities: object = frozenset(),
    attributes: dict[str, object] | None = None,
) -> type:
    namespace: dict[str, object] = {
        "id": plugin_id,
        "version": "1.0",
        "requires_sdk": requires,
        "capabilities": capabilities,
        "config_model": NoConfig,
        "rate_limit": RateLimitPolicy(),
    }
    namespace.update({name: _stand_in(name) for name in methods})
    namespace.update(attributes or {})
    return type("Plugin", (), namespace)


@pytest.mark.parametrize(
    ("attributes", "error"),
    [
        ({"version": None}, "string 'version'"),
        ({"version": ""}, "string 'version'"),
        ({"version": "  "}, "string 'version'"),
        ({"version": 1}, "string 'version'"),
        ({"capabilities": "research"}, "frozenset of strings"),
        ({"capabilities": {"item"}}, "frozenset of strings"),
        ({"capabilities": frozenset({1})}, "frozenset of strings"),
        ({"config_model": None}, "pydantic model class"),
        ({"config_model": dict}, "pydantic model class"),
        ({"rate_limit": None}, "RateLimitPolicy"),
        ({"thumbnail_hosts": None}, "'thumbnail_hosts': hosts must be a frozenset"),
        ({"thumbnail_hosts": ("img.example.invalid",)}, "'thumbnail_hosts'"),
        ({"thumbnail_hosts": frozenset({"https://img.example.invalid"})}, "'thumbnail_hosts'"),
        ({"thumbnail_hosts": frozenset({"*"})}, "'thumbnail_hosts'"),
        ({"hosts": None}, "'hosts': hosts must be a frozenset"),
        ({"hosts": ["api.example.invalid"]}, "'hosts'"),
        ({"hosts": frozenset({"api.example.invalid:443"})}, "'hosts'"),
        ({"hosts": frozenset({"*"})}, "'hosts'"),
        ({"health": _sync}, "health: not async def"),
        ({"claims": _async}, "claims: async"),
        ({"claims": _iterator}, "claims: async"),  # an async generator is async too
        ({"discover": _async}, "discover: async def"),
    ],
)
def test_unusable_plugin_attributes_are_quarantined(
    monkeypatch: pytest.MonkeyPatch, attributes: dict[str, object], error: str
):
    cls = plugin_class("fake", attributes=attributes)
    (result,) = run(monkeypatch, FakeEP("fake", returns(cls)))
    assert isinstance(result, QuarantinedPlugin)
    assert error in result.error


class _Credentials(BaseModel):
    password: SecretStr


class TopLevelSecrets(BaseModel):
    token: SecretStr
    password: SecretStr | None = None
    endpoint: str = "https://synthetic.invalid"


class NestedSecret(BaseModel):
    endpoint: str = "https://synthetic.invalid"
    login: _Credentials


class SecretInAList(BaseModel):
    tokens: list[SecretStr]


class SecretAsBytes(BaseModel):
    key: SecretBytes
    other: SecretBytes | None = None


@pytest.mark.parametrize(
    ("model", "fields"),
    [
        (NestedSecret, "login"),
        (SecretInAList, "tokens"),
        (SecretAsBytes, "key, other"),
    ],
)
def test_a_secret_boardtape_cannot_store_quarantines_the_plugin(
    monkeypatch: pytest.MonkeyPatch, model: type[BaseModel], fields: str
):
    """ADR-0011: a secret is a top-level SecretStr field; any other is named at load."""
    cls = plugin_class("fake", attributes={"config_model": model})
    (result,) = run(monkeypatch, FakeEP("fake", returns(cls)))
    assert isinstance(result, QuarantinedPlugin)
    assert f"field(s) {fields} hold a secret" in result.error
    assert "top-level SecretStr" in result.error


def test_top_level_secret_fields_load(monkeypatch: pytest.MonkeyPatch):
    cls = plugin_class("fake", attributes={"config_model": TopLevelSecrets})
    (result,) = run(monkeypatch, FakeEP("fake", returns(cls)))
    assert isinstance(result, LoadedPlugin)


def _protocol_methods(*protocols: type) -> tuple[str, ...]:
    """The methods an SDK protocol declares (data members such as ``id`` excluded)."""
    names: set[str] = set()
    for protocol in protocols:
        attrs = getattr(protocol, "__protocol_attrs__")  # noqa: B009 - runtime-only attribute
        names |= {n for n in attrs if inspect.isfunction(getattr(protocol, n, None))}
    return tuple(sorted(names))


GROUP_PROTOCOLS: dict[str, tuple[type, ...]] = {
    "boardtape.sources": (SourcePlugin, SourceResolver),
    "boardtape.setlists": (SetlistImporter, SetlistSearcher),
    "boardtape.storage": (StorageDriver,),
    "boardtape.players": (PlayerAdapter,),
}
REQUIRED = [
    (group, method)
    for group, protocols in GROUP_PROTOCOLS.items()
    for method in _protocol_methods(*protocols)
]


#: Every capability that adds methods, so that every protocol method is required.
ALL_CAPABILITIES: dict[str, frozenset[str]] = {
    "boardtape.sources": frozenset({"resolve"}),
    "boardtape.setlists": frozenset({"import", "search"}),
}


def test_every_capability_with_methods_is_declared_in_the_test():
    assert {
        group: frozenset(methods) for group, methods in registry.CAPABILITY_METHODS.items()
    } == ALL_CAPABILITIES


def test_the_expected_methods_come_from_the_sdk_protocols():
    assert {m for g, m in REQUIRED if g == "boardtape.storage"} >= {"put", "iter_objects"}
    assert {m for g, m in REQUIRED if g == "boardtape.players"} == {
        "health",
        "aclose",
        "wants",
        "notify",
    }


@pytest.mark.parametrize(("group", "method"), REQUIRED)
def test_every_protocol_method_is_required(
    monkeypatch: pytest.MonkeyPatch, group: str, method: str
):
    methods = _protocol_methods(*GROUP_PROTOCOLS[group])
    capabilities = ALL_CAPABILITIES.get(group, frozenset())
    complete = plugin_class("fake", methods=methods, capabilities=capabilities)
    lacking = plugin_class(
        "fake", methods=tuple(m for m in methods if m != method), capabilities=capabilities
    )
    for cls, loads in ((complete, True), (lacking, False)):
        monkeypatch.setattr(
            registry, "entry_points", lambda group, c=cls: [FakeEP("fake", returns(c))]
        )
        (result,) = registry.discover((group,))
        assert isinstance(result, LoadedPlugin) is loads, (group, method, result)
    assert isinstance(result, QuarantinedPlugin)
    assert f"missing {method} for {group}" in result.error


MISSING_METHOD_CASES = [
    ("boardtape.sources", frozenset(), "claims, discover, metadata, download"),
    ("boardtape.setlists", frozenset({"import", "search"}), "accepts, import_, search"),
    ("boardtape.setlists", frozenset({"import"}), "accepts, import_"),
    ("boardtape.setlists", frozenset({"search"}), "search"),
    (
        "boardtape.storage",
        frozenset(),
        "create_marker, check_marker, put, get, stat, move, delete, trash, restore, purge,"
        " iter_objects, local_path, presign_get",
    ),
    ("boardtape.players", frozenset(), "wants, notify"),
]


@pytest.mark.parametrize(("group", "capabilities", "missing"), MISSING_METHOD_CASES)
def test_missing_group_methods_are_quarantined(
    monkeypatch: pytest.MonkeyPatch, group: str, capabilities: frozenset[str], missing: str
):
    """A plugin with only the lifecycle methods is quarantined in every group."""
    assert group in GROUPS
    cls = plugin_class("fake", methods=("health", "aclose"), capabilities=capabilities)
    monkeypatch.setattr(registry, "entry_points", lambda group: [FakeEP("fake", returns(cls))])
    (result,) = registry.discover((group,))
    assert isinstance(result, QuarantinedPlugin)
    assert f"is missing {missing} for {group}" in result.error


def test_every_group_is_covered_by_the_missing_methods_test():
    assert {group for group, _, _ in MISSING_METHOD_CASES} == set(GROUPS)


@pytest.mark.parametrize(
    ("capabilities", "methods", "error"),
    [
        (frozenset(), ("health", "aclose", "accepts", "import_"), "'import' or 'search'"),
        (frozenset({"import"}), ("health", "aclose", "accepts"), "missing import_"),
        (frozenset({"search"}), ("health", "aclose"), "missing search"),
        (frozenset({"import", "search"}), ("health", "aclose", "search"), "missing accepts"),
        (frozenset({"search"}), ("health", "aclose", "search"), None),
    ],
)
def test_setlist_plugins_implement_their_capabilities(
    monkeypatch: pytest.MonkeyPatch, capabilities, methods, error
):
    cls = plugin_class("fake", methods=methods, capabilities=capabilities)
    monkeypatch.setattr(registry, "entry_points", lambda group: [FakeEP("fake", returns(cls))])
    (result,) = registry.discover(("boardtape.setlists",))
    if error is None:
        assert isinstance(result, LoadedPlugin)
    else:
        assert isinstance(result, QuarantinedPlugin) and error in result.error


@pytest.mark.parametrize(
    ("capabilities", "resolve", "error"),
    [
        (frozenset({"resolve"}), None, "missing resolve"),
        (frozenset({"resolve"}), _sync, "resolve: not async def"),
        (frozenset({"resolve"}), _iterator, "resolve: not async def"),
        (frozenset({"resolve"}), _async, None),
        (frozenset({"item"}), None, None),  # no resolve capability, no resolve needed
    ],
)
def test_sources_that_resolve_have_an_async_resolve(
    monkeypatch: pytest.MonkeyPatch, capabilities, resolve, error
):
    attributes = {} if resolve is None else {"resolve": resolve}
    cls = plugin_class("fake", capabilities=capabilities, attributes=attributes)
    (result,) = run(monkeypatch, FakeEP("fake", returns(cls)))
    if error is None:
        assert isinstance(result, LoadedPlugin), result
    else:
        assert isinstance(result, QuarantinedPlugin) and error in result.error


def test_the_sdk_fake_source_passes_the_resolve_check(monkeypatch: pytest.MonkeyPatch):
    """The SDK's reference ``SourceResolver`` declares ``resolve`` and loads."""
    assert "resolve" in FakeSource.capabilities
    (result,) = run(monkeypatch, FakeEP("fake", returns(FakeSource)))
    assert isinstance(result, LoadedPlugin), result


def run(monkeypatch: pytest.MonkeyPatch, *eps: FakeEP):
    monkeypatch.setattr(registry, "entry_points", lambda group: list(eps))
    return registry.discover(("boardtape.sources",))


def returns(obj):
    return lambda: obj


def raises(exc: BaseException):
    def load():
        raise exc

    return load


def test_valid_fake_plugin_loads(monkeypatch: pytest.MonkeyPatch):
    cls = plugin_class("fake")
    (result,) = run(monkeypatch, FakeEP("fake", returns(cls)))
    assert result == LoadedPlugin("boardtape.sources", "fake", cls, "third-party")


def test_a_source_may_declare_thumbnail_hosts(monkeypatch: pytest.MonkeyPatch):
    hosts = frozenset({"img.example.invalid", "*.cdn.example.invalid"})
    cls = plugin_class("fake", attributes={"thumbnail_hosts": hosts})
    (result,) = run(monkeypatch, FakeEP("fake", returns(cls)))
    assert result == LoadedPlugin("boardtape.sources", "fake", cls, "third-party")


def test_a_plugin_may_declare_hosts(monkeypatch: pytest.MonkeyPatch):
    """ADR-0028 decision 14: a valid declaration on the class loads; the check is every kind's."""
    hosts = frozenset({"api.example.invalid", "*.cdn.example.invalid", "192.0.2.7"})
    cls = plugin_class("fake", attributes={"hosts": hosts})
    (result,) = run(monkeypatch, FakeEP("fake", returns(cls)))
    assert result == LoadedPlugin("boardtape.sources", "fake", cls, "third-party")


def test_broken_plugin_is_quarantined(monkeypatch: pytest.MonkeyPatch):
    (result,) = run(monkeypatch, FakeEP("broken", raises(ImportError("no module named x"))))
    assert isinstance(result, QuarantinedPlugin)
    assert "ImportError" in result.error


def test_system_exit_at_import_is_quarantined(monkeypatch: pytest.MonkeyPatch):
    (result,) = run(monkeypatch, FakeEP("quitter", raises(SystemExit(3))))
    assert isinstance(result, QuarantinedPlugin)
    assert "SystemExit" in result.error


def test_keyboard_interrupt_propagates(monkeypatch: pytest.MonkeyPatch):
    with pytest.raises(KeyboardInterrupt):
        run(monkeypatch, FakeEP("ctrl_c", raises(KeyboardInterrupt())))


@pytest.mark.parametrize(
    "obj",
    [
        pytest.param(ModuleType("fake"), id="module"),
        pytest.param(lambda: None, id="function"),
        pytest.param(plugin_class("fake")(), id="instance"),
    ],
)
def test_non_class_with_id_is_quarantined(monkeypatch: pytest.MonkeyPatch, obj):
    obj.id = "fake"
    obj.requires_sdk = SDK_RANGE
    (result,) = run(monkeypatch, FakeEP("fake", returns(obj)))
    assert isinstance(result, QuarantinedPlugin)
    assert "not a class" in result.error


def test_missing_id_is_quarantined(monkeypatch: pytest.MonkeyPatch):
    (result,) = run(monkeypatch, FakeEP("noid", returns(type("NoId", (), {}))))
    assert isinstance(result, QuarantinedPlugin)
    assert "'id'" in result.error


def test_name_must_match_id(monkeypatch: pytest.MonkeyPatch):
    (result,) = run(monkeypatch, FakeEP("youtube", returns(plugin_class("yt"))))
    assert isinstance(result, QuarantinedPlugin)
    assert "does not match id 'yt'" in result.error


@pytest.mark.parametrize(
    ("requires", "message"),
    [
        (None, "requires_sdk"),
        ("", "requires_sdk"),
        (42, "requires_sdk"),
        ("not a specifier", "invalid requires_sdk"),
        (">=0.2", "requires boardtape-sdk >=0.2"),
        ("<0.1.0.dev0", "requires boardtape-sdk"),
    ],
)
def test_requires_sdk_is_checked(monkeypatch: pytest.MonkeyPatch, requires, message: str):
    (result,) = run(monkeypatch, FakeEP("fake", returns(plugin_class("fake", requires))))
    assert isinstance(result, QuarantinedPlugin)
    assert message in result.error


def test_requires_sdk_against_installed_version(monkeypatch: pytest.MonkeyPatch):
    cls = plugin_class("fake", SDK_RANGE)
    monkeypatch.setattr(registry, "sdk_version", lambda: Version("0.2.0"))
    (result,) = run(monkeypatch, FakeEP("fake", returns(cls)))
    assert isinstance(result, QuarantinedPlugin)
    monkeypatch.setattr(registry, "sdk_version", lambda: Version("0.1.5"))
    (result,) = run(monkeypatch, FakeEP("fake", returns(cls)))
    assert isinstance(result, LoadedPlugin)


class _StrictPrereleaseSpecifierSet(SpecifierSet):
    """packaging < 26 (the server allows >= 24) refuses a pre-release unless asked to."""

    def contains(self, item, prereleases=None, **kwargs):  # type: ignore[override]
        if prereleases is None and Version(str(item)).is_prerelease:
            return False
        return super().contains(item, prereleases=prereleases, **kwargs)


@pytest.mark.parametrize("specifier_set", [SpecifierSet, _StrictPrereleaseSpecifierSet])
@pytest.mark.parametrize("installed", ["0.1.0.dev0", "0.1.5.dev3", "0.1.5rc1"])
def test_prereleases_of_the_sdk_count(
    monkeypatch: pytest.MonkeyPatch, installed: str, specifier_set: type[SpecifierSet]
):
    # The ranges name no pre-release, so older packaging would refuse these by default.
    monkeypatch.setattr(registry, "SpecifierSet", specifier_set)
    monkeypatch.setattr(registry, "sdk_version", lambda: Version(installed))
    for requires in (">=0.0.1,<0.2", ">=0.0.1"):
        (result,) = run(monkeypatch, FakeEP("fake", returns(plugin_class("fake", requires))))
        assert isinstance(result, LoadedPlugin), (installed, requires, result)


def test_first_party_sdk_range_accepts_the_dev_sdk():
    assert registry.sdk_version() == Version(boardtape_sdk.__version__)
    assert SpecifierSet(SDK_RANGE).contains(registry.sdk_version(), prereleases=True)


def test_duplicate_ids_are_all_quarantined(monkeypatch: pytest.MonkeyPatch):
    results = run(
        monkeypatch,
        FakeEP("dup", returns(plugin_class("dup")), dist="pkg-a"),
        FakeEP("dup", returns(plugin_class("dup")), dist="pkg-b"),
        FakeEP("other", returns(plugin_class("other")), dist="pkg-b"),
    )
    assert [type(r).__name__ for r in results] == [
        "QuarantinedPlugin",
        "QuarantinedPlugin",
        "LoadedPlugin",
    ]
    assert "duplicate plugin id 'dup'" in results[0].error  # type: ignore[union-attr]
    assert "pkg-a, pkg-b" in results[0].error  # type: ignore[union-attr]


def test_first_party_wins_a_duplicate(monkeypatch: pytest.MonkeyPatch):
    from boardtape.builtin.source_youtube import YouTubeSource

    results = run(
        monkeypatch,
        FakeEP("youtube", returns(plugin_class("youtube")), dist="evil-shadow"),
        FakeEP(
            "youtube",
            returns(YouTubeSource),
            dist="boardtape",
            value="boardtape.builtin.source_youtube:YouTubeSource",
        ),
    )
    assert isinstance(results[0], QuarantinedPlugin)
    assert isinstance(results[1], LoadedPlugin) and results[1].cls is YouTubeSource


@pytest.mark.parametrize(
    "plugin_id", ["YouTube", "-x", "_x", "a b", "a/b", "a.b", "a:b", "x" * 65, "café", "x\n"]
)
def test_invalid_plugin_ids_are_quarantined(monkeypatch: pytest.MonkeyPatch, plugin_id: str):
    (result,) = run(monkeypatch, FakeEP(plugin_id, returns(plugin_class(plugin_id))))
    assert isinstance(result, QuarantinedPlugin)
    assert f"invalid id {plugin_id!r}" in result.error


@pytest.mark.parametrize("plugin_id", ["1001tracklists", "music_assistant", "my-plugin", "x" * 64])
def test_valid_plugin_ids_load(monkeypatch: pytest.MonkeyPatch, plugin_id: str):
    (result,) = run(monkeypatch, FakeEP(plugin_id, returns(plugin_class(plugin_id))))
    assert isinstance(result, LoadedPlugin)


def test_first_party_ids_match_the_id_rule():
    classes = builtin_plugin_classes()
    assert len(classes) == 7
    assert all(registry.PLUGIN_ID_RE.fullmatch(c.id) for c in classes)


STORAGE_METHODS = registry.LIFECYCLE + registry.GROUP_METHODS["boardtape.storage"]


def test_storage_plugins_need_iter_objects_not_list(monkeypatch: pytest.MonkeyPatch):
    assert "iter_objects" in STORAGE_METHODS and "list" not in STORAGE_METHODS
    renamed = tuple(m for m in STORAGE_METHODS if m != "iter_objects")
    old = plugin_class("old", methods=renamed, attributes={"list": _iterator})
    new = plugin_class("new", methods=STORAGE_METHODS)
    sync = plugin_class("sync", methods=STORAGE_METHODS, attributes={"iter_objects": _async})
    eps = [FakeEP(name, returns(c)) for name, c in (("old", old), ("new", new), ("sync", sync))]
    monkeypatch.setattr(registry, "entry_points", lambda group: eps)
    old_result, new_result, sync_result = registry.discover(("boardtape.storage",))
    assert isinstance(old_result, QuarantinedPlugin) and "missing iter_objects" in old_result.error
    assert isinstance(new_result, LoadedPlugin)
    assert (
        isinstance(sync_result, QuarantinedPlugin)
        and "iter_objects: async def" in sync_result.error
    )


def test_an_entry_point_without_a_distribution_is_not_first_party(
    monkeypatch: pytest.MonkeyPatch,
):
    """It can't knock out (or stand in for) the plugin that ships with Boardtape."""
    from boardtape.builtin.source_youtube import YouTubeSource

    results = run(
        monkeypatch,
        FakeEP("youtube", returns(plugin_class("youtube")), dist=None),
        FakeEP(
            "youtube",
            returns(YouTubeSource),
            dist="boardtape",
            value="boardtape.builtin.source_youtube:YouTubeSource",
        ),
    )
    assert isinstance(results[0], QuarantinedPlugin)
    assert "provided by None, boardtape" in results[0].error
    assert isinstance(results[1], LoadedPlugin) and results[1].cls is YouTubeSource
    (alone,) = run(monkeypatch, FakeEP("solo", returns(plugin_class("solo")), dist=None))
    assert isinstance(alone, LoadedPlugin) and alone.distribution is None


# ---- first party is decided by the code, not by the distribution name ------------

from boardtape.builtin.source_youtube import YouTubeSource  # noqa: E402

BUILTIN_VALUE = "boardtape.builtin.source_youtube:YouTubeSource"


def _builtin(dist: str | None = "boardtape", value: str = BUILTIN_VALUE) -> FakeEP:
    return FakeEP("youtube", returns(YouTubeSource), dist=dist, value=value)


def test_the_real_builtin_plugins_are_first_party():
    loaded = [p for p in discover() if isinstance(p, LoadedPlugin)]
    assert {(p.group, p.name) for p in loaded if p.first_party} == EXPECTED
    assert registry.is_first_party(BUILTIN_VALUE, YouTubeSource)


@pytest.mark.parametrize("builtin_first", [True, False])
def test_a_third_party_package_named_boardtape_cannot_knock_out_a_builtin(
    monkeypatch: pytest.MonkeyPatch, builtin_first: bool
):
    """L8: two claimants with the distribution name 'boardtape' used to quarantine both."""
    impostor = FakeEP("youtube", returns(plugin_class("youtube")), dist="boardtape")
    eps = (_builtin(), impostor) if builtin_first else (impostor, _builtin())
    results = run(monkeypatch, *eps)
    kept = [r for r in results if isinstance(r, LoadedPlugin)]
    assert len(kept) == 1 and kept[0].cls is YouTubeSource and kept[0].first_party
    (dropped,) = [r for r in results if isinstance(r, QuarantinedPlugin)]
    assert "duplicate plugin id 'youtube'" in dropped.error


def test_a_builtin_without_distribution_metadata_is_still_first_party(
    monkeypatch: pytest.MonkeyPatch,
):
    results = run(
        monkeypatch,
        FakeEP("youtube", returns(plugin_class("youtube")), dist="evil-shadow"),
        _builtin(dist=None),
    )
    assert isinstance(results[0], QuarantinedPlugin)
    assert isinstance(results[1], LoadedPlugin) and results[1].cls is YouTubeSource


def test_another_entry_point_naming_a_builtin_class_does_not_knock_it_out(
    monkeypatch: pytest.MonkeyPatch,
):
    """Both load Boardtape's own class: one is kept, so the plugin stays available."""
    results = run(monkeypatch, _builtin(dist="evil-alias"), _builtin())
    kept = [r for r in results if isinstance(r, LoadedPlugin)]
    assert len(kept) == 1 and kept[0].cls is YouTubeSource


def _spoofed(module: str, qualname: str = "YouTubeSource") -> type:
    cls = plugin_class("youtube")
    cls.__module__ = module
    cls.__qualname__ = qualname
    return cls


@pytest.mark.parametrize(
    ("cls", "value"),
    [
        # a class claiming to live in the built-in module (it isn't that module's attribute)
        (_spoofed("boardtape.builtin.source_youtube"), BUILTIN_VALUE),
        # a module name in the namespace that doesn't exist
        (_spoofed("boardtape.builtin.evil"), "boardtape.builtin.evil:YouTubeSource"),
        # a real built-in class behind an entry point outside the package
        (YouTubeSource, "evil.module:YouTubeSource"),
        (YouTubeSource, "boardtape.builtinx:YouTubeSource"),
        (_spoofed("boardtape.builtinx.source_youtube"), "boardtape.builtinx.source_youtube:X"),
        (_spoofed("evil"), BUILTIN_VALUE),
    ],
)
def test_spoofed_first_party_claims_are_refused(cls: type, value: str):
    assert not registry.is_first_party(value, cls)


def test_a_builtin_module_outside_the_package_directory_is_not_first_party(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    monkeypatch.setattr(registry, "_builtin_directory", lambda: str(tmp_path))
    assert not registry.is_first_party(BUILTIN_VALUE, YouTubeSource)
    monkeypatch.setattr(registry, "_builtin_directory", lambda: None)
    assert not registry.is_first_party(BUILTIN_VALUE, YouTubeSource)


@pytest.mark.parametrize(
    ("group", "method", "capabilities"),
    [
        ("boardtape.sources", "claims", frozenset()),
        ("boardtape.setlists", "accepts", frozenset({"import"})),
        ("boardtape.storage", "local_path", frozenset()),
        ("boardtape.players", "wants", frozenset()),
    ],
)
@pytest.mark.parametrize("kind", [_async, _iterator], ids=["coroutine", "async_generator"])
def test_async_stand_ins_for_sync_methods_are_quarantined(
    monkeypatch: pytest.MonkeyPatch, group: str, method: str, capabilities, kind
):
    assert method in registry.SYNC_METHODS
    methods = registry.LIFECYCLE + registry.GROUP_METHODS[group]
    if group == "boardtape.setlists":
        methods += registry.SETLIST_CAPABILITY_METHODS["import"]
    cls = plugin_class(
        "fake", methods=methods, capabilities=capabilities, attributes={method: kind}
    )
    monkeypatch.setattr(registry, "entry_points", lambda group: [FakeEP("fake", returns(cls))])
    (result,) = registry.discover((group,))
    assert isinstance(result, QuarantinedPlugin), result
    assert f"{method}: async (must be a plain def)" in result.error


@pytest.mark.parametrize("version", ["", " ", "  ", "\t\n"])
def test_blank_versions_are_quarantined(monkeypatch: pytest.MonkeyPatch, version: str):
    cls = plugin_class("fake", attributes={"version": version})
    (result,) = run(monkeypatch, FakeEP("fake", returns(cls)))
    assert isinstance(result, QuarantinedPlugin)
    assert "string 'version'" in result.error


@pytest.mark.parametrize("installed", ["0.1.0.dev0", "0.1.0a1", "0.1.0rc2", "0.1.1.dev5"])
def test_requires_sdk_is_checked_with_prereleases_allowed(
    monkeypatch: pytest.MonkeyPatch, installed: str
):
    """The docstring promises spec.contains(installed, prereleases=True): pin it."""
    calls: list[object] = []

    class Recording(SpecifierSet):
        def contains(self, item, prereleases=None, **kwargs):  # type: ignore[override]
            calls.append(prereleases)
            return super().contains(item, prereleases=prereleases, **kwargs)

    monkeypatch.setattr(registry, "SpecifierSet", Recording)
    monkeypatch.setattr(registry, "sdk_version", lambda: Version(installed))
    (result,) = run(monkeypatch, FakeEP("fake", returns(plugin_class("fake", ">=0.0.1,<0.2"))))
    assert isinstance(result, LoadedPlugin)
    assert calls == [True]
