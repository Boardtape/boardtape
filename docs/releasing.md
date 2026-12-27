# Releasing

Releases are cut by pushing a `v*` tag on a commit that is already on `main`, whose version matches both `packages/*/pyproject.toml` files. Release-please will open those version-bump pull requests once Phase 1 begins; until then, the version bumps and `CHANGELOG.md` are done by hand.

Each release is followed by a second pull request, in the Home Assistant app's repository, once its image is published ([below](#the-home-assistant-app)).

## What `release.yml` does

| Job | OIDC token | Does |
|---|---|---|
| `check` | none | Fails unless the tag is a normalised PEP 440 version (`v1.0.0rc1`, not `v1.0.0-rc.1` or `v1.0.0c1`) with no local version (`+…`) and no epoch (`N!`), the tagged commit is an ancestor of `origin/main`, the tag matches both package versions, and the server requires exactly `boardtape-sdk==<version>`. Extracts the release notes from `CHANGELOG.md` (below). Runs `scripts/check_pins.py`, which also checks that `web/package.json` and `deploy/compose/.env.example` name this version, and the test suite. Restores no caches. |
| `web` | none | Builds the web UI with pnpm, as an artifact. |
| `dist` | none | Builds the wheels and sdists in a clean job: only uv and the web artifact, with no dev dependencies, no project environment and no Node toolchain. Checks them with `.github/scripts/check-dist.py` (CI's `package` job runs the same check) and uploads them as `dist-sdk` and `dist-server`. These are the files PyPI and the GitHub Release get. |
| `ffmpeg-source` | none | Writes the source of the FFmpeg the image builds (`.github/scripts/ffmpeg-source.sh`): a `git archive` of the release tag the Dockerfile pins, after checking that the tag is the pinned commit, with its sha256. This is the LGPL-2.1 corresponding source; the GitHub Release attaches it. |
| `image` | none (`packages: write`), environment **`ghcr`** | Waits for `ffmpeg-source`, so no image is pushed whose FFmpeg source couldn't be produced. Calls `image.yml`. It builds amd64 and arm64 from the tagged commit on native runners, without the GitHub Actions cache, smoke-tests each, and pushes by digest with SBOM and provenance attestations. It then merges one manifest as `ghcr.io/boardtape/boardtape:<version>`. It never touches `:latest`. |
| `latest` | none (`packages: write`), environment **`ghcr`** | Stable releases only. Runs after `check` and `image`, beside the publish jobs, and calls `latest.yml`: it moves `:latest` to `:<version>`, but only if this is the highest *released* stable tag (see below), so a backport such as `v0.1.5` after `v0.2.0` doesn't move `:latest` back. Pre-releases never get `:latest`. |
| `publish-sdk` | `id-token: write`, environment **`pypi-sdk`** | Runs after `dist` and `image`, then publishes `boardtape-sdk` with PyPI trusted publishing. |
| `publish-server` | `id-token: write`, environment **`pypi`** | Runs after `publish-sdk`, then publishes `boardtape`. |
| `github-release` | none (`contents: write`, the only job with it) | Runs last, after `publish-server`. Checks that the tag still names the commit the run built. Makes the GitHub Release for the tag as a draft, with the notes from `check`, marked as a pre-release for `a`, `b`, `rc` and `.dev` versions. Attaches the wheels, the sdists and the FFmpeg source, downloads them again, and compares them with the run's own files by name and SHA-256. Only then does it publish the release ([Immutable releases](#immutable-releases)). A re-run finishes a draft and changes nothing in a published release ([below](#if-a-release-fails-part-way)). |

Every job checks out the tagged commit (`github.sha`), never a ref that could move meanwhile.

Only the two publish jobs can mint a PyPI OIDC token, and each can mint it only inside its own GitHub environment. Only jobs in the `ghcr` environment push to GHCR from a release, so a maintainer approves each push. GitHub asks for one approval per pushing job: the amd64 build, the arm64 build, the manifest merge and, for stable releases, `latest`.

The publish jobs wait for `image` because it is the only job that builds and smoke-tests the tagged commit's image on both architectures (CI's `docker` job covers pull requests and `main`). So nothing reaches PyPI unless both architectures built and passed the smoke test. The cost is ordering: GHCR gets `:<version>` (and, from the `latest` job, perhaps `:latest`) a few minutes before PyPI gets the packages, or without them if a publish job then fails (see below).

