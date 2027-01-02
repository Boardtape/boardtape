# Roadmap

- **Owner:** the product owner. A change to a phase's scope is a product decision ([How Boardtape plans work](process.md)).
- **History:** moved here unchanged on 2026-12-15 from [ADR-0001](adr/0001-architecture.md#roadmap), where it was accepted on 2026-12-04.

**Launch audience.** Boardtape launches through the Home Assistant and Music Assistant community. Phase 1 therefore ships as a Home Assistant app (formerly called an add-on) as well as an image and a Python package, and Music Assistant is a supported player from the first release.

**Changes since the move.** 2026-12-16, by the product owner: the Home Assistant app and Music Assistant support were added to Phase 1. 2026-12-31, by the product owner: v0.1 waits for a redesign of the UX and UI, with a step-by-step onboarding flow and step-by-step flows for the tasks that take more than one step ([decision](https://github.com/Boardtape/boardtape/issues/393#issuecomment-8257442122)). A spike audits the UI and proposes the redesign first; what v0.1 must contain of it is decided when the spike reports, and the requirements it changes come as change requests. 2027-01-01, by the product owner: v0.1 contains all 13 parts that [the spike](spikes/2026-12-ux-redesign.md#the-cut-for-010) recommends ([decision](https://github.com/Boardtape/boardtape/issues/393#issuecomment-8293960054)).

Each phase is defined in detail by its PRD. This page says what each phase is for and which PRD covers it. Dates and progress are kept in the [Boardtape Planning](https://github.com/orgs/Boardtape/projects/1) project's Roadmap view, not here ([Backlog and roadmap](process.md#backlog-and-roadmap)).

| Phase | Version | Scope |
|---|---|---|
| **Phase 0** | — | Bootstrap: repository, licensing, workspace, CI, the ported core, a server shell with health check and placeholder UI, and these ADRs. Six spikes. |
| **Phase 1** | v0.1 | Parity with the prototype on a homelab. Schema 0001 (users, libraries, jobs, publications), the job runner and scheduler, SSE, all seven first-party plugins, renditions (chapters, CUE, tags, artwork), publication reconciliation, `import-dir`, the bookmarklet hand-off, four screens and the lean CLI, and a Home Assistant app with Music Assistant support. First, the interface decisions split from [ADR-0006](adr/0006-open-interface-decisions.md) (ADR-0007 to ADR-0022). |
| **Phase 2** | v0.2+ | Live music and cloud: the MV3 extension, Setlist.fm and MusicBrainz, streaming with waveforms, S3, multi-replica PostgreSQL, OIDC, invitations and roles, HTTP leasing and the remote worker. |
| **Phase 3** | — | Ecosystem: SDK 1.0, more sources and players, split per-track renditions, a docs site. |

## Where each phase stands

| Phase | State | Defined by |
|---|---|---|
| **Phase 0** | Done. The bootstrap was released as `0.1.0a1`. All six spikes are done, the last, [Music Assistant](adr/0001-architecture.md#phase-0-spike-music-assistant-musicsync), on 2026-12-16, and the interface decisions in ADR-0007 to ADR-0022 were accepted on 2026-12-16. | [ADR-0001](adr/0001-architecture.md) |
| **Phase 1** | In progress. `0.1.0rc4`, the fourth release candidate for v0.1, was released on 2026-12-28. `0.1.0` waits for a redesign of the UX and UI: no further release candidate of the current UI is planned, the next one is the first that carries the redesign, and the manual release checks are run again on it ([the product owner's decision](https://github.com/Boardtape/boardtape/issues/393#issuecomment-8257442122), 2026-12-31). Milestones and dates are in the [Boardtape Planning](https://github.com/orgs/Boardtape/projects/1) project. | [PRD-0001](prd/0001-phase1-v0.1.md) (accepted) and its [implementation plan](plans/phase1-implementation-plan.md) (draft) |
| **Phase 2** | Not started. No brief yet. | — |
| **Phase 3** | Not started. No brief yet. | — |

Nothing listed under Phase 2 or Phase 3 is promised for v0.1.
