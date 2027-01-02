// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Archive's Subscriptions tab (CFG-1, SUB-4, SUB-5; work packages 6.4 and
// 8.8), at archive/subscriptions. Each shows what it follows, its schedule, its last check with
// that check's outcome and counts, and its next check; one whose last three
// checks failed is marked as needing attention. Each can be run now, paused,
// resumed and deleted; deleting asks first, and keeps what it added (UI-6). The
// list is read again after every action, and every few seconds while a check
// is in progress. A subscription has its own address,
// archive/subscriptions/<id>, which the Add screen links to when a library is
// already subscribed: there that subscription is marked, and scrolled to. The
// Archive's frame (../ArchiveScreen.tsx) gives it its heading.

import { useCallback, useEffect, useRef, useState } from "react";

import type { ErrorResponse } from "../../../api/schema";
import { ConfirmDialog } from "../../../components/ConfirmDialog";
import { DataTable, type Column } from "../../../components/DataTable";
import { ErrorSummary } from "../../../components/FormField";
import { StatusBadge } from "../../../components/StatusBadge";
import { useLibraries } from "../../../lib/libraries";
import { useRouter } from "../../../router/context";
import { Link } from "../../../router/router";
import { activityJobPath, archiveSubscriptionOf } from "../../../router/routes";
import { useFetch } from "../../../session/http";
import { JobStatus } from "../../activity/format";
import { Time } from "../../../components/Time";
import { useOnDenied, webAddress } from "../performances";
import { backfillText, filterText, recordings, scheduleText, subscriptionName as nameOf } from "../../ingest/subscription";
import { act, allSubscriptions, deleteSubscription, type Action, type SubscriptionOut } from "./calls";

// The rows of this list are made of the same parts as those of Settings'.
import "../../settings/settings.css";

// How often the list is read again while a check is in progress.
export const POLL_MS = 2000;

type State = { kind: "loading" } | { kind: "loaded"; rows: SubscriptionOut[] } | { kind: "failed"; error: ErrorResponse };

