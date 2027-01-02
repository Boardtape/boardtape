<!--
SPDX-FileCopyrightText: 2027 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# ADR-0034: How a recording's audio reaches the browser

- **Status:** accepted (2027-01-01). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)): the server would send a recording's audio to browsers and API clients for the first time, which changes what data is sent and what users and API clients can observe.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) SET-9 (revision 36, from [#667](https://github.com/Boardtape/boardtape/issues/667)), with AUTH-6, AUTH-7, HA-8, REC-6, SEC-1, UI-4 and PERF-4, for issue [#669](https://github.com/Boardtape/boardtape/issues/669). Work package 8.15 builds it.
- **Informed by:** the [spike on audio in the browser](../spikes/2027-01-browser-audio.md) ([#648](https://github.com/Boardtape/boardtape/issues/648)).
- **Supersedes:** in part, [ADR-0003](0003-users-libraries-authz.md): its sentence "Playback stays in the media players" gets one exception, listening while marking times. The rest of ADR-0003 stands.
- **Deadline:** accepted before work package 8.15 starts.

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact.

## Context

SET-9 lets an operator mark when each track starts while listening to the recording in the chapter editor. Boardtape has no way to do that today: no route sends audio, and ADR-0003 leaves playback to the media players.

The spike found no technical blocker. An `<audio>` element plays the recording exactly enough from one new route, standalone and through Home Assistant. What is left to decide is the contract of that route and how the page behaves. These facts bound the choice:

- **The working copy** (REC-6) is there before the first publish, for downloads and imports alike, and is the file that chapter times refer to. It changes only when it is downloaded again. It can be missing, for example after a restore.
- **An answer that is under way is not checked again.** In the spike, a long answer went on after its listener had signed out of Boardtape. Home Assistant's Supervisor, too, checks its session only when a request starts.
- **Every request through Home Assistant extends its session by 15 minutes.** A tab left playing would keep a signed-out person's access alive until the recording ends. HA-8 counts from the last request, so this fits its wording, but not its purpose.
- **An API key acts as its user for API requests** (AUTH-7, a Must).
- **uvicorn drops what is sent to a listener who has left, without an error.** A route that does not watch for this reads the rest of the file for nobody.

## Options

### How the audio is sent

- **A. The published file.** Rejected first. It does not exist before the first publish, is out of reach when a library's share is, and is rewritten by a republish.
- **B. The working copy, as one long answer.** The least code: Starlette's `FileResponse` does it. But signing out does not stop an answer under way, and each listener holds one of the server's 200 connections while the audio plays.
- **C. The working copy, at most 2 MiB in each answer** (recommended). The browser asks for the next piece by itself. Every piece is authorized, and nothing is open between pieces. It costs a small response class of our own, and more requests.
- **D. HLS, or a smaller copy made for listening.** More jobs and files to keep, for audio that already plays.
- **E. A signed address that needs no sign-in.** Anyone who holds the link could listen. Both kinds of sign-in already work without it.

### Whether an API key may use the route

- **F. Yes** (recommended). It is what AUTH-7 says, with no special case. Its cost is that someone with a stolen key could also fetch the recordings. Such a key can already change and delete what its user can.
- **G. No, only a signed-in browser.** A stolen key reaches less. But AUTH-7 would need a change request first, and every other reading route would still accept the key.

### What a hidden page does

- **H. Plays on.** Nobody is surprised, but access can outlive a sign-out from Home Assistant by the length of the recording.
- **I. Pauses as soon as it is hidden.** The safest, but a glance at a tracklist in another tab would stop the audio.
- **J. Pauses after five minutes hidden** (recommended). Time enough to look something up, and a limit on how long a forgotten tab keeps a session alive. Five minutes is also when Home Assistant's own page suspends itself.

## Decision

Accepted on 2027-01-01 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #670](https://github.com/Boardtape/boardtape/issues/670#issuecomment-8295027300):

> Decision (2027-01-01): ADR-0034 accepted as recommended. I decide this as product owner and engineering lead.
>
> 1. An API key may fetch a recording's audio, as AUTH-7 says for every other API request.
> 2. The page pauses the audio after five minutes hidden, and plays on only when the operator asks.
> 3. I accept that a person who may listen can also save a copy of the audio.
>
> ADR-0003's "Playback stays in the media players" gets this one exception: listening while marking times.

Options C, F and J. The decisions below are the decision.

### The source

1. **The route sends the working copy, and nothing else.** It never falls back to the published file, and never converts the audio.
2. **When the working copy is missing, the route answers `404`** with an error code of its own. The page does not wait for that: the performance already says whether its audio is kept or can be downloaded again. When it is missing, the page offers **Download again** if the source item is known, and otherwise says to import the file again (SET-9).

### The route

3. **`GET /api/v1/performances/{id}/audio`.** It asks for `performances.read` on that performance, as the artwork route does. A Boardtape session, Home Assistant's sign-in and an API key may each use it. Without one of them it answers `401`.
4. **One answer carries at most 2 MiB** (2,097,152 bytes), however much was asked for, as `206` with the `Content-Range` it really holds. HTTP allows a server to send less than the range asked for ([RFC 9110, section 15.3.7](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.3.7)). The limit is fixed, not a setting.
5. **A request must ask for one byte range.** One with no range, or with several, is refused with `400` and sends no audio, so there is no way around the limit. A range past the end is refused with `416`.
6. **Every request is authorized afresh.** Nothing about an earlier piece counts.
7. **The route stops reading when the listener leaves.** It gives its database connection back before it sends the first byte, as an event stream holds none ([ADR-0021](0021-performance.md)).

### Caching, and what an answer reveals

8. **`Cache-Control: private, no-store`.** The browser's cache keeps no copy of the recording.
9. **The address carries a version:** the first 16 digits of the working copy's hash, in the query, given to the page with the performance. If the file has been replaced since, the route answers `404` with an error code of its own, so one playback never mixes two files. A request without a version gets the current file. The `ETag` is the full hash.
10. **`Cross-Origin-Resource-Policy: same-origin`** on every answer of this route. Without it, a page served from another port of the same host could play the audio of someone who is signed in.
11. **An answer reveals no path, file name or title:** not in a header, an error or the address. There is no `Content-Disposition`. The type is always `audio/mp4`.
12. **The Content Security Policy does not change.** The page uses a plain `<audio>` element with Boardtape's own address, never a `blob:` one.

### The page

13. **On an error, the page reads the performance again,** and then:
    - signed out (`401` or `403`): stops, and says so as the rest of the UI does;
    - audio missing: does what decision 2 says;
    - otherwise: loads the audio once more at the same position, with the current version, and goes on if it was playing. If that fails too, it stops, says that the audio cannot be played, and offers **Try again**.

    It listens for the element's `error` event, and does not rely on `paused`, which stayed `false` in Firefox after such an error.
14. **On signing out, the page stops the audio and empties the element,** so that what the browser had read ahead does not play on. It does the same when its live updates are refused because the person signed out somewhere else.
15. **After five minutes hidden, the page pauses the audio** and keeps the position. Shown again, it says why it paused, and plays on only when the operator asks.
16. **An error or a pause never loses a time** that was already marked.

### What the five-minute pause means for a listener

Someone who listens with **another tab in front** hears the audio for five minutes, and then it stops. They come back, press play and go on from the same place. Locking a phone, or switching to another app on it, counts as hidden too. Two windows side by side do not: both are visible.

Marking a time needs the page in front anyway, so the pause mostly meets people who look something up for longer, or who would use Boardtape to listen in the background. SET-9 does not promise the second.

## Consequences

- **A person who may listen can also save the audio,** with a browser's tools or an API key, piece by piece. Boardtape does not try to prevent that. Whoever can hear a recording can copy it.
- **What signing out ends.**
  - *Boardtape:* the next piece is refused. At most one piece is still on its way.
  - *Home Assistant, from another tab:* the hidden page pauses within five minutes. Home Assistant's session then ends 15 minutes after the last request, as HA-8 says.
- **ADR-0003's sentence has one exception, and only one.** There is no general player, queue or waveform. Any further playback in the browser needs a requirement of its own. Streaming stays in Phase 2.
- **Work package 8.15 builds this.** Its API tests cover the ranges, the limit, the refusals of decisions 3, 5 and 9, a missing file, signing out between two pieces, a listener who leaves, and that no answer names a path. Browser tests in three engines cover playing, moving, an error, and the pause.
- **`SECURITY.md` changes with the code.** It says who can hear a recording, that an API key can fetch it, and that this route adds `Cross-Origin-Resource-Policy`.
- **API clients** must ask for ranges and put the pieces together. The API's description says so.
- **Easier:** a sign-out takes effect quickly with no list of open streams to keep, and Home Assistant never carries a long answer.
- **Harder:** a response class of our own instead of Starlette's, and a page that must tell several kinds of error apart.

### Unproven until release check 9

Release check 9 of PRD-0001 (section 11.2) is marking times by ear in Safari, on a phone, and inside Home Assistant. Until it has passed, these are expectations:

- **Safari.** The spike used Playwright's WebKit. There, sound from the old position often went on for about a second after a seek, sometimes longer, perhaps only because of how it was measured.
- **A phone,** of either kind, and the Home Assistant Companion apps. A phone may pause the audio sooner than five minutes.
- **Signing out of Home Assistant while audio plays,** and that a paused element soon stops asking for more.
- **Decisions 5, 9, 10 and 13 to 16** were not built in the spike. 8.15's own tests are the first check of them.
- **An imported `.m4a` that holds something other than AAC.** A browser may refuse it. Decision 13 then says that the audio cannot be played; typing the times still works.

**If Safari has a problem that cannot be fixed in reasonable time, the product owner decides again** ([decision on #667](https://github.com/Boardtape/boardtape/issues/667#issuecomment-8294878723)).

**Revisit** also if a browser stops asking for the next piece after a short answer, if several people use one instance (Phase 2), or if Home Assistant changes how its app session is extended or ends.
