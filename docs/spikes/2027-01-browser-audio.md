<!--
SPDX-FileCopyrightText: 2027 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Spike: how a recording's audio can reach the browser, to mark times while listening

- **Date:** 2027-01-01
- **Issue:** [#648](https://github.com/Boardtape/boardtape/issues/648), work package 0.2 of [the redesign](2026-12-ux-redesign.md#the-cut-for-010)
- **Informs:** part 11 of the redesign's cut, "Mark the times while you listen", and a change request on [PRD-0001](../prd/0001-phase1-v0.1.md) ([draft below](#draft-change-request))
- **Tested against:** Boardtape `0.1.0rc4` and `main` at `b9d64a5`, each with a trial route; Home Assistant Core 2026.12.2 and Supervisor 2026.12.4 on the [development VM](../development/home-assistant-dev-vm.md)
- **Trial code:** the branch [`spike/browser-audio-trial`](https://github.com/Boardtape/boardtape/tree/spike/browser-audio-trial), which is never merged

This report changes no product, no PRD and no ADR, and decides nothing. Its draft change request was opened at the product owner's request once the report was written: [#667](https://github.com/Boardtape/boardtape/issues/667). It is not decided.

## Answer

**No blocker was found.** An ordinary `<audio>` element can play the working copy from one new route. It works standalone and through Home Assistant, and needs no new dependency and no change to the Content Security Policy.

The recommendation is that **the server never sends more than 2 MiB in one answer**, however much the browser asks for. Every browser tried simply asks for the next piece. Each piece is authorized again, so signing out takes effect within one piece, and Home Assistant never has a long answer to carry.

| Question | Answer |
|---|---|
| [1. Which audio?](#1-which-audio) | The working copy. It is there before anything is published, for downloads and imports alike. |
| [2. Which route, and who?](#2-which-route-and-who-may-use-it) | `GET /api/v1/performances/{id}/audio`, for whoever may read the performance. |
| [3. Does seeking work?](#3-does-seeking-work) | Yes. Chrome and Firefox play from the exact time shown, in files of one to three hours. WebKit lands correctly too, with one oddity to check by ear in Safari. |
| [4. Through Home Assistant?](#4-does-it-work-through-home-assistant) | Yes, in Chromium on the VM, past the five-minute `window.stop()`. Firefox stops there in a stand-in, and reloading the element resumes it. |
| [5. What does it cost?](#5-what-does-it-cost) | 1 MiB of memory for one listener. No measurable effect on a running job. |
| [6. What does security need?](#6-what-does-security-need) | Nothing weakened. `private, no-store`, and no path or file name in the answer. |

Two things must come first: the product owner's decision on a [change request](#draft-change-request), because PRD-0001 excludes playback in the browser, and [an ADR](#is-an-adr-needed).

## Method

- **Synthetic audio.** AAC in `.m4a`: 1 hour and 2 hours at 128 kbit/s (58 and 116 MB), 3 hours at 256 kbit/s (347 MB), and 3 hours at 128 kbit/s with the file's index at the end (175 MB). It is noise in which every second is different and is computed from its number, so a short capture says exactly where in the file it came from.
- **A test page** with an `<audio>` element. It captured what the element played and compared it with the time the element showed. Nobody listened: the sound was muted after the capture.
- **Browsers, on macOS 27.2 on Apple silicon:** Google Chrome 159, and Playwright's Chromium 161, Firefox 162 and WebKit 27.2. WebKit stands in for Safari; it is not Safari.
- **Home Assistant.** A trial app under its own name on the development VM, opened in the Claude desktop app's built-in browser (Chromium 156). For Firefox and WebKit, a local stand-in for the proxies of Core and the Supervisor, written from their source.
- **Cost.** The `0.1.0rc4` image with the trial route, in Docker on the Mac (arm64 Linux, without the PO-token sidecar).

The Mac was busy with other work, so read the timings as upper bounds. The trial app and everything else the spike started has been removed.

## 1. Which audio?

**The working copy** that REC-6 keeps, `media/recording-<id>/audio.m4a` in the work directory.

| | Working copy | Published `.m4a` |
|---|---|---|
| Before the first publish | There | Not there |
| While a library's share is offline | There | Not there |
| Changes | Never, once stored | Rewritten by a republish |
| Chapter times refer to | This file | A file made from it |

- **An imported recording** has a working copy too: the import copies the file unchanged. Its index may be at the end, where a download's is always at the start. Both play: with the index at the end, the 3-hour file was ready in 145 ms (Chrome), 177 ms (Firefox) and 510 ms (WebKit).
- **A missing working copy** gives `404`. The performance already says whether its audio is kept, can be downloaded again or neither (`source_audio`), so the page knows before it offers to play. It should then offer **Download again**, or say that the file must be imported again. Falling back to the published file is not recommended: it adds a second case for a rare state that already has a remedy.

## 2. Which route, and who may use it?

`GET /api/v1/performances/{id}/audio`, with the check the artwork route uses today: `performances.read` on that performance (AUTH-6).

- **A Boardtape session** works as is: the element sends the cookie. Without a session the trial route answered `401`.
- **Home Assistant's sign-in** works as is: each request through Ingress carries the identity that [ADR-0023](../adr/0023-serving-inside-home-assistant.md) decision 13 uses. The trial app played with no sign-in of its own.
- **An API key** with that permission could fetch the audio as well. No route offers this today, so the ADR should say whether it is wanted.

The route holds no database connection while it sends.

**One trap for whoever builds it.** When a listener goes away, uvicorn drops what is sent without an error. The first trial route therefore read whole files for nobody. The route must watch for the disconnect, as Starlette's `FileResponse` does.

## 3. Does seeking work?

**Yes.** The element needs only `206` answers to range requests.

### How close a seek lands

Seeks across files of 1, 2 and 3 hours, to the start, the end, points between, and nudges of 1 and 5 seconds while playing:

| | Time shown against time asked | Sound against time shown |
|---|---|---|
| **Chrome, Chromium** | The same | Starts within 1 ms. While playing, the clock is within 3 ms of the sound. |
| **Firefox** | The same | Starts within 1 ms. While playing, the clock is about 20 ms behind, at most about 55 ms. |
| **WebKit** | The same; within 9 ms for a nudge | See below. Once settled, the clock is 90 to 97 ms behind the sound, at every position. |

At the very start of a file the sound is about 9 ms off in Chrome and Firefox. There is no drift: the third hour is as exact as the first minute. A seek took from 1 to about 470 ms.

These errors are far smaller than the one-second nudges the redesign proposes. How quickly a person reacts will matter more, and was not measured.

**WebKit keeps playing the old place for a moment.** After a seek, the capture still held sound from the old position for about 0.4 to 1.2 s, and in about a third of 49 seeks for all of the 1.5 s captured. Those say nothing about where the seek landed; the others landed correctly. The cause may be the capture itself, which goes through Web Audio. The product would play the element directly. **Listen for this in Safari before the work package is called done.**

### What each browser asks for

Playing 15 s, a seek to the middle, then 9 s more, in the 347 MB file:

| | Whole answers | 2 MiB at most |
|---|---|---|
| **Chrome** | 3 requests, 13.6 MB; one stays open while playing | 4 requests, 8.4 MB |
| **Firefox** | 2 requests, 13.6 MB; one stays open while playing | 5 requests, 10.5 MB |
| **WebKit** | 5 requests, 77 MB | 33 requests, 65 MB |

- All three carried on by themselves when an answer was shorter than they asked for.
- Chrome and Firefox mostly read two to three minutes ahead, and Firefox up to six. WebKit reads about 15 minutes ahead.
- None sent `If-Range`, so none would notice a file replaced during playback. A working copy changes only when it is downloaded again. Putting its hash in the address would close the gap.

## 4. Does it work through Home Assistant?

**Yes.** On the VM, signed in through Home Assistant, Chromium loaded the 3-hour file in 193 ms. Four seeks took 81 to 126 ms and landed within 1 ms of the time shown.

### Ingress in front of a long answer

Core and the Supervisor pass an answer of up to about 4 MB (4,194,000 bytes) whole, and stream a longer one. On the VM, pieces of 2 MiB kept their `Content-Length` and `Content-Range`. Longer answers arrived as `206` with chunked encoding. Both played, and one long answer stayed open for more than five minutes. Neither proxy compresses audio or removes `Range`.

### `window.stop()` after five minutes hidden

On the VM, two tabs played at double speed, one with pieces and one with whole answers. They were made to count as hidden by overriding the page's visibility, because the built-in browser does not report a background tab as hidden. The five minutes and the call to `window.stop()` were Home Assistant's own.

| | Pieces | Whole answers |
|---|---|---|
| **Chromium, on the VM** | Played on, and asked for the next piece | Its open answer ended; it asked again at once and played on |
| **Chrome, WebKit, in the stand-in** | Played on | Played on |
| **Firefox, in the stand-in** | Error 1; played what it had, then stopped | The same |

In every case `load()`, setting the position and `play()` resumed at the same place. The page needs this for any error, and must not trust `paused`, which stayed `false` in the stopped Firefox.

### Signing out while audio plays

**Of Boardtape.** With whole answers, the one already open kept delivering after the sign-out: 8.8 MB in Chrome and 10.3 MB in Firefox in half a minute of fast playback, and it was still open at the end. With pieces, Chrome and WebKit received nothing more, and Firefox only the 0.4 MB left of one piece. The next request is refused. What the browser has already read stays playable, up to about 15 minutes in WebKit, so the page should also stop the audio when it learns of the sign-out.

**Of Home Assistant.** This was not run, because the sign-in on the VM is the product owner's. From the [Ingress spike](2026-12-home-assistant-ingress.md#identity-and-signing-out) and the Supervisor's source:

- The Supervisor checks its session only when a request starts. A whole answer could go on after HA-8's 15 minutes. A piece cannot.
- Each request also **extends** that session by 15 minutes. A piece lasts 66 s at 256 kbit/s and 131 s at 128 kbit/s, so a tab left playing keeps the session alive until the audio ends. HA-8 counts its 15 minutes from the last request, so this keeps to its wording but not to its purpose. ADR-0023 decision 21 avoids the same effect for live updates: a hidden tab does not reconnect. The same rule fits here: **pause the audio when the tab has been hidden for five minutes.**

## 5. What does it cost?

| | Server memory | Read from disk |
|---|---|---|
| Idle | 131 MiB | |
| One listener, 20 s, pieces | 132 MiB | 23.4 MB |
| One listener, 20 s, whole answers | 132 MiB, peak 152 MiB | 38.9 MB |
| Four clients reading as fast as they can, pieces | peak 134 MiB | 53 MB/s |
| The same, whole answers | peak 136 MiB | 78 MB/s |

PERF-4 allows 300 MiB when idle. This container had no PO-token sidecar, which PERF-4 counts inside Home Assistant.

**A running job.** Importing a 3-hour file took this long:

| | Runs (s) | Mean |
|---|---|---|
| Nothing else | 9.6, 8.6, 7.7 | 8.6 s |
| One listener | 8.4, 8.8, 7.4 | 8.2 s |
| Four clients as fast as they can | 21.0, 17.6, 20.3 | 19.6 s |

One listener made no measurable difference, and playback never fell behind. Three more runs with a listener, later and with the Mac busier, took 8.6, 9.1 and 11.2 s. Four clients at full speed are far more than marking times causes.

On the VM, the memory of Core (585 and 587 MB) and the Supervisor (143 and 142 MB) was the same before the two tabs played and while they did.

## 6. What does security need?

- **Content Security Policy:** no change. `default-src 'self'` covers audio from Boardtape's own address, and no browser reported a violation from playing it. A `blob:` address would need a change, and is not needed.
- **Caching:** `Cache-Control: private, no-store`. All three engines play and seek with it, and no copy of the recording is left in the browser's cache on a shared computer.
- **No path or file name:** the address holds only the performance's ID. The answer has no `Content-Disposition`, and an error names no path. Checked in the headers, standalone and on the VM.
- **Type:** always `audio/mp4`, with the `nosniff` header every response has.
- **Pages of another service.** A page on another site cannot use the session cookie (`SameSite=Lax`). One on the same host but another port could play the audio, though not read it, as it can show artwork today. `Cross-Origin-Resource-Policy: same-origin` would stop that. It was not tried.
- **Inside Home Assistant,** the limit that [SECURITY.md](../../SECURITY.md) states applies to the audio too: every installed app shares Home Assistant's address.

`SECURITY.md` would need a line that a signed-in person can play a recording's audio.

## Recommendation

Build part 11 with the following:

1. A route that answers range requests from the working copy, with at most 2 MiB in each `206`, authorized every time. It stops reading when the listener goes away, and holds no database connection.
2. `private, no-store`; no file name; no change to the security policy.
3. A plain `<audio>` element behind the player bar that the redesign describes: play, pause, position, and back and forward 5 seconds.
4. On an error, reload the element at the same position once. If that fails, ask whether the person is still signed in, and say so if not.
5. Stop the audio on signing out, and pause it after five minutes hidden.
6. When the working copy is missing, offer **Download again**, or say to import the file again.

Alternatives considered:

| Alternative | Why not |
|---|---|
| Whole answers, as Starlette's `FileResponse` sends them | It plays as well. But an answer goes on after signing out, and holds one of the server's 200 connections for as long as the audio plays. |
| Fetching the audio in the page's own code | Needs a `blob:` exception in the security policy and a player of our own, for no gain. |
| HLS, or a smaller copy made for listening | More work for the server and more files to keep. The working copy already plays. |
| A signed address that needs no sign-in | A link that gives access to whoever holds it. Both kinds of sign-in already work. |
| The published file | See [question 1](#1-which-audio). |

Size: the route is **S**. Part 11 as a whole stays **L**, as the redesign estimates; most of it is the screen.

## Is an ADR needed?

**Yes.** The route sends a recording's audio to browsers and API clients for the first time. Under the [escalation rule](../process.md#escalation), the product owner approves it as well as the engineering lead, because it changes what users and API clients can observe and what data is sent.

It should decide: the working copy as the source, the 2 MiB limit, whether API keys may use the route, the caching rule, the hash in the address, `Cross-Origin-Resource-Policy`, and what the page does on an error, on signing out and when hidden. [ADR-0003](../adr/0003-users-libraries-authz.md) says "Playback stays in the media players"; the new ADR should say that listening while marking times is the one exception. No accepted ADR has to be superseded.

The ADR can be written at once. It can be accepted only after the change request.

## Draft change request

For the *Requirement change request* form. Opened as [#667](https://github.com/Boardtape/boardtape/issues/667), which is what the product owner decides on.

**Title:** Change request: play a recording's audio in the browser, to mark when each track starts

**Requirement:** PRD-0001 section 3 (non-goals), a new SET-9, SET-6, and the lines that repeat the non-goal

**What was found:** Part 11 of the redesign's cut, "Mark the times while you listen", is in `0.1.0` by [the decision of 2027-01-01](https://github.com/Boardtape/boardtape/issues/393#issuecomment-8293960054). PRD-0001 excludes what it needs: "Playback, streaming or waveforms in the browser. The chapter editor therefore has no audio preview." The redesign report did not mention this line. [The spike](https://github.com/Boardtape/boardtape/blob/main/docs/spikes/2027-01-browser-audio.md) found no technical blocker: seeks are exact enough, it works through Home Assistant, and one listener costs about 1 MiB of memory.

**Proposed change:**

1. Section 3, the non-goal becomes:

   > Playback, streaming or waveforms in the browser, except listening to a recording while marking when its tracks start (SET-9). There is no general player and no waveform.

2. A new requirement:

   > **SET-9 (Must).** An operator can mark when each track starts while listening to the recording in the chapter editor. They can play, pause, see the position, move to any position, and go back or forward 5 seconds. One action on a row sets its start to the position being played, and the start can then be moved by 1 or 5 seconds. The editor says how many rows have no start yet, and marking can be left and resumed. Nothing plays until the operator asks. When the source audio is missing, the editor says so and offers to download it again, or says to import the file again. Only a person who may see the performance can hear it, and signing out ends that as it ends their access to everything else (HA-8 inside Home Assistant).

3. SET-6, the last sentence becomes: "This is the preview the operator checks before saving."
4. Lines that repeat the non-goal:
   - Section 1: "Playback stays in the media server, apart from listening while marking times (SET-9)."
   - Section 4, Phase 2: "in-browser streaming and waveforms" becomes "in-browser streaming beyond SET-9, and waveforms".
   - Section 12's non-goal on playback through Home Assistant gets the same exception.
   - The risk "No audio preview in the chapter editor." is removed or reworded.

A user would notice: a tracklist without times can become chapters without leaving Boardtape or typing a timecode.

**Effect on work already done or planned:** a new ADR, which the product owner also approves; a new route and its tests; the chapters flow (work package 6.1 of the redesign); a row in the [requirement list](https://github.com/Boardtape/boardtape/blob/main/docs/requirement-checks.md); a line in `SECURITY.md`. Release checks need one more: mark times by ear in Safari, on a phone, and inside Home Assistant. No new dependency, no new outside service, and no change to stored data.

**To decide with it:** whether SET-9 is a **Must**. As a **Should**, a problem found in Safari would not hold up `0.1.0`.

## Not checked

- **By ear.** Nobody listened. This matters most in Safari, for the old sound after a seek.
- **Safari itself, and any phone or tablet.** UI-4 names both. Xcode is not installed on the Mac, so there was no iOS Simulator. Nor were Android or the Home Assistant Companion apps tried.
- **The older of the two major versions** that UI-4 supports, for Firefox and WebKit.
- **Firefox and WebKit through the real Home Assistant.** Only the stand-in.
- **A tab that is really hidden,** which a browser may also slow down or freeze.
- **Signing out of Home Assistant** while audio plays.
- **HTTPS,** and a reverse proxy other than Home Assistant's.
- **A Raspberry Pi 5,** other slow storage, and PostgreSQL.
- **A server restart or a replaced file** during playback, and the page for a missing working copy.
- **An imported `.m4a` whose audio is not AAC.** A browser may refuse it.
- **People.** How exactly someone marks a start while listening.
