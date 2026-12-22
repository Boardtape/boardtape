# Downloading a missing working copy again by itself

- **Status:** proposed (2026-12-22)
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) HA-4, REC-6 and OPS-4, for issue [#399](https://github.com/Boardtape/boardtape/issues/399).
- **Decided by:** the product owner chose this route, route B, on [#399](https://github.com/Boardtape/boardtape/issues/399#issuecomment-7950550279) on 2026-12-22, after the [results on the development VM](https://github.com/Boardtape/home-assistant-app/pull/2#issuecomment-7936687241). This note says how it is built.

A design note, not an ADR: it settles how one feature is built, and the one decision in it that a user can observe, that Boardtape downloads by itself, is the product owner's, already made.

## The problem

A performance's working copy is the source audio as downloaded, in `work/media/recording-<id>/` (REC-6). Every republish renders from it. The Home Assistant app's backup leaves out `work/*`, so after a restore the database and the library are back and the working copies are not. The next change to a restored set republishes it, the render finds no working copy and fails with `pipeline.working_copy_missing`, and the set needs attention until the user chooses **Download again**. HA-4 says a restore needs no further repair; OPS-4 says the same of a restored data directory with the library in place, where an operator may also have left the work directory out.

## What Boardtape does

When a republish is about to run plan, render and publish for a performance whose working copy is not in place, and whose recording can be downloaded again, it runs download and probe first: the steps **Download again** queues. The download fetches the recording from its source, the probe reads its length, and the plan, render and publish that follow are those the republish would have run.

*Can be downloaded again* is what the performance page already shows as `source_audio.downloadable`: the recording was downloaded (not imported from a folder), and its source instance still exists. *Not in place* is `source_audio.kept` being false: no working copy is recorded, or its file is not there. Both come from one function, now in `boardtape.pipeline.working_copy`, so the page, **Download again** and the republish agree.

### Where the choice is made

A republish is queued in one of two places, and both choose the steps the same way (`republish.steps_for`):

- `request_republish`, when the performance's chain has ended: it queues the steps at once;
- the `pipeline.republish` job, which waits behind a chain that is still running: it queues them when it runs, so it looks at the working copy only once that chain has finished.

In every other case `request_republish` queues nothing new (a plan that has not started yet reads the change; a cancel holds), or retries a failed plan, and those behave as before.

## When it downloads, and when it does not

Only when a republish needs the working copy, one performance at a time. Nothing looks at the working copies at start, after a restore or on the library's scheduled check, so a restore never starts a download, let alone one for every set. A set that nobody changes is never downloaded again; its files stay in the library as they are.

What republishes a performance, and so may now download it: an edit to its performer, title or date; an uploaded or removed artwork; a tracklist imported, chosen or edited; and a change of the library's layout that renames an audio file that has a CUE sheet ([relayout](../../packages/server/src/boardtape/pipeline/relayout.py)). The last is the only one that can republish many sets at once. Each then downloads in turn, as an ordinary job, within its source instance's rate limit (ADR-0011): for YouTube, 20 requests a minute and one download at a time.

It does not download by itself:

- **for Republish on the performance's page** (`POST /performances/{id}/republish`, the repair of REC-3). That route still refuses with `performance.source_audio_gone` and offers **Download again**, as REC-6 says. See the next section.
- **for a working copy that is there but changed**, whose hash is no longer the one recorded. The republish runs plan, render and publish, and the render refuses the file (`pipeline.working_copy_missing`), as before (PUB-11). **Download again** replaces it. Telling a changed file from a whole one means reading all of it, which a request to republish should not do, and a working copy changed on disk is not what a restore leaves.
- **for a recording that cannot be downloaded again**: one imported from a folder, or one whose source instance was deleted. The render fails as before, with the hint #394 gave it: Download again, or add the recording again, or import the file.
- **for a retry in Activity** of a failed plan, render or publish. A retry runs the step it is given (ACT-6).

## REC-6

REC-6 says: "A republish whose source audio is gone (the working copy was cleaned up and the library file is missing) says so, and offers to download again when the source item is known."

- **After a restore** the library file is there, so the case is not REC-6's, and REC-6 says nothing against downloading.
- **REC-6's own case**, both gone, is met as it stands. The repair that a check's finding leads to is Republish on the performance's page, and that route is unchanged: it says so, and offers **Download again**. An edit that republishes a set in that state now downloads it rather than failing at the render; the download says so in Activity (below), and a source that cannot be reached ends where REC-6 wants it, saying so and offering **Download again**.

So this note finds no conflict with REC-6, and raises no change request. The product owner agreed on 2026-12-22 ([comment](https://github.com/Boardtape/boardtape/pull/414#issuecomment-7957058237)); see [The product owner's answers](#the-product-owners-answers).

## What the user sees

- **Activity** shows the download and the probe as ordinary jobs, before plan, render and publish. A download that replaces a missing working copy says so in its progress message, "Downloading the recording again: the earlier download is gone.", and in its log. The same message appears when the user chooses **Download again**. A `pipeline.republish` job that queues a download says so in its own message.
- **The performance** goes through *queued*, *downloading* and *processing* to *published*, as a new one does (PIPE-1).
- **A source that has gone** (the video was removed or made private), or a download that fails for any other reason, fails the download job, and the set needs attention, naming the download step, with the source's error. The plan, render and publish behind it wait. **Download again** replaces them (#395) once the source is back, and an import from a folder recovers it when it is not.

## A source that changed since the first download

The download replaces the working copy and the recording's metadata, as **Download again** always has:

- **Another format.** The working copy is named for the file the source gives (`audio.<ext>`), and an older one with another extension is removed (`media._store`). The render always copies the working copy and writes the chapters and tags into the copy.
- **Another length.** The probe records the new length, and the plan plans the active tracklist's chapters against it, as every plan does. A track that now starts after the end is skipped in the CUE sheet with its reason (`beyond end`), and the audio has the chapters that still fit (SET-8). Nothing fails for it.
- **Other metadata.** The new metadata is stored (ADR-0012). A title, performer or date that is already set, by the operator or by an earlier fetch, is kept (`ingest.apply_metadata`), so the change that started the republish is not undone.
- **Other chapters or description.** Their tracklists are read again (SET-3), and stored only when they differ from the ones already stored. A tracklist the operator chose stays active.
- **A different file.** The new working copy's hash replaces the old one, and the publish rewrites each library file whose content changed (PUB-2), as any republish does.

## Requests to a source that the user did not start

The download goes to the source instance the user added the recording through, for the item they added, and is paced by that instance's rate limit. It follows a change the user made to that set. It sends nothing new: the request is the one the first download made. No new service is contacted (ADR-0028's hosts are unchanged), and no new data is stored. So it is not a new service or a change to what is sent under the [escalation rule](../process.md#escalation); the change a user can observe is the one the product owner decided on #399. The product owner confirmed on 2026-12-22 that that decision covers these downloads, and that a design note is enough ([comment](https://github.com/Boardtape/boardtape/pull/414#issuecomment-7957058237)).

## The product owner's answers

The pull request for #399 ([#414](https://github.com/Boardtape/boardtape/pull/414)) asked four questions. The product owner answered them on 2026-12-22 ([comment](https://github.com/Boardtape/boardtape/pull/414#issuecomment-7957058237)), each as recommended:

1. **REC-6.** "Agreed: downloading again by itself does not conflict with REC-6. REC-6's case is a working copy cleaned up *and* a library file missing; after a restore the library file is there. No change request."
2. **Republish on the performance's page**, after a library check found a file missing: "leave it as it is for 0.1.0. It asks first and offers **Download again**, as REC-6 says. If we want it to download by itself later, that is a change request against REC-6 after 0.1.0, not part of this pull request."
3. **A change of the library's layout** that republishes many sets after a restore: "keep it as built. It is a change the user made, and the downloads go one at a time per source instance within its rate limit, which is better than every such set needing attention. If it turns out to surprise people, warning about it at the layout change is a later issue."
4. **The escalation rule.** "Yes: my decision on #399 ([comment](https://github.com/Boardtape/boardtape/issues/399#issuecomment-7950550279)) covers these downloads. They go to the instance and item the user added, after a change the user made, and send nothing new. A design note is enough, no ADR."

## Tests

In `packages/server/tests/test_reconcile.py`, with the SDK's `FakeSource` and no network:

- `test_a_set_restored_without_its_working_copy_is_downloaded_again_when_it_is_republished`: two sets published, `work/` emptied as a restore leaves it, one edited; it is downloaded, probed and published with no user action, and the other is not downloaded.
- `test_a_restored_set_whose_source_has_gone_needs_attention_until_it_is_downloaded_again`: the same, with the source item unavailable; the download fails, the set needs attention, and **Download again** recovers it once the item is back.
- `test_a_recording_whose_source_is_gone_cannot_be_downloaded_again` also edits the set, and checks that the render fails as before and nothing is downloaded.

Release check 8 runs the same on Home Assistant OS.
