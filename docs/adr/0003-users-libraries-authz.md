# ADR-0003: Users, libraries and authorization

- **Status:** accepted (2026-12-04). Superseded in part by [ADR-0034](0034-audio-in-the-browser.md) (2027-01-01): the sentence "Playback stays in the media players" has one exception, listening while marking times.

## Context

Phase 1 targets a single homelab owner. But people will want to invite friends and family to browse or contribute, and retrofitting multi-user support onto a single-user schema means rewriting every route and migration. So the seams have to be there from the start.

## Decision

**Phase 1 ships the full multi-user model in schema 0001,** and exercises only one administrator:

- **Tables:** `users`, `libraries`, `library_members`, `invitations`, `api_keys`, `audit_log`.
- **Scoping:** every library-scoped row carries a `library_id`, and every user-created row carries `created_by`.
- **Authorization:** every route calls `authorize(actor, action, resource)`. In Phase 1 the administrator passes every check, but the calls are wired in and tested, so adding roles in Phase 2 opens no gaps.

**Credentials:**

- **Passwords** are hashed with Argon2id through `pwdlib[argon2]`.
- **API keys** are stored as hashes. Each belongs to a user and is capped at that user's role.
- **Bootstrap:** a first-run setup wizard (or `boardtape create-admin`) creates the administrator.

**Phase 2 adds per-library roles,** plus shareable one-time invitation links (SMTP optional) and *request mode*, where contributors' submissions wait for approval:

| Role | Can |
|---|---|
| owner | everything, including managing members |
| editor | edit setlists and chapters, republish, retry |
| contributor | submit URLs and tracklists |
| viewer | browse the archive and the activity feed |

**Instance-admin settings are not library roles.** Plugins, storage, secrets and import roots are instance-wide settings, so a library role can never reach them.

Playback stays in the media players. Boardtape roles only control curation.

## Consequences

- **Phase 1 carries tables and checks that one admin doesn't need.** That small cost buys a safe Phase 2.
- **The audit log is written from Phase 1,** so history exists before roles do.
