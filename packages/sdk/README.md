![Boardtape: a pixel-art cassette labelled "Boardtape, side A, C-90, live archive" between audio waveforms, above the tagline "Own your live sets. Not nameless MP3s."](https://raw.githubusercontent.com/Boardtape/boardtape/main/docs/assets/readme-hero.png)

# boardtape-sdk

This is the plugin SDK for [Boardtape](https://github.com/Boardtape/boardtape).

> **Pre-release: don't build plugins against it yet.**
> - `0.1.0a1` is a Phase 0 bootstrap. Nothing in Boardtape works end to end yet, and the server doesn't load third-party plugins in any useful way.
> - The SDK is 0.x and unstable: any release, pre-releases included, may change or remove any part of it without notice.
> - Several interface decisions are still open, among them stored values, units, the storage driver and the job context. See [ADR-0006](https://github.com/Boardtape/boardtape/blob/main/docs/adr/0006-open-interface-decisions.md) and [Versioning and stability](https://github.com/Boardtape/boardtape/blob/main/README.md#versioning-and-stability).

It contains:

- the plugin protocols (`SourcePlugin`, `SetlistImporter`/`SetlistSearcher`, `StorageDriver`, `PlayerAdapter`), with the lifecycle every plugin follows: `cls(config, context)`, `health()`, `aclose()`. Declare the class attributes with the protocols' annotations (for example `config_model: ClassVar[type[BaseModel]] = MyConfig`) and the plugin type-checks against them;
- the data models plugins exchange with the core;
- pure helpers (timecodes, text cleaning, storage key checks with `check_key()`, and `sanitize_segment()` to turn free text into a valid key segment);
- test helpers, in the `testing` extra: contract test suites (`StorageDriverContract`) in `boardtape_sdk.testing.contracts`, and fakes (`FakePluginContext`, `FakeJobContext`, `InMemoryStorage`) in `boardtape_sdk.testing`. A storage driver's tests subclass the contract suite and override its async `make_driver` hook to build the driver under test; overriding the suite's `driver` fixture instead raises `TypeError`.

The SDK stays at **0.x, and unstable, until Boardtape 1.0**. It needs Python 3.12 or later.

The SDK is licensed under the Apache License 2.0 (`Apache-2.0`); see [LICENSE](https://github.com/Boardtape/boardtape/blob/main/packages/sdk/LICENSE) and [NOTICE](https://github.com/Boardtape/boardtape/blob/main/packages/sdk/NOTICE). The Boardtape server is licensed under AGPL-3.0-or-later, and plugins run inside its process, so a plugin must still use an AGPL-compatible licence.
