# ADR-0031: A subscription remembers the items it has seen

- **Status:** accepted (2026-12-25). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)): it changes what is stored, and which items a subscription adds.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) SUB-2, SUB-3 and PD-7. No requirement changes.
- **Builds on:** [ADR-0012](0012-source-plugin-interface.md), which gave `discover` its cursor. It supersedes nothing: the cursor stays in the SDK, as a hint.
- **Deadline:** before `0.1.0rc3`, which is to carry the fix for [#504](https://github.com/Boardtape/boardtape/issues/504).
- **Informed by:** the code at `cecee56`, and measurements on 2026-12-25 ([Evidence](#evidence)).

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact.

## Context

A subscription stores one cursor, the id of an item, and takes it to mean that everything from there on in the listing has been dealt with. A check reads the listing from the top, stops at that item, and queues what is above it. This holds only for a listing that is strictly newest first and whose cursor item never goes away.

[#504](https://github.com/Boardtape/boardtape/issues/504) reproduces four cases where it does not hold, with a subscription set to *new items only*:

1. The cursor's item is deleted, made private or removed. The next check never meets it and queues the whole listing.
2. A playlist adds new items at the bottom. Every check stops at the top, and nothing new is ever found.
3. A channel's address without a tab lists videos, then live streams, then shorts. The cursor is the newest video, so new streams and shorts are never reached.
4. A live or upcoming item is listed below older items. The cursor is kept below it, and the second check queues the older items above it.

Cases 1 and 4 break PD-7: subscribing must not queue a whole history by accident. Cases 2 and 3 break SUB-3, and show nothing: the checks succeed.

## Evidence

Measured on 2026-12-25 with yt-dlp 2026.12.12, the version in `uv.lock`, cookie-free, on one large public channel's address without a tab. Listing only, with `--flat-playlist --lazy-playlist`; nothing was downloaded. One run each, side by side, so the times are rough.

| Items asked for | Items listed | Requests | Time |
|---|---|---|---|
| the first 100 (`--playlist-items 1:100`) | 294: 97 videos, 98 live, 99 shorts | 11 | 3 s |
| the first 300 | 876: 290 videos, 291 live, 295 shorts | 29 | 6 s |
| the first 1,000 | 2,343 | 77 | 16 s |

- **`--playlist-items` applies to each tab of a channel separately,** so one run can read the top of every tab.
- **A request brings about 30 items of a channel.** Reading a large channel whole costs tens of requests, too many for every check of an hourly subscription. A playlist's cost was not measured.

## Options

**A. Guard the cursor.** If a check never meets the cursor's item, it queues nothing and stores a new cursor.

- *Buys:* a small fix for case 1, with nothing new to store.
- *Costs:* cases 2, 3 and 4 stay. In case 1, items that are really new are lost without a word.

**B. A cursor for each tab.** The YouTube source lists each tab as a listing of its own.

- *Buys:* case 3.
- *Costs:* cases 1, 2 and 4 stay, and the core learns about YouTube's tabs.

**C. Compare dates.** Queue what was published after the subscription was made.

- *Costs:* a flat listing does not reliably give dates, and asking for each item's is a request each. A recording added to a playlist today may have been published years ago.

**D. Remember the items, and read the whole listing at every check.**

- *Buys:* all four cases, with one simple rule.
- *Costs:* the last row of the table, or more, at every check of a large channel.

**E. Remember the items, read deep once and then only the top of each tab.**

- *Buys:* all four cases, at about 11 requests a check for a channel with three tabs.
- *Costs:* a table, and a limit: if more than 100 items are added to one tab between two checks, those past the first 100 are missed.

## Decision

Accepted on 2026-12-25 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #519](https://github.com/Boardtape/boardtape/issues/519#issuecomment-8076727241):

> **Decision (2026-12-25): ADR-0031 accepted, with one added condition.** I decide this as product owner and engineering lead.
>
> I accept:
>
> 1. The table of item ids each subscription has seen (decisions 1 to 5), and the schema revision it needs before `0.1.0rc3`.
> 2. How deep a check reads (decision 6), and the larger number of requests to YouTube that comes with it. I accept that more than 100 new items in one channel tab between two checks can be missed.
> 3. That existing subscriptions start again from now (decisions 10 and 11), and that recordings they already missed are not added by themselves. The `0.1.0rc3` notes must say this plainly, and say how to add them.
>
> **Condition:** before `0.1.0rc3`, the requests and time for one check of a long playlist are measured and recorded on #504. If the figures look too high for an hourly check, bring the playlist depth in decision 6 back to me before the release.
>
> The rest of the ADR is accepted as recommended.

**E,** with that condition. The decisions below are the decision.

### What is stored

1. **A new table holds the ids of the items each subscription has seen:** the subscription and the item's id at its source, unique together. It holds no title, address or date. The rows go when the subscription is deleted.
2. **An item is seen** once a check has queued it, found it in the library, left it out by the title filter, or left it out as older than the backfill reaches. **A live or upcoming item is not:** a later check adds it once it has ended (ING-5), as today.
3. **The ids are recorded last,** in the transaction that ends the check today. A check that dies part-way is run again, and `add_item` finds what it had already added.

### What a check does

4. **A check decides on every item it reads,** and never stops at a known one. It skips the items already seen, wherever they are in the listing, and decides on the rest as today.
5. **The first check applies the backfill** (SUB-2) as today, to at most the first 5,000 items. It records as seen every item it read, those past the 5,000 included, except live and upcoming ones.
6. **How deep a check reads:**
   - a playlist: its first 5,000 items, at every check, because new ones may be at the bottom;
   - a channel: the first 5,000 items of each tab at the first check, and the first 100 of each tab at later ones.

   A later check never reads deeper than the first one did, so an old item cannot come up as new, except where items are removed from a listing longer than the limit.
7. **An item removed for good from the library is not added again** by the subscription that saw it.

### The SDK

8. **No signature changes.** `discover` keeps `cursor`, and the core still passes the last one, as a hint that this is a later check. A source may use it to list only newer items, or ignore it, which the contract already allows (`honours_cursor`).
9. **The YouTube source stops ending its list at the cursor.** It uses the cursor only to choose the depth in decision 6. `discover`'s documentation says that newest first is preferred, and that the core no longer depends on it.

### Subscriptions made before this version

10. **The first check after the upgrade builds the list of seen items.** It reads as deep as a first check. If it meets the old cursor, it queues what is above it, as the old version would have. If it does not, it queues nothing. Either way everything it read is then seen, except live and upcoming items.
11. **Items that the old version missed are not added by themselves,** because they cannot be told from items that were there before the subscription. The release notes say so, and that Ingest adds them by their address.

### The checks

12. **Tests reproduce the four cases of #504,** the upgrade with the old cursor present and gone, and a check killed before it records. They use the stand-in source, on SQLite and PostgreSQL. The YouTube source's tests check the depth it asks yt-dlp for. None uses the network.

## Consequences

- **A user** gets what *new items only* says, from any playlist or channel address. Existing subscriptions need nothing done, but may have missed items to add by hand.
- **The condition on a long playlist** is met before `0.1.0rc3`: the requests and the time of one check are measured and recorded on [#504](https://github.com/Boardtape/boardtape/issues/504). If they look too high for an hourly check, the playlist depth in decision 6 goes back to the product owner.
- **YouTube sees more requests.** A check that found nothing new used to stop at the first item. It now reads up to 100 items a tab for a channel, and a playlist whole. A long playlist checked every hour is the worst case.
- **A schema revision,** `0013`, the first since `0001`: the alpha releases used `0002` to `0012`, and those numbers are never used again ([CONTRIBUTING.md](../../CONTRIBUTING.md)). It adds a table and changes no data. SQLite copies its database first and migrates at startup; on PostgreSQL the operator runs `boardtape migrate` ([Upgrades](../database.md)). The `0.1.0rc3` notes say so: `0.1.0rc2`'s said that there was nothing to do. Going back to `0.1.0rc2` needs that copy.
- **Size:** at most a row for each item listed, so some thousands for a large channel.
- **Not covered:** a playlist of more than 5,000 items that adds new ones at the bottom, and more than 100 new items in one tab between two checks, as after a long pause on a very busy channel.
- **Worth revisiting** if YouTube starts refusing checks for their number of requests, if yt-dlp stops applying `--playlist-items` to each tab, or if a source with a reliable feed of changes arrives.
