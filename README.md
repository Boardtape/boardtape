# Boardtape

**An open-source archiver for live performances:** DJ sets, concerts, festival streams and radio sessions.

[Website](https://boardtape.org) · [Documentation](https://docs.boardtape.org) · [Roadmap](docs/roadmap.md) · [Changelog](CHANGELOG.md)

Boardtape downloads a recording, turns its tracklist into chapters, and publishes a tagged file with artwork to a folder your media server reads. Run it **as a Home Assistant app or standalone** on your own server. Either way it is the same Boardtape, and it is completely free.

> [!WARNING]
> **`0.1.0rc4` is a release candidate: for testing, not yet for real use.** Any 0.x release may change the database, the configuration, the API or the plugin SDK. Keep it on a trusted network. See [Versions and platforms](https://docs.boardtape.org/users/reference/versions-and-platforms/).

<p align="center">
  <a href="https://youtu.be/icELIpZcgYU"><img src="docs/assets/watch-video.jpg" width="640" alt="Watch the trailer on YouTube. The words &quot;The live version lives on.&quot; beside a pixel-art band on stage, below a screen that shows a ship and a full moon."></a>
</p>
<p align="center">
  <a href="https://youtu.be/icELIpZcgYU">Watch the 37-second trailer on YouTube</a>
</p>

## Two ways to run it

| Home Assistant app | Standalone |
|---|---|
| [![Best seat in the house. A pixel-art living room with a turntable, below a screen that shows a concert.](docs/assets/run-in-home-assistant.jpg)](https://docs.boardtape.org/users/how-to/install-home-assistant/) | [![Your live sets. Your server. A pixel-art concert on a screen above a rack of servers.](docs/assets/run-standalone.jpg)](https://docs.boardtape.org/users/how-to/install-docker-compose/) |
| Opens from the Home Assistant sidebar, with no second sign-in, and follows your theme. | Runs on your home server or NAS, with Docker or Python, and opens in your browser. No Home Assistant needed. |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/assets/home-assistant-archive-dark.png"><img src="docs/assets/home-assistant-archive-light.png" alt="The Archive inside Home Assistant, with three published live sets."></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="docs/assets/archive-dark.png"><img src="docs/assets/archive-light.png" alt="The Archive in a browser of its own, with three published live sets."></picture> |

Both work with Music Assistant, and both can notify other media servers.

## What it does

<p align="center">
  <img src="docs/assets/chapters.png" alt="&quot;Every track becomes a chapter.&quot; The cover of Harbor Lights After-Hours Set beside a table that gives the start time, performer and title of its first seven tracks.">
</p>

- **Collects.** Paste a YouTube address, subscribe to a playlist or a channel, or import files you already have.
- **Adds chapters.** Tracklists come from the recording itself, a CUE file, or 1001tracklists through a bookmarklet. Correct them in the chapter editor.
- **Publishes a clean library.** Each set becomes an `.m4a` with chapters, tags and a cover, with a `.cue` file beside it, in a folder layout you choose.
- **Tells your player.** Music Assistant rescans when something changes. A webhook can notify anything else, such as Jellyfin, Plex or Navidrome.

<details>
<summary>How the parts fit together</summary>

```mermaid
flowchart LR
    bm["Bookmarklet<br/>1001tracklists"] --> api
    api["Web UI · API · CLI"] --> jobs["Jobs and<br/>scheduler"] --> core

    subgraph core["Core pipeline"]
        direction TB
        probe["Probe (ffprobe)"] --> plan["Chapter planner"] --> rend["Renditions<br/>MP4 chapters · CUE<br/>tags · artwork"]
    end

    src{{"Source plugin<br/>YouTube"}} --> jobs
    jobs --> work[("Work directory<br/>working copies")]
    set{{"Setlist plugins<br/>1001tracklists · YouTube · manual"}} --> core
    core --> sto{{"Storage plugin<br/>local"}} --> lib[("Your library")]
    jobs --> ply{{"Player plugins<br/>Music Assistant · webhook"}} --> srv["Your media<br/>server"]
    api --- db[("Database<br/>SQLite or PostgreSQL")]
    jobs --- db
```

Hexagons are plugins and cylinders are storage. [Architecture](https://docs.boardtape.org/developers/explanation/architecture/) explains it.

</details>

## Install

### Home Assistant app

This button adds the [app's repository](https://github.com/Boardtape/home-assistant-app) to your own Home Assistant. Then install **Boardtape** from there, as the [guide](https://docs.boardtape.org/users/how-to/install-home-assistant/) shows.

<p align="center">
  <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FBoardtape%2Fhome-assistant-app"><img src="https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg" alt="Open your Home Assistant and add the Boardtape app repository"></a>
</p>

### Standalone

With Docker Compose:

```bash
mkdir boardtape && cd boardtape
curl -fsSLO https://raw.githubusercontent.com/Boardtape/boardtape/v0.1.0rc4/deploy/compose/compose.yaml
curl -fsSLO https://raw.githubusercontent.com/Boardtape/boardtape/v0.1.0rc4/deploy/compose/.env.example
cp .env.example .env                    # set PUID and PGID to your user
mkdir -p data library
sudo chown 1000:1000 data library       # the same PUID:PGID
docker compose --profile youtube up -d
docker compose logs boardtape           # shows the setup token
```

Then open `http://127.0.0.1:8000/` on the same machine, enter the setup token, create your account, and give the first library the folder `/library`. To set it up from another machine, follow the [guide](https://docs.boardtape.org/users/how-to/install-docker-compose/). You can also use [Docker alone](https://docs.boardtape.org/users/how-to/install-docker/) or install [from PyPI](https://docs.boardtape.org/users/how-to/install-pypi/).

## Documentation

- **New here:** archive your first set with [Docker](https://docs.boardtape.org/users/tutorials/first-live-set/) or [Home Assistant](https://docs.boardtape.org/users/tutorials/home-assistant-music-assistant/).
- **Running it:** [how-to guides](https://docs.boardtape.org/users/how-to/) for tracklists, players, backups and upgrades, and the [settings reference](https://docs.boardtape.org/users/reference/configuration/).
- **Something is wrong:** [find out why a job failed](https://docs.boardtape.org/users/how-to/find-out-why-a-job-failed/), [fix a start-up problem](https://docs.boardtape.org/users/how-to/fix-a-startup-problem/) or [report a problem](https://docs.boardtape.org/users/how-to/report-a-problem/).
- **Building on it:** the [architecture](https://docs.boardtape.org/developers/explanation/architecture/), the [HTTP API](https://docs.boardtape.org/developers/reference/api-conventions/) and the [plugin SDK](https://docs.boardtape.org/developers/reference/plugin-sdk/).

## Contributing

Start with [CONTRIBUTING.md](CONTRIBUTING.md) and [Make your first change](https://docs.boardtape.org/developers/tutorials/first-change/). The plans and decisions behind Boardtape are in [`docs/`](docs/README.md). Report a security issue as [SECURITY.md](SECURITY.md) describes, not in a public issue.

## Responsible use

Boardtape is for recordings you have the right to keep. It does not circumvent DRM, never requires account cookies, and reads 1001tracklists only from your own browser.

## Licence

[AGPL-3.0-or-later](LICENSE): if you run a modified Boardtape for other people over a network, you must offer them its source. The plugin SDK in [`packages/sdk`](packages/sdk) is [Apache-2.0](packages/sdk/LICENSE). Your recordings and tracklists stay yours.
