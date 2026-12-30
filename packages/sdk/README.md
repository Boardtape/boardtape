<p align="center">
  <img src="https://raw.githubusercontent.com/Boardtape/boardtape/main/docs/assets/readme-hero.png" alt="Boardtape: a pixel-art cassette labelled &quot;Boardtape, side A, C-90, live set&quot; between audio waveforms, above the tagline &quot;Bring the show home.&quot; and the line &quot;Boardtape is the open-source, self-hosted archiver for DJ sets, concerts, festival streams, and radio sessions.&quot;">
</p>

# boardtape-sdk

This is the plugin SDK for [Boardtape](https://github.com/Boardtape/boardtape).

> **Pre-release: don't build plugins against it yet.**
> - `0.1.0rc4` is a release candidate. The server loads third-party plugins from its plugin directory, and the parts of the contract that `0.1.0a3` lacked, the library marker and the hosts a plugin declares, are now in it.
> - The SDK is 0.x and unstable: any release, pre-releases included, may change or remove any part of it without notice.
> - The interface decisions it was waiting on are now made (ADR-0007 to ADR-0013) and applied, but nothing outside this repository builds against them yet. See [Versions and platforms](https://docs.boardtape.org/users/reference/versions-and-platforms/).

Import everything from `boardtape_sdk` itself: it re-exports the public surface. Every other module, except the test helpers in `boardtape_sdk.testing`, is private and may change without notice.

It contains:

- the plugin protocols (`SourcePlugin` and the optional `SourceResolver`, `SetlistImporter`/`SetlistSearcher`, `StorageDriver`, `PlayerAdapter`), with the lifecycle every plugin follows: `cls(config, context)`, `health()`, `aclose()`. Declare the class attributes with the protocols' annotations (for example `config_model: ClassVar[type[BaseModel]] = MyConfig`) and the plugin type-checks against them;
- the data models plugins exchange with the core. Stored values are open strings with known constants (`SourceKind`, `EntryKind` and others), durations and offsets are int milliseconds (`start_ms`, `duration_ms`), and an absent value is `None`, never `""`;
- the contexts the core hands to a plugin: `PluginContext` for the instance, the only home of its secrets (declare each secret as a top-level `SecretStr` or `SecretStr | None` field of `config_model`; the server quarantines a plugin that puts one anywhere else, or uses `SecretBytes`), and `JobContext` for a job, with a sync `progress()` and `emit_warning()`. A job is cancelled by cancelling its task;
- errors with fixed codes (`ObjectNotFoundError`, `RateLimitedError`, `PluginConfigError` and others), all subclasses of `PluginError`, and the capability vocabulary (`SourceCapability`, `SetlistCapability`, `StorageCapability`, `PlayerCapability`);
- pure helpers: text cleaning with `clean_text()`, storage key checks with `check_key()`, `sanitize_segment()` to turn free text into a valid key segment, and `library_marker()` and `check_library_marker()`, with `LIBRARY_MARKER_NAME`, to write and check the marker of a library (below);
- test helpers, in the `testing` extra: a contract test suite for each kind of plugin in `boardtape_sdk.testing.contracts` (`SourcePluginContract`, `SetlistImporterContract`, `SetlistSearcherContract`, `StorageDriverContract`, `PlayerAdapterContract`), and fakes in `boardtape_sdk.testing`: `FakePluginContext` and `FakeJobContext`, and a fake plugin of each kind (`FakeSource`, `FakeSetlists`, `InMemoryStorage`, `FakePlayer`), each of which passes its own suite. `FakeSource` serves synthetic recordings at `https://fake.invalid/...` and downloads a silent `.m4a` that `synthetic_m4a()` builds in Python, so nothing needs ffmpeg or the network. A plugin's tests subclass its suite and override the suite's async `make_*` hook (`make_driver`, `make_source`, `make_provider`, `make_player`) to build the plugin under test with the `PluginContext` the suite passes it; overriding the suite's fixture instead raises `TypeError`. A plugin that talks to a service overrides `make_plugin_context` to give that context's `http` a mock transport. The storage suite needs one more hook, `remove_marker`. Each suite's module docstring lists the other hooks and what it checks.

## The hosts a plugin contacts

Every plugin declares the hosts it contacts, in an attribute `hosts`: a `frozenset` of host names, `*.` wildcards and IP addresses, without ports ([ADR-0028](https://github.com/Boardtape/boardtape/blob/main/docs/adr/0028-plugin-outbound-hosts.md)). Put a fixed service on the class, `hosts = frozenset({"api.example.org"})`; for an address from the settings, set it in the constructor, `self.hosts = frozenset({url_host(config.url)})`. It names everything the plugin contacts, a tool it runs included. A plugin that declares nothing has no hosts.

Make requests with `self.context.http`, the HTTP client of the plugin's instance; `JobContext` has none. It refuses a request to a host that is not declared, on the first address and on every redirect, with `HostNotDeclaredError`. A connection the plugin opens itself, with a library or a tool of its own, is not checked, but must be declared all the same. The contract suites check the declaration and fail a test whose request went to a host that is not declared, and `FakePluginContext` refuses one as the server does, once its `hosts` is set.

## Writing a storage driver

Two parts of `StorageDriver` keep a library safe ([ADR-0027](https://github.com/Boardtape/boardtape/blob/main/docs/adr/0027-library-marker-and-crash-safe-trash.md)). Both are required: the server does not load a driver without them, and names the methods it misses.

- **The library marker.** `create_marker()` writes `library_marker(context.instance_id)` at the root, under the name `LIBRARY_MARKER_NAME`, unless a marker is there already, and then checks it. `check_marker()` reads it back and gives it to `check_library_marker()`, which raises `NotALibraryError` when there is none, as on an unmounted share, or `OtherLibraryError` when it names another instance. The server calls `create_marker()` when a library is created, and `check_marker()` before every call that changes the library, before a listing, and after a `stat` or `get` that found nothing. A driver need not check for itself. It never lists the marker, and refuses it as a key.
- **The trash.** `trash(key, trash_id)` takes an id that the server has made and recorded before the call: 32 lowercase hexadecimal digits. The driver keeps the file where `restore(trash_id, key)` and `purge(trash_id)` find it by that id alone, and returns nothing. A driver whose store cannot rename copies the whole file first and deletes the original last: if it is stopped in between, the file is at both ends, and the server clears the copy with `purge` and goes on.

`StorageDriverContract` checks both. `InMemoryStorage` is the smallest driver that passes it, and an `InMemoryRoot` given to two of them stands for one folder that two instances share.

The SDK stays at **0.x, and unstable, until Boardtape 1.0**. It needs Python 3.12 or later.

The SDK is licensed under the Apache License 2.0 (`Apache-2.0`); see [LICENSE](https://github.com/Boardtape/boardtape/blob/main/packages/sdk/LICENSE) and [NOTICE](https://github.com/Boardtape/boardtape/blob/main/packages/sdk/NOTICE). The Boardtape server is licensed under AGPL-3.0-or-later, and plugins run inside its process, so a plugin must still use an AGPL-compatible licence.