### Release notes come from the changelog

`check` copies the GitHub Release's notes from `CHANGELOG.md` (`.github/scripts/release-notes.py`): the section whose level-2 heading names the tag's version, up to the next level-2 heading. Write it as `## [0.1.0a1] - 2026-12-04`; `## [v0.1.0a1]`, `## 0.1.0a1` and `## [0.1.0a1](link)` work too. Relative links become absolute links into the tagged tree. `check` fails, before anything is built or published, if the section is missing or empty, or if its heading still says "Unreleased". Write its first lines as a summary: they are what people see on the Releases page.

### What the checks don't protect

GitHub runs `release.yml` as it is in the tagged commit, and the environments' `v*` rule only looks at the tag's name. Anyone who can push a `v*` tag can therefore point it at any commit, including one whose `release.yml` skips every check, and still get the `ghcr` and PyPI environments. The "tagged commit must be on `main`" check only catches mistakes, such as tagging the wrong commit. The security boundary is who may create `v*` tags and who approves the `ghcr` and PyPI deployments; see the setup below.

Because the tagged commit must be on `main`, releasing from a maintenance branch needs that check widened first.

### Immutable releases

GitHub's [immutable releases](https://docs.github.com/en/code-security/supply-chain-security/understanding-your-software-supply-chain/immutable-releases) are a repository setting; [Settings](#settings) says where it is. While it is on, publishing a release locks it:

- Its tag cannot be moved, and cannot be deleted while the release exists.
- Its files cannot be changed or removed, and none can be added.
- GitHub makes a signed attestation of the tag, its commit and the files. `gh release verify <tag>` checks it, and `gh release verify-asset <tag> <file>` checks a downloaded file against it.

That is why `github-release` keeps the release a draft until every file is attached and has been read back, and why it never changes a published release: a published release that lacks a file could not be completed.

The setting does not protect:

- **Releases published before it was turned on.** `v0.1.0a1` to `v0.1.0rc3` were. They stay as they are: only the tag ruleset guards their tags, and anyone who may write to the repository can still replace their files.
- **A release's title and notes, and whether it is marked as a pre-release or as the latest release.** These can still be edited after it is published.
- **A draft, or a tag whose release is not published yet.** Between the push of the tag and the end of `github-release`, only the tag ruleset guards the tag.
- **The release against deletion.** Once an immutable release is deleted, its tag can be deleted too, but GitHub never accepts that tag name again. So a deleted release cannot be made again under its version.
- **PyPI and GHCR.** The packages and the image are not part of the GitHub Release.

## One-time repository setup

### Before the first push and the first tag

Some of these settings can only be made once the repository exists, but all of them must be in place before the first `v*` tag.

- [ ] **Private vulnerability reporting.** Turn on *Private vulnerability reporting* in the repository's security settings. [SECURITY.md](../SECURITY.md) and the issue templates' "Security vulnerability" link both send reporters there.
- [ ] **Content reports reach maintainers.** [CODE_OF_CONDUCT.md](../CODE_OF_CONDUCT.md) tells people to use GitHub's "Report content" option. Check that maintainers are notified of those reports, and of advisories marked "Code of Conduct".
- [ ] **The `ghcr`, `ghcr-weekly`, `pypi` and `pypi-sdk` environments exist, with their rules, before the first `v*` tag.** GitHub creates an environment that a workflow references but that doesn't exist yet, and creates it *unprotected*. PyPI's trusted publishers match only on the workflow and the environment name, so an unprotected environment would publish with no review, and an unprotected `ghcr` would push images with none. Set them up as described below.
- [ ] **Web commits are signed off.** Turn on **Settings → General → Require contributors to sign off on web-based commits**. Without it, a commit made in the GitHub web UI has no `Signed-off-by` trailer and fails the DCO check.
- [ ] **Dependabot pull requests stay off.** Dependabot's security-update pull requests are never signed off, so they always fail the DCO check. Leave Dependabot security updates and version updates off; Renovate is the update bot. Dependabot *alerts* are fine.
- [ ] **The GHCR package is public.** It starts private. Make it public after the first image push (see below).
- [ ] **No aborted stable tag stays in the repository.** The weekly rebuild only picks a stable tag that is on `main` and has a published image, so an aborted tag doesn't break it. Delete an aborted tag anyway, so it can't be picked up later or mistaken for a release.

