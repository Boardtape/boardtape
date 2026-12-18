@AGENTS.md

## Public Changelog Convention (CHANGELOG.md -> boardtape.org/changelog/)

`CHANGELOG.md` is the single source of the public changelog at `https://boardtape.org/changelog/`. `.github/workflows/notify-changelog.yml` tells the `Boardtape/boardtape.org` repository when it changes on `main` or when a release is published; that site's generator reads this file.

- Keep following [Keep a Changelog](https://keepachangelog.com/en/1.1.0/): an `## [Unreleased]` section at the top, and one `## [x.y.z] - YYYY-MM-DD` section per release.
- Start each release section with an intro paragraph of one or two sentences: what the release gives a homelab user. It is also the first thing on the GitHub Release page.
- Then a `### Highlights` subsection: three to five short bullets in plain product language, with no ADR, PRD or work-package codes. `boardtape.org/changelog/` shows only the intro and the highlights, and links to the full section in `CHANGELOG.md`.
- Keep the detailed notes for developers, operators and plugin authors (upgrade steps, migrations, security) under `### Added`, `### Changed`, `### Fixed`, `### Removed` and `### Security`.
- Put purely internal work (CI tweaks, workflow linting, test harness refactors, dependency bumps) under `### Internal`. The website generator ignores it; the GitHub Release notes still include it.
- Do not add `### Highlights` to `## [Unreleased]` in ordinary pull requests. Add it only when a milestone is deliberately ready to preview on `boardtape.org/changelog/`.
