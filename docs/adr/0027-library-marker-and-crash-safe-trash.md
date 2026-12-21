# ADR-0027: The library marker and a crash-safe trash in the storage contract

- **Status:** accepted (2026-12-21). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)): it changes two error codes that API clients see, stores a new identifier in the database, and decides which folders Boardtape refuses as another library's.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) PUB-8, REC-7, REC-8, with LIB-3 and CFG-10.
- **Builds on:** [ADR-0009](0009-storage-driver-contract.md) (the storage contract), [ADR-0020](0020-library-safety.md) (the marker) and [ADR-0013](0013-sdk-public-surface.md) (the SDK's surface). It changes one signature that ADR-0009 led to, `trash`. It supersedes none of them.
- **Deadline:** before work package 7.16, and so before `0.1.0b1`, when plugin authors are invited ([plan](../plans/phase1-implementation-plan.md#m7-settings-and-diagnostics)).
- **Informed by:** the code at `db6bdce`, measurements on 2026-12-21, and Amazon's S3 documentation. [Evidence](#evidence) says which is which.

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact. This ADR holds two changes to one contract because the product owner [asked for one ADR](https://github.com/Boardtape/boardtape/pull/300#issuecomment-7918581708), so that plugin authors get one change.

## Context

A storage plugin implements the SDK's `StorageDriver` protocol. Only one exists today, the built-in local driver. An SMB or an S3 driver could come from a plugin author after the beta, or from Boardtape in Phase 2. Two parts of the contract are not settled, and either would break a published plugin if it changed later.

**The marker** ([#158](https://github.com/Boardtape/boardtape/issues/158)). PUB-8 says that every write to a library first checks for that library's marker. The local driver does this, but the protocol does not mention it. `POST /api/v1/libraries` calls `create_marker()` only if the driver has it. For any other driver, nothing writes or checks a marker, and nobody is told.

**The trash** ([#295](https://github.com/Boardtape/boardtape/issues/295)). `trash(key)` moves a file and returns an id that the driver made up. The core then records the id. If the server is killed between the two, nothing knows the id. A restore reports the file *missing*, and the file is never purged, so REC-8's "removed for good" is not true of it. *Republish* makes the published file again from the working copy.

### What the code shows beyond the two issues

1. **A missing library must not look like an empty one.** The trash job asks `stat` first. If `stat` answers "nothing there" because a share is not mounted, the job records the file as gone and leaves it behind. A check of the library would likewise report every file missing. So the marker matters before some reads, not only before writes.
2. **The marker does not tell two Boardtapes apart.** It holds the plugin instance's id, which is the row number in `plugin_instances`. On a fresh installation the default YouTube instance is 1 and the first storage instance is 2. Two installations pointed at one folder therefore both write and accept `"instance": "2"`. PUB-8's "wrong share" is not caught in the likeliest case.
3. **A restore has a crash window too.** The restore job moves a file back and then clears its id. If the server is killed between the two, and the performance is then deleted again, the trash job sees the old id, assumes that the file is still in the trash, and leaves it in the library. The job reports it as trashed.
4. **A restore by copying can stop halfway.** [#295](https://github.com/Boardtape/boardtape/issues/295) says that a restore is safe to repeat. That holds for a rename. A driver that copies and then deletes can be killed in between, with the object at both ends. The repeated call then raises `ObjectExistsError`, and the core reports Boardtape's own file as someone else's.

## Evidence

**Measured** on 2026-12-21, on an Apple silicon Mac with its internal disk, SQLite, and synthetic files. The scripts were not kept in the repository.

| Question | Result |
|---|---|
| Do two installations accept one folder? | Yes. Two servers with separate, fresh databases each created a storage instance and a library on the same folder. Both got instance id 2, both answered `201`, and the second was not refused. |
| What does the local marker check cost? | 29 µs (median of 2,000), beside 0.4 ms for a `put` of 1 kB. A network share was not measured. |
| Point 3 above | Reproduced against the real jobs: the second delete reported 2 files trashed, both were still in the library, and the trash was empty. |

**Modelled.** A small program ran the steps of the trash and restore jobs, stopped them at every point, repeated them in every order up to three times, and let a last job finish. It covered a driver that renames and one that copies and then deletes: 5,908 runs each. A run ends wrongly if the file is not where the last job should have put it, if its id is not recorded, or if a second copy is left. The model checks the protocol, not the code that 7.16 will write.

| | Driver renames | Driver copies, then deletes |
|---|---|---|
| Today | 965 wrong ends | 1,992 wrong ends |
| Option T1 below, with the core's order of steps | 0 | 0 |

No run lost the file's content, today or with T1. What goes wrong is that a file is stranded, duplicated or misreported.

**Read**, in Amazon's documentation for S3 general purpose buckets. No object store was tested, and S3-compatible stores differ.

- A rename is a copy and then a delete ([copying and moving](https://docs.aws.amazon.com/AmazonS3/latest/userguide/copy-object.html)). `RenameObject` exists only for directory buckets ([API](https://docs.aws.amazon.com/AmazonS3/latest/API/API_RenameObject.html)).
- One copy request handles up to 5 GB and is atomic. A larger object needs a multipart copy ([API](https://docs.aws.amazon.com/AmazonS3/latest/API/API_CopyObject.html)).
- A read that starts after a successful write returns the new data ([consistency](https://docs.aws.amazon.com/AmazonS3/latest/userguide/Welcome.html#ConsistencyModel)).
- `PutObject` and `CopyObject` accept `If-None-Match: *`, which writes only if the key is free ([conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)).
- A listing returns up to 1,000 keys per request. Its entries carry a size and an ETag, but no user metadata ([API](https://docs.aws.amazon.com/AmazonS3/latest/API/API_ListObjectsV2.html)).

## Options

### The marker: who checks it

**M1. The driver checks inside every call,** as the local driver does.

- *Buys:* the check is next to the write, and a driver can make it as cheap as its store allows.
- *Costs a plugin author:* `create_marker()`, and a rule to follow in nine methods. The contract suite would have to try each one.
- *Costs Boardtape:* PUB-8 rests on every author following the rule. A driver that forgets it in one method writes to the wrong share, silently.

**M2. The driver offers two methods and the core does the checking.** `create_marker()` writes the marker and `check_marker()` reads it. The core calls `check_marker()` before every write, and before it believes that something is absent.

- *Buys:* PUB-8 holds for every driver, because Boardtape's own code keeps it. Diagnostics can report each library's marker (CFG-10) for any driver.
- *Costs a plugin author:* two short methods and no rule to remember. With the SDK's helpers, each is a read or a write of one small object.
- *Costs Boardtape:* one wrapper around the driver, which everything that touches a library must use. The check and the write are two calls, so a share that vanishes between them is not caught. M1 has the same gap, only smaller.

**M3. A capability.** The marker stays optional, and the core refuses to create a library on a driver without it.

- *Costs a plugin author:* the same as M1 or M2, plus a flag. A driver without it can never hold a library, so it is a requirement that is found out later.

**M4. The core writes the marker itself,** as an ordinary object with a reserved key.

- *Costs a plugin author:* one exception in their key check, which must refuse `.boardtape-` names everywhere else. ADR-0009 turned down the same exception for the trash. A driver could also not say "the bucket does not exist" in its own terms.

### The marker: what it says

**I1. The row number,** as today. It costs nothing, and has the collision measured above.

**I2. A random id for each plugin instance,** made when the instance is created, kept in the database, and given to the plugin as `PluginContext.instance_id`.

- *Buys:* a marker names one library of one installation.
- *Costs a plugin author:* nothing. `instance_id` is already an opaque string.
- *Costs Boardtape:* one new column on `plugin_instances`, and so one schema revision before 7.8. *Costs a tester:* after a fresh database, the old library folder is always refused until its marker file is removed. Today it is accepted when the row numbers happen to match, and refused when they do not. `0.1.0b1` needs a fresh database anyway, so every alpha tester who keeps their folder would meet this once.

### The trash

**T1. The core chooses the trash id.** `trash(key, trash_id)` returns nothing. The core makes a random id and records it, and only then asks for the move. This is the issue's "token from the core" in its simplest form: the token is the id.

- *Buys:* the id cannot be lost, whatever fails. No driver needs to recognise a repeated call, because the core can find out what happened with calls that the contract already has.
- *Costs a plugin author:* less than today for most drivers, which no longer make up an id: they use the one they are given as a folder or key name. A store with a trash of its own, whose ids it chooses itself, must keep a mapping from Boardtape's id to its own.
- *Costs Boardtape:* one more small write per file.

**T2. A token beside the driver's own id.** `trash(key, token)` returns an id, and a repeated call with the same token returns the same id.

- *Buys:* the driver keeps its freedom to choose ids.
- *Costs a plugin author:* a stored mapping from token to id, which has to survive the same crash. They must also handle a repeated call in four states: the object at its key, in the trash, at both, or at neither. The suite can imitate those states but cannot kill a driver between its own two steps.

**T3. A way to list the trash.** The driver lists its trashed objects with their original keys and hashes, and the core matches what it lost.

- *Buys:* the only option that also finds files when the database itself was lost or restored from an older backup.
- *Costs a plugin author:* a listing method, and the original key and hash kept with each trashed object. The local driver keeps neither today. On S3 the listing does not return metadata, so it takes one more request per object, or a key that encodes both.
- *Costs Boardtape:* the matching. A key trashed more than once is told apart by its hash. Two copies with the same key and hash are interchangeable, so any that no row claims will do.

**T4. Leave it as it is.**

- *Buys:* no change for anyone. The window on a local library is about as long as one database write. The published file can be made again, and the user sees *needs attention* and not a silent loss. No driver that copies exists yet, and for such a driver the window lasts from the start of the copy.
- *Costs a plugin author:* nothing.
- *Costs a user:* now and then, a file in the hidden trash folder that Boardtape can neither restore nor remove. Points 3 and 4 above could still be fixed in the core alone.
- *Later:* once authors have built on `trash(key)`, changing it breaks them. T3 could still be added later as an optional capability; T1 and T2 could not.

## Decision

Accepted on 2026-12-21 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #323](https://github.com/Boardtape/boardtape/issues/323#issuecomment-7920001487):

> Accepted as recommended, all three parts: the library marker (decisions 1 to 4, 6 and 7), a marker unique to one installation (decision 5), and the trash that survives a crash (decisions 8 to 10), with the SDK and schema changes they need (decisions 11 and 12).
>
> I accept that an alpha tester who keeps their library folder must remove its marker file once. The release notes of 0.1.0b1 must say so.

**M2 with I2** for the marker, and **T1** for the trash. The decisions below are the decision.

M2 is chosen over M1 because a **Must** should not depend on code that Boardtape does not write, and because it asks less of an author. T1 is chosen over T4 because it is a small change that is free now and breaks plugins later, and it leaves an author with less to do, not more. T3 solves a wider problem that no requirement asks for.

### A. The library marker

1. **Two required methods** on `StorageDriver`:
   - `async def create_marker(self) -> None` makes the root this instance's library. It never creates the root: a missing folder or bucket is refused. Calling it again for the same instance changes nothing. A root with another instance's marker, or an unreadable one, is refused.
   - `async def check_marker(self) -> None` returns if the root holds this instance's marker, and raises if not. It reads the store on every call and never caches the answer.
2. **The core checks, in one place.** Everything in the server that touches a library gets its driver through one wrapper, which calls `check_marker()`:
   - before each `put`, `move`, `delete`, `trash`, `restore` and `purge`;
   - before `iter_objects`;
   - after a `stat` or a `get` that found nothing, so that a missing library is never taken for a missing file.

   A read that finds its object is not checked: the core already compares hashes wherever the content matters. A driver may also check for itself, and the local driver may keep doing so.
3. **Two errors for every driver,** in the SDK: `NotALibraryError` (`storage.not_a_library`), retryable because a mount may come back, and `OtherLibraryError` (`storage.other_library`), not retryable. They replace `local.not_a_library` and `local.other_library`, which API clients and the setup wizard see today.
4. **What a marker is.** On a file system it is the file `.boardtape-library` at the root. On an object store it is an object of that name directly under the configured prefix, with the same content. The SDK exports the name, a function that makes the content, and one that checks content that a driver has read and raises the right error. The marker is never listed.
   - An empty prefix cannot be told from a mistyped one, so `create_marker()` accepts it, as it accepts a wrong but empty folder. Only a missing bucket is refused.
   - Where the store has conditional writes, the driver uses one, so that two instances cannot both claim a prefix. Elsewhere it reads the marker back after writing it.
   - The cost is one small read per write, and nothing for a read that finds its object. The core does not cache it for writes, because PUB-8 says *every* write.
5. **The marker names one library of one installation** (I2). Each plugin instance gets a random 128-bit id when it is created, in a new column of `plugin_instances`, and `PluginContext.instance_id` is that id. The documentation and the release notes of `0.1.0b1` say how to reuse a folder from an alpha: remove its marker file, as the refusal's hint already says. There is still no step to adopt an existing library, as the product owner [decided for v0.1](https://github.com/Boardtape/boardtape/pull/157#issuecomment-7857687746).
6. **`POST /api/v1/libraries` calls `create_marker()` on every driver.** The "only when the driver has it" branch goes.
7. **A driver without the two methods is quarantined** when it loads, as for any missing method. It shows as *failed to load*, naming them (CFG-4). The server still starts.

### B. The trash

8. **The core names the trash id.** The method becomes `async def trash(self, key: str, trash_id: str) -> None`. The id is 32 lowercase hexadecimal digits, random, and safe as a file or key name. `restore(trash_id, key)` and `purge(trash_id)` keep their signatures.
9. **What a driver guarantees:**
   - The object is whole under `trash_id` before it leaves its key. A reader may see both for a while, but never neither, as for `move` in ADR-0009. `restore` keeps the same order in the other direction.
   - A copy that is not whole is not a trashed object: `restore` answers `ObjectNotFoundError`.
   - `purge` removes whatever is under the id, and is not an error if nothing is.
   - Once an id has been restored or purged, it may be used again.
   - `trash` with an id that still holds an object *may* be refused with `ObjectExistsError`. The core never asks for that.
10. **A driver never has to recognise a repeated call.** After a crash, the core looks before it acts:
    - *To trash a file:* record the id in the file's row, move the file, then mark the row *trashed*. If the row already has an id when the job starts, and Boardtape's file is at its key, the move did not finish: `purge` the id, then `trash` again with the same id. If the file is not at its key, the move had finished: mark the row.
    - *To restore a file:* if `restore` raises `ObjectExistsError`, and the file at the key has the recorded hash, an earlier restore was stopped between its copy and its delete: `purge` the id and carry on. Any other file at the key still stops the restore, as today.

    This also fixes points 3 and 4 above, and the case where the write fails and the file cannot be put back. The warning `trash.id_lost` goes.

### C. The SDK surface and the schema

11. **`InMemoryStorage`** implements all of it. **The contract suite** changes as follows:
    - Its `make_driver` hook takes an instance id and returns a driver on an empty root without a marker.
    - A new hook, `remove_marker`, removes the marker behind the driver's back.
    - It tests that `check_marker` refuses before `create_marker`, accepts after it, and refuses again once the marker is removed; that creating twice changes nothing; that a second instance is refused; and that the marker is not listed.
    - It tests that an id can be used again after a restore and after a purge. It also builds the state that a killed copy leaves, with the object at both ends, and checks that `purge` and then `trash` clears it.
12. **The schema.** Part B needs no revision: `publication_files.trash_key` holds the id and is only written earlier. Decision 5 needs one, for the new column. It merges in 7.16, before 7.8 squashes the migrations.

## Consequences

- **A plugin author** writes two short methods, no longer makes up trash ids, and sets one more hook in their tests. A storage plugin written against `0.1.0a3` stops loading, with a message that names the missing methods. The registry does not compare parameters, so it is the missing marker methods, not the new `trash`, that catch an old driver. The contract suite catches a driver that adds the methods and forgets `trash`.
- **An API client** that matches `local.not_a_library` or `local.other_library` must change. The setup wizard changes in 7.16.
- **Files already lost** by an alpha stay in `.boardtape-trash`. Nothing finds them. Only T3 would.
- **A database restored from an older backup** still forgets files that were trashed since. That is T3's case too, and is accepted here.
- **Anything new that touches a library** must use the wrapper. A server test tries each call of the contract on a library whose marker is gone.
- **No requirement changes.** PUB-8, REC-7 and REC-8 stand as written, so there is no change request.
- **The plan.** 7.16 builds this. Its test kills the trash job between the move and the write, as planned, and again between the restore's move and its write.
- **Worth revisiting** if a driver's marker check turns out to be slow on a network share, if a storage service with a trash of its own is wanted and the mapping proves awkward, or if operators need to find files in the trash that no row names.
