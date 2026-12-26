<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# ADR-0032: Resetting the own port's password through Home Assistant

- **Status:** accepted (2026-12-26). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)): it relaxes a security control, the current password that a change asks for, and it changes what users and API clients observe.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) HA-10 and AUTH-5 (revision 22, from [#488](https://github.com/Boardtape/boardtape/issues/488)), with AUTH-2 and AUTH-8, for issue [#490](https://github.com/Boardtape/boardtape/issues/490).
- **Supersedes:** in part, [ADR-0023](0023-serving-inside-home-assistant.md): the clause of decision 26 that limits setting a password without the current one to a user who "has none". The rest of ADR-0023 stands.
- **Deadline:** accepted before #490 starts. `0.1.0` waits for #490.

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact.

## Context

The Home Assistant app can serve Boardtape on a port of its own, with Boardtape's own sign-in (HA-10). A Home Assistant user signs in there with a password they set in Settings inside Home Assistant. [ADR-0023](0023-serving-inside-home-assistant.md) decision 26 says that setting it "needs no current password when the user has none", and says nothing of a user who has one. Two routes follow from it:

- `POST /api/v1/auth/first-password` needs no current password, and answers `409 auth.password_already_set` once there is one.
- `POST /api/v1/auth/password` needs the current password, through Home Assistant too.

So a lost password has no supported recovery in the app. `boardtape reset-password` (CLI-5) needs a shell, and the app gives none. The product owner decided on 2026-12-24 that an administrator who opens Boardtape through Home Assistant may set a new password without the current one ([#488](https://github.com/Boardtape/boardtape/issues/488#issuecomment-8043376662)), and PRD-0001 revision 22 records it. This ADR decides how.

**What the current password protects there today.** Boardtape inside Home Assistant shares an origin with Home Assistant and every other installed app, and each of them can act in Boardtape as the signed-in administrator ([SECURITY.md](../../SECURITY.md#inside-home-assistant), ADR-0023 decision 27). Such an app, or a person at a browser left signed in to Home Assistant, can already create an API key, which works on the own port until it is revoked. Without the current password they cannot replace the own port's password. That is the control this ADR relaxes.

## Options

- **A. No reset.** The current password stays necessary everywhere, and a lost one stays lost. Creating an API key still works, but the bookmarklet can need a browser signed in on the own port. The product owner decided against this on #488.
- **B. Make the current password optional on `/auth/password`** for a request through Home Assistant. No new route. But one route then has two rules, chosen by how the request arrived, and a mistake in that condition removes the current password on the own port and in every standalone install. The audit entry would also have to tell a change from a reset.
- **C. Let `/auth/first-password` replace a password.** It already needs no current one. But it also sets the username, ends no session, and is refused to a user with a password on purpose; a reset differs on all three.
- **D. A route of its own** (chosen). It accepts requests through Home Assistant and nothing else, so the two existing routes keep their rules and their tests. The cost is a third password route.
- **E. Ask for the Home Assistant password again,** which the Supervisor can check for an app that sets `auth_api: true` ([Home Assistant's developer documentation](https://developers.home-assistant.io/docs/apps/security)). It would stop another app, and a person at an unlocked browser. But the app needs a new permission, Boardtape would handle Home Assistant passwords, which ADR-0023 avoids ("no Supervisor or Core API access, no stored Home Assistant credential"), and creating an API key, which gives lasting access too, would still not ask.

## Decision

Accepted on 2026-12-26 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #563](https://github.com/Boardtape/boardtape/issues/563#issuecomment-8103510330):

> **Decision (2026-12-26): ADR-0032 accepted as recommended.** I decide this as product owner and engineering lead.
>
> I accept:
>
> 1. A route of its own for the reset, which only a request through Home Assistant may use. A Boardtape session and an API key are each refused, and the two existing password routes do not change (decisions 1 to 4 and 7).
> 2. That a reset ends all of that user's Boardtape sessions, leaves their API keys working, and is recorded as `account.reset_password` (decisions 5 and 6).
> 3. That the change form stays beside the reset inside Home Assistant, and that the reset form says what ends and what keeps working (decision 8).
>
> I accept that another app installed in Home Assistant could use the reset to replace the own port's password and sign in there. Such an app can already act in Boardtape as the signed-in administrator and create an API key, so this gives it no new data. I do not want Boardtape to ask for Home Assistant passwords to prevent it.
>
> This supersedes the clause of ADR-0023 decision 26 that limits setting a password without the current one to a user who has none. #490 can move to Ready once the pull request that records this merges.

Option D. The decisions below are the decision.

1. **A new route, `POST /api/v1/auth/reset-password`,** takes a new password and nothing else. It acts on the user the request is signed in as; it has no way to name another. The username does not change.
2. **Only a request through Home Assistant may use it:** one that `authorize()` signed in by its Home Assistant identity, which is an Ingress request as [ADR-0029](0029-ingress-prefix-header.md) defines it, from a Home Assistant administrator. A Boardtape session and an API key are each refused with `403 auth.home_assistant_required`, on the own port and in a standalone install alike. The refusal changes nothing.
3. **It replaces a password; it does not set a first one.** A user with none gets `409 auth.no_password`, as on `/auth/password`, and uses `/auth/first-password`.
4. **AUTH-2's rule applies** to the new password, with the same error codes as the other two routes.
5. **It ends every Boardtape session of that user.** There is no current one to keep: a request through Home Assistant has none (ADR-0023 decision 16). **API keys are not touched.**
6. **It writes an audit entry of its own,** `account.reset_password`, the action `boardtape reset-password` already records, with the number of sessions ended. The actor tells the two apart: the user here, the command line there. A change stays `account.change_password`. The password, the ended sessions and the entry are saved in one transaction.
7. **`/auth/password` and `/auth/first-password` do not change.** Changing a password needs the current one wherever the request comes from.
8. **The form is in *Boardtape's own port* in Settings,** beside the change form, and only for a user who has a password. It asks for the new password twice, and says before it is sent that the reset signs out every browser on the own port and that API keys keep working.

## Consequences

- **#490 builds this.** Its tests cover the reset and signing in on the own port afterwards; the refusals of decisions 2 to 4, each leaving the old password and the sessions as they were; that an API key still works after a reset; the audit entry; and what the form says. `docs/requirement-checks.md` names them under HA-10 and AUTH-5.
- **`SECURITY.md` changes with the code.** Its *Home Assistant's own port* item says that once a password is set, changing it needs the current one. It must also say that a reset through Home Assistant does not.
- **Another installed app gains one thing:** acting as the signed-in administrator, it can replace the own port's password, which signs that user out there and lets the app sign in as them. It could already act as that administrator through Home Assistant and create an API key for the own port, so it reaches no data that it could not reach before. The same holds for a person at a browser left signed in to Home Assistant.
- **The user can see it and undo it.** The audit log shows the reset, and the user can reset the password again through Home Assistant.
- **A reset does not shut out someone who holds an API key.** An administrator who resets because they suspect misuse must also revoke the keys, which are listed in the same section of Settings. That is why the form says that they keep working.
- **The current password no longer protects much inside Home Assistant,** since the reset is beside the change form. The change form stays because AUTH-5 describes both, and so that the audit log separates an ordinary change from a reset.
- **Easier:** recovering from a lost password in the app, with no shell and no new permission.
- **Harder:** a third password route, whose refusal of sessions and API keys must keep its tests.
- **Documentation:** the app release that includes the reset replaces the paragraph in its `DOCS.md` that says a lost own-port password cannot be reset ([Boardtape/home-assistant-app#15](https://github.com/Boardtape/home-assistant-app/pull/15)).
- **Revisit** if Home Assistant serves apps from an origin of their own, if Boardtape gains a way to ask for Home Assistant's sign-in again, which creating an API key should then use too, or in Phase 2, whose users are not all administrators.
