<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Spike: what a macOS and Windows app would take

- **Date:** 2026-12-27
- **Issue:** none. The product owner asked for this research on 2026-12-27. [How Boardtape plans work](../process.md#where-each-document-appears) gives a spike report a Spike issue; this one has none yet.
- **Informs:** a [brief](../templates/brief.md), if the product owner wants one. No brief, PRD or ADR exists for a desktop app.
- **Read against:** `main` at `8abf93f` (`0.1.0rc3` released), and the public sources listed under [Sources](#sources), read on 2026-12-27.
- **Standing:** research and a recommendation. It decides nothing, adds no requirement and changes no scope. A desktop app would be a new product surface, which is the product owner's to decide ([How much process a change needs](../process.md#how-much-process-a-change-needs)).

This report says **desktop app**, not "standalone app". In Boardtape's documents *standalone* already means an install outside Home Assistant ([PRODUCT.md](../../PRODUCT.md), [ADR-0023](../adr/0023-serving-inside-home-assistant.md)), and a second meaning would confuse both.

## Summary

1. **Nothing in the repository proposes a desktop app.** No document, issue or Discussion mentions one. [PRODUCT.md](../../PRODUCT.md) gives the platform as "web", [PRD-0001](../prd/0001-phase1-v0.1.md) OPS-1 names four install routes (the Home Assistant app, the image, the Compose file, PyPI), and the [roadmap](../roadmap.md) lists no desktop app in any phase.
2. **"A desktop app" is two different products.** One is a window onto a Boardtape that runs elsewhere. The other is Boardtape itself running on a Mac or a PC. The first is nearly free and adds little; the second is the real work. A third reading, a native interface in place of the web UI, is a second UI to keep, and no healthy project surveyed does it.
3. **The pattern that survives is a thin launcher.** A tray or menu-bar icon starts the unchanged server and opens the default browser. Jellyfin, Audiobookshelf, Sonarr and Radarr, Stash, Syncthing's macOS bundle and ESPHome's desktop app all have this shape. The projects that stalled embedded a browser engine, built a Python environment on the user's machine, or left the signing keys and update server with one volunteer.
4. **Home Assistant's own ecosystem chose Tauri 2 three times in 2026:** the Home Assistant Installer (1.0.0, 2026-12-21), the ESPHome Device Builder desktop app (2026-08-04) and Music Assistant's desktop app. ESPHome's is the closest precedent for Boardtape: a tray icon, a bundled Python, the server on localhost, the UI in the system browser.
5. **For Boardtape, macOS is packaging and Windows is a port.** The server already runs on macOS, though no document claims it and CI does not test it. It does not run on Windows: the code that keeps the library safe is written for POSIX.
6. **Money is the small cost: about 99 to 220 USD a year** for signing on both platforms. The large cost is cadence. yt-dlp, Deno and FFmpeg move fast, so a desktop app needs a signed release every few weeks for as long as it exists, with nobody but the maintainer to make it.
7. **Suggested strategy:** decide first who it is for, in a brief, after `0.1.0`. Then go in stages, each cheap enough to stop after: make what exists easier on a Mac; then a signed menu-bar launcher for Apple silicon, in its own repository; and Windows only on evidence of demand, because it costs several times what macOS does.

## Questions

1. What do Boardtape's documents, issues and Discussions already say about a desktop app?
2. What in Boardtape as built helps or hinders one?
3. How do popular open-source projects ship and maintain macOS and Windows apps, Home Assistant's new installer among them?
4. What do signing, updating and distributing cost, in money and in recurring work?
5. What strategy fits a project with one maintainer?

## Pass criteria

This is desk research, so nothing passes or fails. A question counts as answered when its answer rests on the repository or on a primary source (a project's repository, CI workflows, release assets or official documentation), read on the date above. What rests on anything weaker is listed under [What was not verified](#what-was-not-verified).

## Method

- **The repository.** Every Markdown file was searched for *desktop*, *standalone*, *native app*, *Electron*, *Tauri*, *menu bar*, *tray*, *installer*, *dmg*, *msi*, *notarise*, *code sign*, *macOS*, *Windows* and *PWA*, and the hits read. The roadmap, PRD-0001, PRODUCT.md, SECURITY.md, the README's install and first-run sections, [Releasing](../releasing.md), and ADR-0001, 0002, 0004, 0005, 0015, 0016, 0018, 0023, 0024 and 0030 were read for what constrains packaging. The server's source was searched for calls that exist only on POSIX.
- **GitHub.** Issues in every repository of the Boardtape organisation, and Discussions, were searched for the same words.
- **Other projects.** Three research passes read public sources: Home Assistant and the Open Home Foundation's desktop software; nineteen other open-source projects; and the mechanics of packaging, signing, updating and distributing. Repository facts (dates, licences, release history, whether a repository is archived, what a CI workflow does) were then checked again through GitHub's API for the projects this report leans on.
- **Nothing was built or run.** No prototype, no signing account, no installer.

## Results

### 1. What Boardtape's documents say

Nothing proposes a desktop app, anywhere. The search found these, which bear on one:

| Where | What it says |
|---|---|
| [PRODUCT.md](../../PRODUCT.md), *Platform* | "web". The UI is reached two ways: inside Home Assistant, or standalone in a browser on the local network. |
| [PRODUCT.md](../../PRODUCT.md), *Users* | Three users: the Home Assistant user (the launch audience, who "may never have used Docker"), the standalone administrator (comfortable with a terminal, already runs a media server) and the local operator. Nobody whose only computer is a laptop. |
| [PRD-0001](../prd/0001-phase1-v0.1.md) OPS-1 | Four supported install routes, "each with a tested set of steps in the documentation": the Home Assistant app, the image, the Compose file, a native install from PyPI. |
| PRD-0001, goal 6 and CLI-8 | Docker and native installs behave the same. |
| PRD-0001 UI-4 | Chrome, Firefox and Safari, the two latest majors, desktop and mobile. |
| PRD-0001 PD-14 | The Home Assistant app is "a way to install Boardtape, not a plugin", and lives in its own repository. A desktop app would be the same kind of thing. |
| [Roadmap](../roadmap.md) | Phase 2 is live music and cloud (the MV3 extension, streaming, S3, OIDC, roles). Phase 3 is the ecosystem. Neither names a desktop app. |
| [ADR-0024](../adr/0024-plugin-directory-writers.md) | The only place Windows is weighed: Docker Desktop for Windows, and decision 7, which skips the directory check on a native Windows install because mode bits mean nothing there. No document says a native Windows install works. |
| [ADR-0001](../adr/0001-architecture.md) | Storage keys already refuse the characters and names Windows and SMB reserve, so published file names are safe on Windows disks and shares. |

What follows for process: a desktop app is "a new product surface" and perhaps "a new kind of user", which [needs](../process.md#how-much-process-a-change-needs) a brief, a PRD and the ADRs it leads to. `docs/briefs/` does not exist yet; this would be the first brief. Ideas [start in Discussions](../process.md#where-ideas-start), and there is none for this.

### 2. What Boardtape as built means for a desktop app

| As built today | What it means |
|---|---|
| One Python process serves the API and the UI, with SQLite in the same process ([ADR-0001](../adr/0001-architecture.md), [ADR-0002](../adr/0002-job-backend-and-sqlite.md)). It listens on `127.0.0.1:8000` by default and has a health route (OPS-3). | **Helps.** A launcher starts one process and waits for one route. Nothing else needs orchestrating. |
| A native install from PyPI is a supported route: Python 3.12 or later, `ffmpeg` and `ffprobe`, and Deno ([README](https://github.com/Boardtape/boardtape/blob/v0.1.0rc4/README.md#from-pypi)). | **Helps.** A desktop app is that install, put together ahead of time. |
| The server runs on macOS: development and several spikes ran there, and `storage/atomic.py` has `darwin` branches. But the packages declare `Operating System :: POSIX` only, every CI job runs on `ubuntu-24.04`, and no document claims macOS. | **macOS is packaging plus a claim.** The claim needs a macOS leg in CI, and a release check, before anyone is told it works. |
| The server does not run on Windows. Thirteen source files use calls that Windows lacks: directory file descriptors and `O_NOFOLLOW` throughout `storage/atomic.py` (1,298 lines), process groups (`os.killpg`) to cancel yt-dlp, a `sh` launcher for the yt-dlp override, and owner and mode checks. | **Windows is a port,** and of the code behind "the library is sacred": atomic publishing ([ADR-0020](../adr/0020-library-safety.md), [ADR-0027](../adr/0027-library-marker-and-crash-safe-trash.md)), cancellation ([ADR-0005](../adr/0005-ytdlp-lifecycle.md)) and private files ([ADR-0017](../adr/0017-database-lifecycle.md)). Each needs a Windows design, its own tests and a CI leg. |
| yt-dlp is found beside `sys.executable`, or as the override under the data directory, which a launcher script starts with the server's own Python ([ADR-0005](../adr/0005-ytdlp-lifecycle.md#bundled-versions-and-the-override)). Third-party plugins are a directory on `sys.path` ([ADR-0015](../adr/0015-plugin-install-directory.md)). | **A real Python must be on disk.** A freezer that turns the server into one executable (PyInstaller, Nuitka) breaks *Update yt-dlp now* (SRC-8) and plugin installs unless both are redesigned. A relocatable CPython with a locked environment beside it keeps both as they are. |
| YouTube changes often. The image is rebuilt weekly with the newest yt-dlp ([ADR-0005](../adr/0005-ytdlp-lifecycle.md), [ADR-0022](../adr/0022-weekly-rebuild-review.md)), and *Update yt-dlp now* covers the days between. | **The largest recurring cost.** A desktop app that is not updated stops downloading within weeks. It needs the same weekly rebuild, signed, and a way to reach installed copies. |
| The image builds its own FFmpeg from source, native codecs only, under LGPL-2.1, and each release attaches the corresponding source ([Releasing](../releasing.md)). | A desktop app that bundles FFmpeg builds it again for each platform, signs it, and attaches its source. The README's memory figures hold only for that build. |
| Deno is bundled in the image, with its licence and third-party notices. | The same, per platform and architecture, signed again inside a Mac app. |
| The PO-token sidecar is a separate container, and optional: downloads work without it. | Leave it out at first. Bundling it is a second service to supervise. |
| First run needs a one-time setup token that the server prints to its log, and the wizard answers only on loopback ([ADR-0018](../adr/0018-first-run-setup-and-write-routes.md), SETUP-2 to SETUP-4). | **A person who double-clicks an icon never sees a log.** The launcher owns the server's output, so it can show the line with no change to the server; whether that fits SETUP-2, which keeps the token out of the UI, is for an ADR to say. Anything smoother (a launcher that creates the administrator, or trusts the signed-in desktop user) changes a security control and needs an ADR that the product owner approves ([escalation](../process.md#escalation)). |
| The bookmarklet opens a new tab in the user's own browser at the instance's address ([ADR-0004](../adr/0004-bookmarklet-handoff.md)), and a session is a cookie in that browser. | **The UI must stay usable in the default browser.** An app that shows the UI only in its own window has a different cookie jar, so the bookmarklet's tab would ask for a second sign-in. This is a reason to open the browser, not embed one. |
| Every response refuses framing, the `Host` check accepts loopback, and unsafe requests from another origin are refused ([SECURITY.md](../../SECURITY.md)). | A browser tab or a webview that navigates to `http://127.0.0.1:8000` works unchanged. A shell that serves the UI from its own scheme, or injects script, would not, and should not be tried. |
| The UI is tested in Chromium, Firefox and WebKit, at 360 pixels and at desktop width (UI-2, UI-4). | The system webviews (WebKit on macOS, WebView2, which is Chromium, on Windows) are engines CI already covers, should a window ever be wanted. |
| The UI has no web app manifest and no service worker. | It cannot be installed from a browser as an app today. |
| Subscriptions are checked by a scheduler inside the server process ([ADR-0002](../adr/0002-job-backend-and-sqlite.md)). | On a laptop that sleeps or an app that is quit, nothing is checked. Goal 3, a library kept current "without attention", holds only while the app runs. |
| Releases are built by `release.yml` on Linux runners, behind GitHub environments that a maintainer approves ([Releasing](../releasing.md)). | Desktop builds add macOS and Windows jobs, signing credentials in a protected environment, and a notarisation wait, to every release and every weekly rebuild. |

### 3. How other projects do it

#### Home Assistant and the Open Home Foundation

- **Home Assistant Installer 1.0.0** (announced 2026-12-21; `home-assistant/installer`, Apache-2.0). It does not run Home Assistant. It is a wizard that puts Home Assistant OS on other hardware: it writes SD cards and USB installers, reinstalls Green and Yellow, creates a virtual machine on a Proxmox server, and on an Apple silicon Mac creates a UTM virtual machine, which the project presents as a trial. Then it finds the new instance and opens onboarding.
  - Built with Tauri 2: a Rust backend and a Lit and TypeScript frontend, chosen to match Home Assistant's own frontend.
  - Hosts: Windows 10 and 11 on x64, macOS 14.5 or later (universal), Linux x86_64. No Windows on Arm.
  - macOS: Developer ID, hardened runtime, notarised and stapled, then checked in CI. Windows: Azure Artifact Signing through GitHub's OIDC, with no stored secret. Its release notes still warn that SmartScreen may flag a new release.
  - Shipped from GitHub Releases only. Its first plan named Homebrew, the Microsoft Store and Flathub; none shipped in 1.0. It updates through Tauri's updater, which the first plan had left out.
  - The stated reason: new users gave up at the install step. The repository was created on 2026-04-30 and went through ten alphas and seven betas, built by the people who build Home Assistant.
- **ESPHome Device Builder desktop app** (announced 2026-08-04; `esphome/esphome-desktop`, Apache-2.0, 1.4.0 on 2026-12-10). The closest precedent: ESPHome's dashboard is a Python server with a web UI.
  - A Tauri 2 tray app. It bundles a full Python (from python-build-standalone), runs the server in the background on localhost, and opens the dashboard in the system browser. A second launch opens the browser again. The tray menu holds status, port, start at login, logs, restart and updates.
  - It installs ESPHome into that Python on first launch, over the network, and updates it with pip afterwards. The repository has a CI workflow just for repairing a damaged Python tree.
  - Signed and notarised on macOS, signed with Azure Artifact Signing on Windows, in a workflow kept apart from the build so that only it holds credentials. Its build matrix takes about an hour, and the repository holds sixteen workflows.
  - pip, Docker and the Home Assistant app stay supported beside it.
- **Music Assistant's desktop app** (`music-assistant/desktop-app`, Apache-2.0, 0.8.3 on 2026-12-13, labelled alpha in its documentation). Tauri 2 again. It is a *client*: it shows the web frontend that the user's own server serves, and adds what a browser cannot, a native player, media keys and discovery on the network. It builds for twelve targets. The earlier `music-assistant/companion` repository is gone, and this one dates from 2026-01-22.
- **Home Assistant on a desktop** means Home Assistant OS in a virtual machine, on every desktop platform. Home Assistant itself is never packaged as a Mac or Windows program.
- **Companion apps.** The macOS companion is built from the iOS app's Swift code and ships through the Mac App Store and a Homebrew cask. There is no official Windows app. HASS.Agent, a community one, filled the gap; its one author went quiet in 2023 and a fork under a new organisation had to take over.

#### Servers with a web UI

| Project | What it ships for macOS and Windows | Signing and updates | Who keeps it, and how it fares |
|---|---|---|---|
| **Jellyfin** (server) | Windows: an installer and a .NET tray app that starts and stops the server and opens the web UI; FFmpeg bundled. macOS: a Swift menu-bar launcher around the server. | No signing step in the Windows CI. Updates are a new download. | About one maintainer each, in the project's organisation. Alive. |
| **Jellyfin Desktop** (client) | Qt WebEngine with libmpv. | macOS builds are ad-hoc signed. | Version 2.0 shipped for Linux only in December 2025; a year later Windows and macOS are still pre-releases. |
| **Audiobookshelf** | Windows only: an installer and a C# tray app (open in browser, start and stop, start at login, logs, port, updates). | No signing step. CI rebuilds on each server release, with a smoke test. | One contributor, under the project's organisation. Healthy. No macOS equivalent. |
| **Syncthing** | The core ships a daemon with a web UI and treats wrappers as separate integrations. `syncthing-macos` is a native menu-bar bundle. | `syncthing-macos`: Developer ID, notarised in CI, Sparkle updates, a Homebrew cask, a bot that bumps the bundled Syncthing. | `syncthing-macos` is healthy, in the project's organisation. **SyncTrayzor**, the Windows wrapper, embedded Chromium, went unmaintained for about four years, broke with Syncthing 2.0 and was archived in 2025. Its author held the update server, so the fork could not reach existing users. |
| **Sonarr, Radarr** | Windows: an installer, as a service or a tray app. macOS: an `.app` in a zip. | No signing. The macOS instructions tell users to sign it themselves and remove the quarantine flag; the project says signing would need personal information for Apple. Built-in updater. | Core team. Works, with a rough first run on a Mac. |
| **Stash** | One Go binary with a tray icon. | Unsigned, with steps to get past the warning. Offers to download FFmpeg at setup. | Core team. |
| **Navidrome** | A Windows installer that sets up a service. Nothing more for macOS than archives. | | Core team. |
| **Immich** | Nothing: Docker only. The maintainers cite specially built native libraries and the time taken from the product. | | |
| **Ollama** (company-funded) | A native shell around the system webview. It began as Electron on macOS and a Go tray app on Windows, and replaced both. | Signed on both platforms, its own updater. | Paid staff. |

#### Apps with a Python backend

| Project | How it is built | What happened |
|---|---|---|
| **ComfyUI Desktop** (company-funded) | Electron. The first version ran uv at start-up to build an environment on the user's machine. | Its forum filled with failures to create that environment. The repository was archived in June 2026; the rewrite downloads environments built ahead of time. Signing and updates go through a paid service. |
| **JupyterLab Desktop** | Electron with a bundled conda environment, each binary in it signed for notarisation. | No release from August 2024 to July 2026. An issue titled "Should we archive this project?" (April 2025) cited the duty to keep the embedded browser patched and the labour of testing by hand on three systems. Revived since. |
| **Datasette Desktop** | Electron and python-build-standalone, macOS only. | Last release February 2023. The request for Windows has been open since 2021. |
| **Open WebUI Desktop** | Electron. Downloads Python and uv on first run, then installs the server. | Young, one main contributor. The Windows signing step is allowed to fail, so unsigned releases can ship. |
| **MusicBrainz Picard** | PyInstaller. An installer, a portable build and a Microsoft Store package. | Healthy. Azure Artifact Signing on Windows, Developer ID and notarisation on macOS, helper binaries pinned by checksum. Backed by a foundation. |
| **calibre** | Its own build system, which builds every dependency from source. | Healthy for many years, with one maintainer whose main work it is. Deliberately has no auto-update and is in no app store. |
| **yt-dlp front ends** | Open Video Downloader (Tauri, AGPL) is signed and notarised and is in the Microsoft Store. Parabolic bundles pinned yt-dlp, FFmpeg and Deno. | Open Video Downloader's README recommends its GitHub build over the Store one, where updating yt-dlp in place is not allowed. Parabolic's last stable release, in May 2026, pins a yt-dlp from March. None was found in the Mac App Store. |

#### The patterns

**Where it stays healthy:**

- A thin wrapper: a tray or menu-bar icon that starts the server and opens the browser, or at most the system's own webview.
- The whole chain automated: an upstream release builds, signs, notarises, smoke-tests and publishes with no hand work, and CI checks the signatures.
- Credentials and the update address held by the project's organisation.
- The wrapper kept under the project's own organisation, but apart from the core.
- The existing web UI reused. No surveyed project keeps a second, native UI for the same server.

**Where it stalled or was abandoned:**

- An embedded browser engine (Electron, CEF, Qt WebEngine), which must be kept patched whether or not the product changes.
- A Python environment resolved on the user's machine at first run.
- Manual testing on every platform for every release.
- One volunteer who also holds the certificate or the update server.
- macOS as an afterthought, ending in Terminal commands for users.

### 4. What it costs

**Money, a year:**

| Item | Cost | Notes |
|---|---|---|
| Apple Developer Program | 99 USD | Needed to sign and notarise. No waiver for open source. An individual enrols under their legal name, which is the name users see; an organisation needs a legal entity and a D-U-N-S number. |
| Windows signing | 0 to about 120 USD | See below. |
| CI runners, release hosting | 0 | GitHub's hosted macOS and Windows runners are free for public repositories. |

**Windows signing, the options:**

| Option | Cost | Catch |
|---|---|---|
| Azure Artifact Signing (called Trusted Signing until 2026) | about 10 USD a month | Individuals are eligible only in the USA and Canada; organisations in more countries. What Picard, ESPHome and Home Assistant use. |
| SignPath Foundation | free | For open-source projects, at its discretion. The publisher users see is "SignPath Foundation". It asks for builds that can be traced to the repository, a manual approval of each release, and a signing policy page. None of the surveyed projects uses it. |
| Certum's open-source certificate | 49 EUR | Issued to a person. Whether it can sign unattended in CI is not documented. |
| Microsoft Store, as MSIX | free | Microsoft signs it, and it is the only route with no SmartScreen warning. Store policy limits code downloaded after install, which is what *Update yt-dlp now* does. |
| An ordinary certificate | 150 USD and up | The key must live on a hardware token, and a certificate now lasts at most 460 days. |

**What signing does not buy.** On Windows, a signed installer from a new publisher still meets SmartScreen's warning until enough people have installed it; an extended-validation certificate no longer skips that. On macOS since version 15, an app that is not notarised can no longer be opened with a Control-click: the user must go into System Settings. So an unsigned Mac app is not credible for the people a desktop app is meant for.

**Channels.** GitHub Releases is where every surveyed project starts, Home Assistant included. A Homebrew tap of the project's own and winget are cheap additions. Homebrew's main cask repository refuses apps that fail Gatekeeper. The Mac App Store is out: its rules bar downloading media from sources such as YouTube, and bar an app updating its own code.

**Updates.** Tauri's updater, Sparkle on macOS, WinSparkle and Velopack all work from a static file on GitHub Releases. Each adds a signing key of its own, and losing it strands every installed copy. A notice that a new version exists, with a link, is a fair first version; calibre and Jellyfin do no more.

**The recurring work,** which is the real price:

- A release each time yt-dlp, Deno or FFmpeg needs one, on every platform shipped: weekly, on the image's present rhythm.
- Each year's new macOS and Windows, and the retiring of old CI runner images.
- Renewals: the Apple membership, the Windows identity or certificate.
- Custody of the updater key and the signing credentials, so that someone else could take over.
- Antivirus false positives, and SmartScreen's wait after each new release.
- A new kind of support question: the app will not open, the port is taken, where the data went, how to uninstall.
- A fifth and sixth install route under OPS-1, each with tested steps, release checks and a page on the documentation site.

### 5. Shapes a desktop app could take

Effort is this report's rough estimate, on the planning project's XS to XL scale.

| | Shape | What it gives | What it needs | Effort | Risk |
|---|---|---|---|---|---|
| **A** | **Installable web app.** A web app manifest, so that a browser offers to install the UI as an app with its own window and icon. | A window onto any Boardtape the user can already reach. No server on the desktop. | A manifest and icons in `web/`. Browsers differ in when they offer it, and Chromium wants a secure context, which a plain-HTTP address on the LAN is not. Does nothing inside Home Assistant. | S | Low. No new release artefact. |
| **B** | **Client app.** A signed shell that shows a remote Boardtape, as Music Assistant's does. | The same as A, with a name in the Dock. | Everything in section 4, for an app that does nothing a browser tab does not. Music Assistant's client earns its place with a native player; Boardtape plays nothing. | L | Poor return. |
| **C** | **A package manager install for Macs.** A Homebrew tap whose formula installs Boardtape, FFmpeg and Deno, and runs it at login. | Boardtape running on a Mac in two commands. | A formula kept in step with each release, which a bot can do. The server on macOS in CI. No signing, no updater. | M | Low. Reaches only people who use a terminal. |
| **D** | **macOS launcher.** A signed, notarised menu-bar app that carries Python, Boardtape, FFmpeg and Deno, starts the server and opens the browser. | Boardtape on a Mac by dragging one icon. | Its own repository; a bundle built in CI; signing, notarisation and an updater; first-run design; the weekly rebuild; documentation and release checks. | L to XL | Medium: cadence and key custody. |
| **E** | **Windows launcher.** The same for Windows. | Boardtape on a PC from one installer. | All of D, and first the port of the server in section 2. | XL, mostly the port | High: the port touches the code that keeps the library safe. |
| **F** | **A native interface** in place of the web UI. | | A second UI held to the same accessibility and browser requirements. | XL, for ever | Not recommended. |

## Suggested strategy

In stages. Each ends in something usable and a point at which to stop.

**Stage 0. Decide who it is for, after `0.1.0`.** Everything below depends on a question this report cannot answer: who would run Boardtape on a laptop or a desktop PC, with no Home Assistant and no always-on server, and where would the library they publish be played? There is no evidence on hand; no user has asked. The launch audience is the Home Assistant community, and `0.1.0` is not out. So the first step is a Discussion, and then a brief if the product owner wants one. The brief is the product author's to write; [the last section](#for-the-product-owner) lists what it would have to answer.

**Stage 1. Make what exists easy on a Mac (shapes A and C).** Two small pieces, which may be all that is ever needed:

- Claim macOS for the native install: a macOS job in CI, the classifier, tested steps in the README. This is wanted whatever comes next, since a launcher is that install in a bundle.
- A Homebrew tap, and perhaps the manifest. How many people use the tap is the cheapest measure of demand there is.

Both are new behaviour that no accepted PRD asks for, so both need the product owner's word first.

**Stage 2. A macOS launcher (shape D), if stage 1 shows demand.** What the survey recommends for it:

- **A thin tray launcher that opens the default browser.** No window of its own, for the reasons in section 2 (the bookmarklet, the session) and section 3 (every abandoned project embedded a browser).
- **Apple silicon only.** Home Assistant's installer and ESPHome both narrowed their targets, and Homebrew reports that macOS 27 drops Intel.
- **Its own repository in the Boardtape organisation,** as the Home Assistant app has (PD-14): packaging, built from a released version, never from `main`. It needs its own ruleset before agents work in it.
- **A relocatable Python and a locked environment, assembled in CI.** Not a freezer, which would break *Update yt-dlp now* and plugins; and not an install on the user's machine at first run, which ComfyUI gave up and ESPHome needs a repair workflow for.
- **Tauri 2 for the shell,** on the strength of three Open Home Foundation projects: signing, notarisation and an updater come with it, and the same shell would serve Windows later. The alternative is a small Swift app with Sparkle, as `syncthing-macos` has, which is more native and macOS only. Either adds a language the project does not use today.
- **Automated from tag to published release,** with CI verifying the signature and notarisation, and the weekly yt-dlp rebuild producing a desktop build too.
- **Credentials held by the organisation,** documented so that a successor could release.
- **Labelled optional and experimental,** with the image and the Home Assistant app as the reference installs.

The ADRs this stage would need, each a decision for a person: the shell and its licences (Tauri is MIT or Apache-2.0, new to the project); how the bundle is assembled and how FFmpeg is built for it; how first run works without a log; how updates reach installed copies and who holds the key; where data lives on a Mac. Two of these change a security control or add a licence, so the product owner approves them.

**Stage 3. Windows, only on evidence.** Until then, the honest answer for a Windows user is Docker Desktop, which already runs the image ([ADR-0024](../adr/0024-plugin-directory-writers.md) records its quirks). A Windows launcher needs the server ported first, and that is the largest single piece of work in this report. It should be its own brief and its own decision, not a line item of "the desktop app". If it is ever built, the shell from stage 2 carries over, and the survey's advice on signing applies: check eligibility for Azure Artifact Signing before choosing, and expect SmartScreen's warning for the first weeks whatever is chosen.

**Not recommended at any stage:** a client app (B), a native interface (F), Electron or any embedded browser, the Mac App Store, and building the Python environment on the user's machine.

## For the product owner

These are yours, and a brief would have to answer them. This report does not.

1. **Who is the user?** Someone with a Mac or PC and no server is not one of the three users in PRODUCT.md. What do they play the library with, if not Music Assistant?
2. **Is a library that is current only while the computer is awake acceptable** for that user? Subscriptions do not run while the app is quit or the laptop sleeps.
3. **Window or server?** Is the wish a nicer way to open a Boardtape that runs elsewhere, or Boardtape running on the desktop? This report assumed the second matters more.
4. **Whose name signs it?** An individual Apple enrolment shows a person's legal name to every user; an organisation needs a legal entity. The Servarr wiki gives personal information for Apple as its reason for shipping Radarr unsigned. Windows signing through Microsoft is open to individuals only in the USA and Canada.
5. **Is a release every week or so, signed, on up to three more targets, a commitment the project wants** while it has one maintainer?
6. **Does Windows matter enough to port the server?** If so, that is a project of its own.
7. **Where does this sit on the roadmap,** beside Phase 2's extension, streaming and OIDC?

## What was not verified

- **Nothing was built.** Installer sizes, how long notarisation takes, whether Deno and FFmpeg pass notarisation inside a bundle, and whether the server's test suite passes on a macOS runner are all untested.
- **Signatures were read from CI workflows, not from binaries.** "No signing step" means none was found in the workflow.
- **Azure Artifact Signing.** The price comes from Microsoft's documentation, not its pricing page, and two Microsoft pages give different lists of countries for organisations.
- **Homebrew.** Whether casks that fail Gatekeeper were disabled in September 2026, as announced, was not confirmed. That macOS 27 drops Intel is Homebrew's statement, not Apple's.
- **Jellyfin's macOS builds:** whether current ones are notarised.
- **Browsers.** When each browser offers to install a web app, and what Safari's *Add to Dock* needs, were not tried.
- **Why Home Assistant chose Tauri** is not stated in anything read. That its installer's maintainers are paid staff is an inference from the announcement and the commit history.
- **The server on Windows** was judged from the source, not by running it.
- **Demand.** No user was asked.

## Sources

Read on 2026-12-27. Repository facts were checked through GitHub's API.

**Home Assistant and the Open Home Foundation**

- <https://www.home-assistant.io/blog/2026/12/21/meet-the-home-assistant-installer/>, <https://www.home-assistant.io/installer/>, <https://github.com/home-assistant/installer>
- <https://esphome.io/blog/2026/08/04/simplify-your-esphome-setup-with-the-new-desktop-app/>, <https://github.com/esphome/esphome-desktop>
- <https://github.com/music-assistant/desktop-app>, <https://www.music-assistant.io/companion-app/>
- <https://www.home-assistant.io/installation/>, <https://github.com/home-assistant/iOS>, <https://github.com/hass-agent/HASS.Agent>

**Other projects**

- Jellyfin: <https://github.com/jellyfin/jellyfin-server-windows>, <https://github.com/jellyfin/jellyfin-server-macos>, <https://github.com/jellyfin/jellyfin-desktop>
- Audiobookshelf: <https://github.com/audiobookshelf/audiobookshelf-windows>
- Syncthing: <https://github.com/syncthing/syncthing-macos>, <https://github.com/canton7/SyncTrayzor>, <https://github.com/GermanCoding/SyncTrayzor>, <https://forum.syncthing.net/t/reviving-synctrayzor/24198>
- Sonarr and Radarr: <https://wiki.servarr.com/radarr/installation/macos>, <https://wiki.servarr.com/sonarr/installation/windows>
- <https://github.com/stashapp/stash>, <https://github.com/navidrome/navidrome>, <https://github.com/immich-app/immich/discussions/1657>, <https://github.com/ollama/ollama>
- ComfyUI: <https://github.com/Comfy-Org/desktop>, <https://github.com/Comfy-Org/Comfy-Desktop>
- JupyterLab Desktop: <https://github.com/jupyterlab/jupyterlab-desktop>, and its issue 890
- <https://github.com/simonw/datasette-app>, <https://github.com/open-webui/desktop>, <https://github.com/metabrainz/picard>, <https://github.com/kovidgoyal/calibre>
- yt-dlp front ends: <https://github.com/jely2002/youtube-dl-gui>, <https://github.com/NickvisionApps/Parabolic>, <https://github.com/aandrew-me/ytDownloader>

**Packaging, signing, updates and channels**

- Apple: <https://developer.apple.com/programs/enroll/>, <https://developer.apple.com/help/account/membership/fee-waivers/>, <https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution>, <https://developer.apple.com/news/?id=saqachfa>, <https://developer.apple.com/app-store/review/guidelines/>
- Microsoft: <https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options>, <https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation>, <https://learn.microsoft.com/en-us/azure/artifact-signing/faq>, <https://learn.microsoft.com/en-us/azure/artifact-signing/quickstart>, <https://learn.microsoft.com/en-us/windows/apps/publish/store-policies>
- Other signing: <https://signpath.org/terms>, <https://shop.certum.eu/open-source-code-signing-on-simplysign.html>, <https://cabforum.org/2025/11/17/ballot-csc-31-maximum-validity-reduction>
- Packaging: <https://v2.tauri.app/develop/sidecar/>, <https://v2.tauri.app/plugin/updater/>, <https://pyinstaller.org/en/stable/feature-notes.html>, <https://docs.astral.sh/uv/concepts/python-versions/>, <https://briefcase.beeware.org/en/stable/reference/platforms/macOS/index.html>
- Updates: <https://sparkle-project.org/documentation/>, <https://github.com/vslavik/winsparkle>, <https://docs.velopack.io/>
- Channels: <https://docs.brew.sh/Acceptable-Casks>, <https://brew.sh/2025/11/12/homebrew-5.0.0/>, <https://learn.microsoft.com/en-us/windows/package-manager/package/repository>
- Bundled tools: <https://www.ffmpeg.org/legal.html>, <https://github.com/yt-dlp/yt-dlp/wiki/EJS>, <https://github.com/BtbN/FFmpeg-Builds>
- CI: <https://docs.github.com/en/actions/reference/runners/github-hosted-runners>, <https://github.com/Azure/artifact-signing-action>
