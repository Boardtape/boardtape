![Boardtape: a pixel-art cassette labelled "Boardtape, side A, C-90, live archive" between audio waveforms, above the tagline "Own your live sets. Not nameless MP3s."](https://raw.githubusercontent.com/Boardtape/boardtape/main/docs/assets/readme-hero.png)

# boardtape

This is the [Boardtape](https://github.com/Boardtape/boardtape) server. It holds the API, the job runner, renditions, storage, the CLI and the first-party plugins. The [project README](https://github.com/Boardtape/boardtape/blob/main/README.md) covers installation and usage.

> **Pre-release: an alpha for trying out, not for real use.**
> - `0.1.0a2` takes a YouTube address to a tagged `.m4a` in a library folder, with first-run setup, sign-in and API keys. Tracklists, players, subscriptions, imports and the settings screens are still to come.
> - Keep it on a trusted network.
> - 0.x releases may change the API, the configuration and the database without notice, and alpha databases aren't kept across upgrades. The plugin SDK (`boardtape-sdk`) is 0.x and unstable too: don't build plugins against it yet.
> - See [Versioning and stability](https://github.com/Boardtape/boardtape/blob/main/README.md#versioning-and-stability).

It needs Python 3.12 or later.

Licensed under AGPL-3.0-or-later. If you run a modified version as a network service, you must offer its source to the people who use it (AGPL §13).

Attribution for code derived from the prototype is in [NOTICE](https://github.com/Boardtape/boardtape/blob/main/packages/server/NOTICE), which ships in the wheel and sdist next to LICENSE.
