// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A performance's page's trash (ARC-4, REC-7, REC-8, work package 6.6).
// *Delete* asks first, then moves the performance's files into the library's
// trash and tells its players. A deleted performance's page says when it went
// and when it is removed for good, and offers *Restore*, which puts the files
// back and tells the players again. A restore that would put a file where
// another performance now publishes is refused with the server's reason,
// which names that performance. A restore that stopped, because someone else's
// file is at one of the paths, says so beside the problem it leaves.

import { useState } from "react";

import type { ErrorResponse, JobSummary, PerformanceDetail } from "../../api/schema";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { Link } from "../../router/router";
import { activityJobPath } from "../../router/routes";
import { useFetch } from "../../session/http";
import { Time } from "../../components/Time";
import { performanceTitle, useOnDenied } from "./performances";
import { deleted, deletePerformance, latestJob, purgedAfter, restorePerformance, TRASH_DAYS } from "./trash";

type Outcome =
  | { kind: "done"; what: string; job: JobSummary }
  | { kind: "failed"; title: string; error: ErrorResponse };

function useTrashAction(p: PerformanceDetail, onChanged: () => void) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);

  async function run(action: "delete" | "restore"): Promise<boolean> {
    setBusy(true);
    const result = action === "delete" ? await deletePerformance(fetchFn, p.id) : await restorePerformance(fetchFn, p.id);
    setBusy(false);
    if (result.ok) {
      const what =
        action === "delete"
          ? "The performance is in the trash. Its files are being moved into the library's trash:"
          : "The performance is restored. Its files are being put back:";
      setOutcome({ kind: "done", what, job: result.data.job });
      onChanged();
      return true;
    }
    if (result.denied) onDenied();
    else {
      const title = action === "delete" ? "The performance was not deleted." : "The performance was not restored.";
      setOutcome({ kind: "failed", title, error: result.error });
    }
    return false;
  }

  return { busy, outcome, run };
}

function OutcomeText({ outcome }: { outcome: Outcome | null }) {
  if (outcome === null) return null;
  if (outcome.kind === "done") {
    return (
      <p className="archive-notice" role="status">
        {outcome.what} <Link to={activityJobPath(outcome.job.id)}>job {outcome.job.id}</Link>.
      </p>
    );
  }
  return (
    <div className="archive-failed" role="alert">
      <p>
        {outcome.title} {outcome.error.message}
        {outcome.error.hint && ` ${outcome.error.hint}`}
      </p>
    </div>
  );
}

// Beside the state: for a performance in the trash, when it went, when it
// goes for good, and Restore; for one whose restore stopped, where to see why.
export function TrashState({ performance: p, onChanged }: { performance: PerformanceDetail; onChanged(): void }) {
  const { busy, outcome, run } = useTrashAction(p, onChanged);
  const restore = latestJob(p, "performance.restore");
  if (!deleted(p)) {
    const stopped = restore?.status === "failed";
    if (!stopped && outcome === null) return null;
    return (
      <section className="archive-section" aria-labelledby="archive-trash">
        <h2 id="archive-trash">Trash</h2>
        <OutcomeText outcome={outcome} />
        {stopped && restore && (
          <p className="archive-failed" role="alert">
            Putting the files back from the trash stopped. See{" "}
            <Link to={activityJobPath(restore.id)}>job {restore.id}</Link> for why, and retry it once the file in the
            way is moved.
          </p>
        )}
      </section>
    );
  }
  const purge = purgedAfter(p);
  const trash = latestJob(p, "performance.trash");
  const moving = trash !== undefined && ["queued", "running", "cancelling"].includes(trash.status);
  return (
    <section className="archive-section" aria-labelledby="archive-trash">
      <h2 id="archive-trash">In the trash</h2>
      <OutcomeText outcome={outcome} />
      <p>
        This performance was deleted{p.deleted_at && <> on <Time value={p.deleted_at} /></>}.{" "}
        {moving ? "Its files are being moved into the library's trash" : "Its files are in the library's trash"}
        {trash ? (
          <>
            {" "}
            (<Link to={activityJobPath(trash.id)}>job {trash.id}</Link>)
          </>
        ) : null}
        , and its players are told they are gone.{" "}
        {purge ? (
          <>
            It can be restored until <Time value={purge} />; after that it is removed for good, with its files.
          </>
        ) : (
          `It can be restored for ${TRASH_DAYS} days; after that it is removed for good, with its files.`
        )}
      </p>
      <p className="archive-edit">
        <button
          type="button"
          className="primary"
          disabled={busy || moving}
          aria-busy={busy || undefined}
          onClick={() => void run("restore")}
        >
          Restore
        </button>
      </p>
    </section>
  );
}

// At the end of the page: Delete, after its confirmation (REC-7).
export function DeleteSection({ performance: p, onChanged }: { performance: PerformanceDetail; onChanged(): void }) {
  const { busy, outcome, run } = useTrashAction(p, onChanged);
  const [asking, setAsking] = useState(false);
  if (deleted(p)) return null;
  return (
    <section className="archive-section" aria-labelledby="archive-delete">
      <h2 id="archive-delete">Delete</h2>
      <OutcomeText outcome={outcome?.kind === "failed" ? outcome : null} />
      <p>
        Deleting moves this performance&apos;s files into the library&apos;s trash and tells its players they are gone.
        It can be restored for {TRASH_DAYS} days.
      </p>
      <p className="archive-edit">
        <button type="button" disabled={busy} onClick={() => setAsking(true)}>
          Delete this performance
        </button>
      </p>
      <ConfirmDialog
        open={asking}
        title="Delete this performance?"
        confirmLabel="Delete"
        busy={busy}
        files={`Its published files are moved into the library's trash, and kept there for ${TRASH_DAYS} days; then they, its downloaded audio and any uploaded artwork are removed for good.`}
        onConfirm={() => void run("delete").then(() => setAsking(false))}
        onCancel={() => setAsking(false)}
      >
        <p>
          {performanceTitle(p)} leaves the Archive and its players. Anything still to do for it is cancelled. You can
          restore it from its page until it is removed for good.
        </p>
      </ConfirmDialog>
    </section>
  );
}