export function SubscriptionsView() {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const libraries = useLibraries();
  const [state, setState] = useState<State>({ kind: "loading" });
  const [busy, setBusy] = useState<number | null>(null);
  const [said, setSaid] = useState<string>("");
  const [failure, setFailure] = useState<{ title: string; error: ErrorResponse } | null>(null);
  const [deleting, setDeleting] = useState<SubscriptionOut | null>(null);
  const [reads, setReads] = useState(0);
  const { path } = useRouter();
  const named = archiveSubscriptionOf(path);
  const shown = useRef<number | null>(null);

  const reload = useCallback(() => setReads((n) => n + 1), []);

  useEffect(() => {
    let current = true;
    void allSubscriptions(fetchFn).then((result) => {
      if (!current) return;
      if (result.ok) setState({ kind: "loaded", rows: result.data });
      else if (result.denied) onDenied();
      else setState({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied, reads]);

  const checking = state.kind === "loaded" && state.rows.some((s) => s.active_run !== null);
  useEffect(() => {
    if (!checking) return;
    const timer = window.setTimeout(reload, POLL_MS);
    return () => window.clearTimeout(timer);
  }, [checking, reads, reload]);

  // The subscription the address names: scrolled to once, when it is first listed.
  const found = state.kind === "loaded" && named !== null && state.rows.some((s) => s.id === named);
  useEffect(() => {
    if (!found || shown.current === named) return;
    shown.current = named;
    document.getElementById(`subscription-${named}`)?.scrollIntoView?.({ block: "center" });
  }, [found, named]);

  const libraryNames = libraries.kind === "loaded" ? new Map(libraries.libraries.map((l) => [l.id, l.name])) : new Map<number, string>();
  const manyLibraries = libraryNames.size > 1;

  const run = async (subscription: SubscriptionOut, action: Action) => {
    setFailure(null);
    setSaid("");
    setBusy(subscription.id);
    const result = await act(fetchFn, subscription.id, action);
    setBusy(null);
    if (result.ok) {
      setSaid(
        action === "pause"
          ? `Paused ${nameOf(subscription)}.`
          : action === "resume"
            ? `Resumed ${nameOf(subscription)}.`
            : `Checking ${nameOf(subscription)} now.`,
      );
      reload();
    } else if (result.denied) {
      onDenied();
    } else {
      setFailure({ title: `${nameOf(subscription)} could not be changed.`, error: result.error });
      reload();
    }
  };

  const remove = async () => {
    if (!deleting) return;
    setFailure(null);
    setBusy(deleting.id);
    const result = await deleteSubscription(fetchFn, deleting.id);
    setBusy(null);
    const name = nameOf(deleting);
    setDeleting(null);
    if (result.ok || result.status === 404) {
      setSaid(`Deleted ${name}. The recordings it added stay in the archive.`);
      reload();
    } else if (result.denied) {
      onDenied();
    } else {
      setFailure({ title: `${name} could not be deleted.`, error: result.error });
    }
  };

  const columns: Column<SubscriptionOut>[] = [
    {
      key: "what",
      header: "Subscription",
      cell: (s) => (
        <div className="settings-cell" id={`subscription-${s.id}`} aria-current={s.id === named ? "true" : undefined}>
          <span className="settings-name">{nameOf(s)}</span>
          {s.id === named && <StatusBadge tone="active">The subscription linked to</StatusBadge>}
          {s.url && webAddress(s.url) && <span className="settings-url">{s.url}</span>}
          {manyLibraries && <span className="data-table-name">Library: {libraryNames.get(s.library_id) ?? `Library ${s.library_id}`}</span>}
          <span className="settings-muted">
            {backfillText(s.backfill, s.backfill_count)} at first. {filterText(s.title_filter)}.
          </span>
          {s.needs_attention && (
            <span>
              <StatusBadge tone="warning">Needs attention</StatusBadge> Its last three checks failed.
            </span>
          )}
        </div>
      ),
    },
    {
      key: "schedule",
      header: "Schedule",
      cell: (s) => (s.schedule ? scheduleText(s.schedule) : "The schedule cannot be read"),
    },
    { key: "last", header: "Last check", cell: (s) => <LastCheck subscription={s} /> },
    {
      key: "next",
      header: "Next check",
      cell: (s) => (s.paused ? <StatusBadge tone="neutral">Paused</StatusBadge> : <Time value={s.next_run_at} />),
    },
    {
      key: "actions",
      header: "Actions",
      cell: (s) => (
        <div className="settings-actions">
          <button
            type="button"
            onClick={() => void run(s, "run")}
            disabled={busy === s.id || s.active_run !== null}
            aria-label={`Run ${nameOf(s)} now`}
          >
            Run now
          </button>
          <button
            type="button"
            onClick={() => void run(s, s.paused ? "resume" : "pause")}
            disabled={busy === s.id}
            aria-label={`${s.paused ? "Resume" : "Pause"} ${nameOf(s)}`}
          >
            {s.paused ? "Resume" : "Pause"}
          </button>
          <button type="button" onClick={() => setDeleting(s)} disabled={busy === s.id} aria-label={`Delete ${nameOf(s)}`}>
            Delete
          </button>
        </div>
      ),
    },
  ];

  return (
    <>
      <p className="settings-muted">
        Playlists and channels that are checked on a schedule, each new recording added to its library. Subscribe from
        the <Link to="add">Add screen</Link>.
      </p>
      <p className="settings-said" role="status">
        {said}
      </p>
      {failure && (
        <ErrorSummary title={failure.title}>
          <p>{failure.error.message}</p>
          {failure.error.hint && <p>{failure.error.hint}</p>}
        </ErrorSummary>
      )}
      {state.kind === "loaded" && named !== null && !found && (
        <p>There is no subscription {named}. It may have been deleted.</p>
      )}
      {state.kind === "loading" && <p className="empty">Reading the subscriptions.</p>}
      {state.kind === "failed" && (
        <ErrorSummary title="The subscriptions could not be read.">
          <p>{state.error.message}</p>
          {state.error.hint && <p>{state.error.hint}</p>}
        </ErrorSummary>
      )}
      {state.kind === "loaded" && (
        <DataTable
          caption="Subscriptions"
          columns={columns}
          rows={state.rows}
          rowKey={(s) => s.id}
          empty="No subscriptions yet. Paste a playlist or a channel on the Add screen, and choose Subscribe."
        />
      )}
      <ConfirmDialog
        open={deleting !== null}
        title="Delete this subscription?"
        confirmLabel="Delete subscription"
        busy={deleting !== null && busy === deleting.id}
        files="Untouched: the recordings it added, and their files, stay in the library."
        onConfirm={() => void remove()}
        onCancel={() => setDeleting(null)}
      >
        <p>
          {deleting ? nameOf(deleting) : ""} will no longer be checked, and a check in progress is cancelled. To follow it
          again, subscribe from the Add screen.
        </p>
      </ConfirmDialog>
    </>
  );
}

// SUB-5: the last check's outcome and counts, or the check in progress.
function LastCheck({ subscription }: { subscription: SubscriptionOut }) {
  const { active_run: active, last_run: last } = subscription;
  if (active) {
    return (
      <div className="settings-cell">
        <span>
          <JobStatus status={active.status} /> <Link to={activityJobPath(active.id)}>Checking now</Link>
        </span>
        {last && <PastCheck run={last} />}
      </div>
    );
  }
  if (!last) return <span className="settings-muted">Not checked yet</span>;
  return (
    <div className="settings-cell">
      <PastCheck run={last} />
    </div>
  );
}

function PastCheck({ run }: { run: NonNullable<SubscriptionOut["last_run"]> }) {
  const { job, counts } = run;
  return (
    <>
      <span>
        <JobStatus status={job.status} /> <Time value={job.finished_at} />
      </span>
      {counts && (
        <span className="tc">
          Found {counts.found}, queued {counts.queued}, skipped {counts.skipped}
        </span>
      )}
      {counts && counts.queued > 0 && <span className="settings-muted">Added {recordings(counts.queued)}.</span>}
      {job.status === "failed" && job.error && <span>{job.error.message}</span>}
      <Link to={activityJobPath(job.id)}>The check in Activity</Link>
    </>
  );
}