`:latest` only appears after the first *stable* release. Until then, Compose users run the version pinned in `.env.example` (`BT_VERSION`) or build the image locally.

### Settings

- **Tag ruleset.** In **Settings → Rules → Rulesets**, add a tag ruleset that targets `v*` and restricts creations, updates and deletions, with only maintainers (a maintainers team or the Maintain/Admin roles) in its bypass list. Without it, anyone with write access can push a release tag.
- **Immutable releases.** In **Settings → General**, under **Releases**, turn on **Enable release immutability**. The tag ruleset still lets its bypass list move or delete a released tag, and anyone with write access can replace a release's files; with this on, neither is possible for a release published from then on. It changes nothing for the releases published before ([Immutable releases](#immutable-releases)). `gh api repos/Boardtape/boardtape/immutable-releases` shows whether it is on.
- **Release environments.** In **Settings → Environments**, create `ghcr`, `pypi` and `pypi-sdk`, and give each a deployment rule that allows only tags matching `v*` (*Deployment branches and tags → Selected branches and tags → add tag rule `v*`*). Without the rule, any branch's workflow could request the environments.
- **Required reviewers.** On those three, add maintainers as required reviewers, and turn on *Prevent self-review* if there is more than one maintainer. This is required, not optional: the tag rule only checks the tag's name, so the reviewer is the last check that the run is a real release.
- **Weekly environment.** Create `ghcr-weekly` with a deployment rule that allows only the branch `main`, and no reviewers, so the scheduled rebuild is never held up. Only the weekly rebuild's pushing jobs use it.
- **Squash merges keep sign-offs.** Set the squash-merge default commit message to *Default to commit messages* or *Pull request title and commit details*. The DCO check runs on pull requests only (see [CONTRIBUTING.md](../CONTRIBUTING.md#developer-certificate-of-origin)).
- **GHCR package.** After the first image push, open the `boardtape` package under the organization's **Packages** tab. Set its visibility to **public** (GHCR packages start private), and check that it's linked to `Boardtape/boardtape`. If *Public* is greyed out ("Setting is disabled by organization administrators"), an organization owner must first tick **Public** under the organization's **Settings → Packages → Package creation**. The image's `org.opencontainers.image.source` label normally links it; if not, use *Connect repository*.

## PyPI trusted publishers

`boardtape` and `boardtape-sdk` were claimed on PyPI by the first release, `v0.1.0a1`, through pending trusted publishers. Each project now has one trusted publisher:

| Package | Workflow | Environment |
|---|---|---|
| `boardtape` | `release.yml` | `pypi` |
| `boardtape-sdk` | `release.yml` | `pypi-sdk` |

PyPI matches a publisher on the repository, the workflow and the environment, and then only lets it upload to the project it belongs to. So each environment must belong to exactly one project. If a publish job fails with `400 Non-user identities cannot create new projects`, PyPI accepted the job's identity but the matching publisher names a different project: compare the publishers on PyPI with the table above, fix them, and use **Re-run failed jobs**.

A new package published from this repository needs its own environment and its own pending publisher, registered under the package's exact name. A pending publisher does not reserve the name; only the first upload does.

## `:latest` and the weekly rebuild

**The highest released stable tag.** `.github/scripts/latest-stable-tag.sh` picks it. A tag counts only if it is stable (`v<release>[.postN]`; pre-releases, dev releases and non-version tags never count), its commit is on `main`, and its `:<version>` image exists on GHCR. So a tag whose release failed before its image was pushed never counts. Candidates are tried from the highest down. A "not found" from the registry skips a tag; any other registry error fails the job, so a transient error never moves `:latest` backwards.

**The weekly rebuild.** `weekly-rebuild.yml` takes the highest released stable tag. It re-locks `yt-dlp` and `yt-dlp-ejs` once, so both architectures build from the same `uv.lock`, with a three-day cooldown: only files uploaded at least three days earlier count. The cutoff is an absolute time, which uv records in `uv.lock`. The release's own lock is kept rather than downgraded when it already has something newer than the cutoff, or when the yt-dlp floor in `pyproject.toml` is newer than the cutoff, so nothing older qualifies. Before building, it runs the release's YouTube tests against the new lock, including the yt-dlp option audit (`test_youtube_extra_args_audit.py`): a yt-dlp that adds an option or a `youtube` extractor argument nobody has reviewed stops the rebuild, and the image already published stays. It then rebuilds with `DEBIAN_UPGRADE=1`, which applies the Debian updates published since the release (release images don't, so they stay reproducible); the base image digests, Python, FFmpeg and Deno stay as tagged. It uses no uv or build cache, smoke-tests both architectures (the smoke test runs `yt-dlp --version` and imports the bgutil plugin offline), checks that their `bundled-versions.json` files agree, pushes `:<version>-ytdlp<YYYYMMDD>` (its OCI `created` date is the rebuild's), and moves `:latest` to that rebuild. Its pushing jobs run in the `ghcr-weekly` environment. Until a stable release exists, it does nothing.

**One writer of `:latest`.** `:latest` only moves in `latest.yml`, which both `release.yml` and the weekly rebuild call. Its one job is the only thing in the repository-wide `ghcr-latest` concurrency group; image builds and publish jobs run outside it. Inside the group, it checks again that the tag is still the highest released stable tag before it moves `:latest`. A weekly run that was queued behind a newer release leaves `:latest` alone.

GitHub keeps at most one *pending* job per concurrency group. If a third `:latest` move queues while one is running and one is pending, GitHub cancels the older pending one. Only that move is lost, never an image build or a PyPI publish. Re-run that `latest` job, or let the next weekly rebuild move `:latest` to the highest released stable tag.

## If a release fails part-way

What a failed run leaves behind depends on where it stopped:

- **`check`, `web` or `dist` failed, or an `image` build leg failed:** nothing is on PyPI and no GHCR tag moved. A leg may have pushed its architecture's image by digest; untagged, it's harmless and can be deleted from the package's versions. If the cause was transient, use **Re-run failed jobs**. If the tagged commit is wrong, a maintainer may delete the tag and tag a fixed commit with the same version, because nothing under that version was published. Immutable releases do not prevent this: the tag is locked only when `github-release`, the last job, publishes the release. GitHub runs `release.yml` as it is in the tagged commit, so a fix to the workflow itself also needs the new tag, not a re-run. The tag ruleset lets only its bypass list delete a `v*` tag, and GitHub answers a maintainer's delete with "Bypassed rule violations… Cannot delete this tag" followed by `[deleted]`: the tag is gone.
- **`image` merge failed:** as above, but both architectures' images are on GHCR by digest, untagged. Fix the cause and use **Re-run failed jobs**; the publish jobs follow once `image` passes.
- **`publish-sdk` or `publish-server` failed:** GHCR already has `:<version>` (and perhaps `:latest`), PyPI has nothing or only the SDK. Fix the cause and use **Re-run failed jobs**, not *Re-run all jobs*.
- **`latest` failed or was cancelled:** `:<version>` and PyPI are unaffected. If GitHub cancelled the pending `latest` job (see above), the whole run shows as *cancelled* even though both publish jobs succeeded: check the jobs, not the run's status. Re-run the `latest` job, or wait for the next weekly rebuild.
- **`github-release` failed:** the packages and the image are out; only the Releases page is missing, or holds a draft, which only people with write access see. Re-run the job. What it does depends on what it finds for the tag:
  - *No release:* it starts again, as the first run did.
  - *A draft:* it finishes it. The draft gets this run's notes and files, files of the same name are replaced, and it is published once its files are exactly the run's. If its files are not exactly the run's after the upload, the job fails without publishing: re-run it, after deleting the draft if it holds a file the run did not build.
  - *A published release:* it changes nothing. It downloads the release's files and compares them with the run's, by name and SHA-256. It succeeds if they are the same, and fails, showing the difference, if they are not.

  It also fails, before it changes anything, if the tag no longer names the commit the run built, or if more than one release has the tag. (A missing changelog section can't get this far: `check` refuses it.)

  If the job cannot finish a draft, a maintainer can: compare the draft's files with the run's `dist-sdk`, `dist-server` and `ffmpeg-source` artifacts, then publish it on the Releases page. A release that a person publishes also makes `notify-changelog.yml` notify boardtape.org, which a release published by the job does not; the site rebuilds its changelog from `CHANGELOG.md` either way.

  A published release with wrong or missing files cannot be repaired while [immutable releases](#immutable-releases) are on: no file can be added or replaced, and deleting the release loses its tag name for good. Release a new version, as below. For a release published before the setting was turned on, a maintainer can still attach or replace a file by hand.

PyPI never accepts the same file twice. A re-run of failed jobs reuses the run's `dist-*` artifacts, so the publish jobs upload the exact files that `dist` built and checked. `image` is different: it always rebuilds from the tagged commit, so a re-run builds the image again rather than reusing anything. Re-running everything would rebuild and then fail at `publish-sdk` if that version of `boardtape-sdk` is already on PyPI. We don't use `skip-existing`, because it would hide a re-tag that tries to publish different files under an existing version.

If the published files themselves are wrong, don't re-tag. Yank the release on PyPI and release a new version. An image already pushed under that version stays; delete it from GHCR if it must not be pulled. Once the GitHub Release is published as an immutable release, its tag cannot be moved to another commit either.

## The Home Assistant app

The Home Assistant app has a repository of its own, [`Boardtape/home-assistant-app`](https://github.com/Boardtape/home-assistant-app). Home Assistant builds it on each user's device, `FROM` the image this repository publishes, pinned by digest ([ADR-0030](adr/0030-home-assistant-app-runtime.md) decision 1). Nothing in that repository publishes an image, a tag or a release. Home Assistant offers an update when `version` in the app's `boardtape/config.yaml` changes on that repository's `main`, so merging the app's release pull request is what releases the app.

The app's version is the Boardtape release it is built on: the product owner's [decision 2 on home-assistant-app#2](https://github.com/Boardtape/home-assistant-app/pull/2#issuecomment-7934212543), for 0.x. So every Boardtape release, pre-releases included, is followed by one pull request there, opened once this release's image is on GHCR and titled `chore(release): <version>`. It changes, in one commit:

- **`BOARDTAPE_IMAGE`** in `boardtape/Dockerfile`: `ghcr.io/boardtape/boardtape:<version>@sha256:<digest>`, with the digest of the multi-arch index, which `docker buildx imagetools inspect ghcr.io/boardtape/boardtape:<version>` prints as `Digest:`. Never one architecture's digest: Home Assistant builds the app on amd64 and on aarch64.
- **`version`** in `boardtape/config.yaml`, which must equal that tag.
- **`BGUTIL_IMAGE`** in `boardtape/Dockerfile`, the PO-token sidecar, which must equal `BGUTIL_IMAGE_TAG` in `deploy/versions.env` at the release's tagged commit (ADR-0030 decision 8). It moves only when the release moved that pin.
- **`boardtape/CHANGELOG.md`**: its *Unreleased* section becomes `## [<version>] - <YYYY-MM-DD>`. Home Assistant shows it when it offers the update, so it says what changes for a Home Assistant user, and links to this repository's notes for the release.
- **`README.md`'s status and `boardtape/DOCS.md`**, if the release changes what they say.

The app's `scripts/check_pins.py` checks the first three. Its CI reads the tagged commit from the image's `org.opencontainers.image.revision` label, and checks the sidecar against that commit's `deploy/versions.env`. To run the same check by hand, give it a checkout of the tag: `python3 scripts/check_pins.py --versions-env <checkout>/deploy/versions.env`.

`stage: experimental` stays in `config.yaml` until [#383](https://github.com/Boardtape/boardtape/issues/383) is closed. It asked whether Boardtape must itself offer the source of the LGPL libraries that the sidecar's `canvas` package bundles. The product owner decided it on 2026-12-22, as option (b) ([decision](https://github.com/Boardtape/boardtape/issues/383#issuecomment-7962885861)): on the app's installation path, where Home Assistant pulls the sidecar from its upstream registry and builds the app on the device, Boardtape probably does not distribute those libraries, so it makes no source offer for them. The app's `boardtape/licenses/` is brought up to the decision's standard instead: for each bundled library file, per architecture, its exact release, licence grants, source archive and checksum, and the prebuild recipe, with that release's notices, and instructions for replacing a library. #383 closes once that is on the app repository's `main` (the plan's 8.6). #383 blocks the app's `0.1.0`, so every release pull request before then leaves `stage` as it is. Boardtape itself is not tagged `0.1.0` until #383 is closed either, so that the two `0.1.0` releases go out together; release candidates do not wait for it (the product owner's [answer on #386](https://github.com/Boardtape/boardtape/pull/386#issuecomment-7935646506), 2026-12-22).

**No app image is published.** The decision rests on Home Assistant building the app on the user's device. If Boardtape ever publishes an app image or layer that contains these libraries, the question is reassessed, with qualified counsel, before that image is released, and Boardtape must then make the complete corresponding source of each library available itself.

**Who does what.** An agent or any contributor prepares the pull request and says in it what it ran. Only the product owner merges it, since that releases the app to every Home Assistant user who added the repository, as only the product owner tags a release and approves its deployments.

### `0.1.0b1`: the alpha app's data is not kept

The `0.1.0a3` app keeps its database in the app's `/data`, at a revision that `0.1.0b1` refuses: the migrations were squashed ([#384](https://github.com/Boardtape/boardtape/pull/384); [A database from an alpha](database.md#a-database-from-an-alpha)). After the update to the `0.1.0b1` app, the server stops with the message for an alpha's database and changes nothing. So the app's `0.1.0b1` pull request says, in its `boardtape/CHANGELOG.md` section and under *Updates* in `boardtape/DOCS.md`:

- that the update from the `0.1.0a3` app keeps none of its data;
- to take a Home Assistant backup of the app first, which only the `0.1.0a3` app can restore;
- then to uninstall the app with its data, install it again and set it up as new;
- and that a library folder kept from the alpha needs its marker file removed once before the library is created again ([ADR-0027](adr/0027-library-marker-and-crash-safe-trash.md) decision 5; [Starting again with a library folder you already have](database.md#starting-again-with-a-library-folder-you-already-have)).

The same pull request corrects the comment above `stage` in `config.yaml`, which still says "Until Boardtape 0.1.0b1": `stage: experimental` now stays until #383 is settled.

Boardtape's own `0.1.0b1` notes in `CHANGELOG.md` say the same for every installation (the plan's [M7 exit](plans/phase1-implementation-plan.md#m7-settings-and-diagnostics)).

## The coverage figure at `0.1.0b1`

Work package 8.5 of the [plan](plans/phase1-implementation-plan.md#m8-hardening-and-release) adds a coverage report to CI, and sets its floor at the figure measured at `0.1.0b1`. CI measured no coverage then, and no coverage tool was in `uv.lock`, so that figure was measured once, by hand, on the tagged commit, after the tag was pushed:

```bash
git switch --detach v0.1.0b1
uvx --from 'uv==0.13.12' uv run --with coverage coverage run --source=boardtape,boardtape_sdk -m pytest
uvx --from 'uv==0.13.12' uv run --with coverage coverage report
```

It is the line coverage of the two Python packages, `boardtape` and `boardtape_sdk`, from the whole suite. Run it as CI's `test (py3.15, sqlite)` leg runs: on Python 3.15, with `ffmpeg` and `ffprobe` installed, and with `BOARDTAPE_TEST_DATABASE_URL` unset, so the PostgreSQL tests are skipped. Leave out `-n`: `coverage run` does not follow pytest-xdist's workers, so the run is slower than CI's. Code that runs in a process the tests start is not counted. The web UI's coverage is not measured, and is not part of v0.1's floor: 8.5 may add a report for it, but nothing fails on that report until a figure has been measured (the product owner's [answer on #386](https://github.com/Boardtape/boardtape/pull/386#issuecomment-7935646506), 2026-12-22).

Write down `coverage report`'s `TOTAL` percentage, with the commit, coverage's version and the date, in the 8.5 row of the plan, in a pull request of its own, and quote it on the 8.5 issue. 8.5 takes its floor from there. Anyone may measure and record it; it publishes nothing.

It was 95% (95.45%), recorded in the plan's 8.5 row. Since 8.5, CI's `test (py3.15, sqlite)` leg measures the same packages on every pull request, with `-n`, and fails below that floor (`fail_under = 95` in `pyproject.toml`'s `[tool.coverage.report]`). Its figure is not quite the one above: `[tool.coverage.run]`'s `patch = ["subprocess"]`, which measures the pytest-xdist workers, also counts the Python processes the tests start. On `main` at `0.1.0b2.dev0` it gave 95.50% on macOS. Raising the floor is an ordinary pull request; lowering it weakens a check, so it is raised with the product owner first.

## Checklist

### Prepare the release pull request

1. Bump the version everywhere it appears, in one commit; `scripts/check_pins.py` checks that they agree:
   - `version` in `packages/sdk/pyproject.toml` and `packages/server/pyproject.toml`, and the server's `boardtape-sdk==<version>` requirement;
   - `version` in `web/package.json`, in its semver form (`0.1.0a1` becomes `0.1.0-alpha.1`);
   - `BT_VERSION` in `deploy/compose/.env.example`. The check skips this one while the version is a `.devN`, as it is between releases.

   Then update the lock with the pinned uv; a newer uv refuses to touch this workspace:

   ```bash
   uvx --from 'uv==0.13.12' uv lock
   ```

2. In `CHANGELOG.md`, turn the version's heading into `## [<version>] - <YYYY-MM-DD>` with the release date, and check that its first lines summarise the release and its known limitations. That section becomes the GitHub Release notes. At the end of the file, add the version's link definition, comparing from the previous tag, and make `[Unreleased]` compare from the new tag. A release that ends a series of pre-releases, such as `0.1.0`, also gets an `### Upgrading` subsection after its Highlights that gathers every upgrade step since the series began, since boardtape.org shows only the intro and the Highlights.
3. Update every line that names the current release or the release stage, not only the status notes: `git grep -n '<previous version>'` finds most of them.
   - `README.md`: the status block, the install table, the install commands, and the notes on release candidates and pre-releases. For the first stable release, also the lines that say there is no `:latest` yet.
   - `SECURITY.md`: the supported versions, the Home Assistant app's version, and, for the first stable release, the lines that call Boardtape a pre-release.
   - `packages/sdk/README.md` and `packages/server/README.md`, the PyPI pages.
4. Run the [local checks](../CONTRIBUTING.md#local-checks), then merge to `main` with green CI. Title the pull request `chore(release): <version>`, for example `chore(release): 0.1.0a2`: a squash merge makes it the title of the commit that is tagged.

### Before you push the tag

- [ ] The one-time setup above is done: the tag ruleset, immutable releases, the `ghcr`, `pypi` and `pypi-sdk` environments with their `v*` rule and required reviewers, and `ghcr-weekly`.
- [ ] You are tagging the merged commit on `main`: `git fetch origin && git merge-base --is-ancestor <commit> origin/main`.
- [ ] The tag is the normalised version with a `v` in front (`v0.1.0a1`, not `v0.1.0-alpha1`), and it equals both package versions.
- [ ] `CHANGELOG.md` at that commit has the `## [<version>] - <date>` section. `python3 .github/scripts/release-notes.py <version> CHANGELOG.md` prints it, or fails as `check` would.
- [ ] CI on that commit is green, `docker` jobs included.

### Tag and approve

1. Tag the commit and push the tag, signed if you have a signing key set up for Git (`-s`), otherwise annotated (`-a`):

   ```bash
   git tag -s v0.1.0a1 -m "v0.1.0a1"
   git push origin v0.1.0a1
   ```

2. Approve the deployments as the run asks for them: `ghcr` for each image job (the two builds, then the merge); then `pypi-sdk` and `pypi`. For a stable release, the `latest` job asks for `ghcr` once more.

### Afterwards

- Check the GitHub Release, both PyPI pages and the image on GHCR. The release carries an *Immutable* label, the `github-release` job's notice says `immutable: true`, and `gh release verify <tag>` passes. After the very first release, make the GHCR package public (see above).
- Open the app's release pull request in `Boardtape/home-assistant-app`: its image pin, its `version`, the sidecar's pin and its changelog ([The Home Assistant app](#the-home-assistant-app)). It needs the image on GHCR, so it comes after the release, never before. The product owner merges it once its CI is green. For `0.1.0b1`, it carries the [notice for the alpha app's data](#010b1-the-alpha-apps-data-is-not-kept).
- For `0.1.0b1` only: measure and record [the coverage figure](#the-coverage-figure-at-010b1).
- Add a new, empty `## [Unreleased]` section at the top of `CHANGELOG.md`.
- In a pull request titled `chore(release): move main to the development version <next>.dev0`, move `main` to the next release's first development version, `<next>.dev0` (after `0.1.0a1`, `0.1.0a2.dev0`), so that nothing built from `main` carries a released version. Change the same places as for a release (`web/package.json` takes the semver form, `0.1.0-alpha.2.dev.0`), except `BT_VERSION` in `deploy/compose/.env.example`, which keeps naming the release just made. Then run `uvx --from 'uv==0.13.12' uv lock` and `python3 scripts/check_pins.py`.
