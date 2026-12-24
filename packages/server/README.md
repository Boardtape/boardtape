![Boardtape: a pixel-art cassette labelled "Boardtape, side A, C-90, live archive" between audio waveforms, above the tagline "Own your live sets. Not nameless MP3s."](https://raw.githubusercontent.com/Boardtape/boardtape/main/docs/assets/readme-hero.png)

# boardtape

This is the [Boardtape](https://github.com/Boardtape/boardtape) server. It holds the API, the job runner, renditions, storage, the CLI and the first-party plugins. The [project README](https://github.com/Boardtape/boardtape/blob/main/README.md) covers installation and usage.

> **Pre-release: a release candidate for testing, not for real use.**
> - `0.1.0rc2` takes a YouTube address, or a subscription to a playlist or a channel, to a tagged `.m4a` with chapters and a `.cue` file in a library folder, imports files you already have, and tells Music Assistant or a webhook what changed. The Settings screen sets all of it up, and Boardtape works inside Home Assistant through its app, which is released separately.
> - Keep it on a trusted network.
> - 0.x releases may change the API, the configuration and the database without notice, and a database from `0.1.0a2` or `0.1.0a3` isn't kept. The plugin SDK (`boardtape-sdk`) is 0.x and unstable too: don't build plugins against it yet.
> - See [Versioning and stability](https://github.com/Boardtape/boardtape/blob/main/README.md#versioning-and-stability).

It needs Python 3.12 or later.

Licensed under AGPL-3.0-or-later. If you run a modified version as a network service, you must offer its source to the people who use it (AGPL §13).

Attribution for code derived from the prototype is in [NOTICE](https://github.com/Boardtape/boardtape/blob/main/packages/server/NOTICE), which ships in the wheel and sdist next to LICENSE.
