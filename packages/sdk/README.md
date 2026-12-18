![Boardtape: a pixel-art cassette labelled "Boardtape, side A, C-90, live archive" between audio waveforms, above the tagline "Own your live sets. Not nameless MP3s."](https://raw.githubusercontent.com/Boardtape/boardtape/main/docs/assets/readme-hero.png)

# boardtape-sdk

This is the plugin SDK for [Boardtape](https://github.com/Boardtape/boardtape).

> **Pre-release: don't build plugins against it yet.**
> - `0.1.0a1` is a Phase 0 bootstrap. Nothing in Boardtape works end to end yet, and the server doesn't load third-party plugins in any useful way.
> - The SDK is 0.x and unstable: any release, pre-releases included, may change or remove any part of it without notice.
> - The interface decisions it was waiting on are now made (ADR-0007 to ADR-0013) and applied, but nothing outside this repository builds against them yet. See [Versioning and stability](https://github.com/Boardtape/boardtape/blob/main/README.md#versioning-and-stability).

Import everything from `boardtape_sdk` itself: it re-exports the public surface. Every other module, except the test helpers in `boardtape_sdk.testing`, is private and may change without notice.

It contains:

- the plugin protocols (`SourcePlugin` and the optional `SourceResolver`, `SetlistImporter`/`SetlistSearcher`, `StorageDriver`, `PlayerAdapter`), with the lifecycle every plugin follows: `cls(config, context)`, `health()`, `aclose()`. Declare the class attributes with the protocols' annotations (for example `config_model: ClassVar[type[BaseModel]] = MyConfig`) and the plugin type-checks against them;
- the data models plugins exchange with the core. Stored values are open strings with known constants (`SourceKind`, `EntryKind` and others), durations and offsets are int milliseconds (`start_ms`, `duration_ms`), and an absent value is `None`, never `""`;
- the contexts the core hands to a plugin: `PluginContext` for the instance, the only home of its secrets, and `JobContext` for a job, with a sync `progress()` and `emit_warning()`. A job is cancelled by cancelling its task;
- errors with fixed codes (`ObjectNotFoundError`, `RateLimitedError`, `PluginConfigError` and others), all subclasses of `PluginError`, and the capability vocabulary (`SourceCapability`, `SetlistCapability`, `StorageCapability`, `PlayerCapability`);
- pure helpers: text cleaning with `clean_text()`, storage key checks with `check_key()`, and `sanitize_segment()` to turn free text into a valid key segment;
- test helpers, in the `testing` extra: contract test suites (`StorageDriverContract`) in `boardtape_sdk.testing.contracts`, and fakes (`FakePluginContext`, `FakeJobContext`, `InMemoryStorage`) in `boardtape_sdk.testing`. A storage driver's tests subclass the contract suite and override its async `make_driver` hook to build the driver under test; overriding the suite's `driver` fixture instead raises `TypeError`.

The SDK stays at **0.x, and unstable, until Boardtape 1.0**. It needs Python 3.12 or later.

The SDK is licensed under the Apache License 2.0 (`Apache-2.0`); see [LICENSE](https://github.com/Boardtape/boardtape/blob/main/packages/sdk/LICENSE) and [NOTICE](https://github.com/Boardtape/boardtape/blob/main/packages/sdk/NOTICE). The Boardtape server is licensed under AGPL-3.0-or-later, and plugins run inside its process, so a plugin must still use an AGPL-compatible licence.
