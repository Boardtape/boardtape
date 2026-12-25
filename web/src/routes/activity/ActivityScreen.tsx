// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Activity screen (ACT-1 to ACT-8): every job, newest first, filtered by
// status and library, kept current by the live stream, and each job's own view
// at activity/<id>, with its log and its Retry and Cancel actions. The stream
// stays open between the list and a job: one stream for the screen (feed.ts).

import "./activity.css";

import { useCallback, useState, type ReactNode } from "react";

import { DataTable, type Column } from "../../components/DataTable";
import { ErrorSummary } from "../../components/FormField";
import { insideHomeAssistant } from "../../lib/home-assistant";
import { useRouter } from "../../router/context";
import { Link } from "../../router/router";
import { activityJobOf, activityJobPath } from "../../router/routes";
import { useSession } from "../../session/context";
import { Page } from "../../shell/Page";
import { useJobFeed, type Feed } from "./feed";
import { JobStatus, JobTarget, Progress } from "./format";
import { Time } from "../../components/Time";
import {
  attemptsText,
  kindLabel,
  libraryText,
  NO_FILTERS,
  isFiltered,
  stageText,
  statusLabel,
  STATUSES,
  waitingFor,
  type Filters,
  type JobSummary,
} from "./jobs";
import { JobView } from "./JobView";

export function ActivityScreen() {
  const { path } = useRouter();
  const session = useSession();
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  // Signed out, outside Home Assistant: the shell asks again and shows sign-in.
  // Inside it, the screen says the Home Assistant session has ended.
  const onDenied = useCallback(() => {
    if (!insideHomeAssistant()) void session.refresh();
  }, [session]);
  const feed = useJobFeed(filters, onDenied);
  const jobId = activityJobOf(path);

  if (jobId !== null) {
    return (
      <Page title={`Job ${jobId}`} className="activity">
        <StreamNotice feed={feed} />
        <JobView key={jobId} id={jobId} feed={feed} />
      </Page>
    );
  }
  return (
    <Page title="Activity" className="activity">
      <StreamNotice feed={feed} />
      <JobFilters filters={filters} onChange={setFilters} libraries={librariesOf(feed.list.rows, filters)} />
      <JobTable feed={feed} filtered={isFiltered(filters)} />
    </Page>
  );
}

// Whether the view is live, and if not, that it may be out of date (ACT-5). A
// dropped stream is never shown as a failed job: the rows keep their last
// known state.
function StreamNotice({ feed }: { feed: Feed }) {
  const { stream } = feed;
  const session = useSession();
  if (stream.kind === "ended") {
    const homeAssistant = insideHomeAssistant();
    // Inside Home Assistant the frame already says that the session has ended,
    // and offers the reload (Shell.tsx): here, only what it means for this view.
    if (homeAssistant && session.ended) {
      return (
        <div className="activity-notice" data-state="ended" role="status">
          <p>Live updates have stopped, and what is shown may be out of date.</p>
        </div>
      );
    }
    return (
      <div className="activity-notice" data-state="ended" role="alert">
        <p>
          <strong>
            {homeAssistant ? "Your Home Assistant session has ended." : "You are no longer signed in."}
          </strong>{" "}
          Live updates have stopped, and what is shown may be out of date.
        </p>
        <button type="button" onClick={() => window.location.reload()}>
          Reload the page
        </button>
      </div>
    );
  }
  let text: ReactNode;
  if (stream.kind === "connecting") text = "Connecting to live updates.";
  else if (stream.kind === "live") text = "Live: changes appear as they happen.";
  else
    text = (
      <>
        <strong>This view may be out of date.</strong> The live connection dropped at{" "}
        <Time value={stream.since} timeOnly />; what is shown is the last known state.{" "}
        {stream.retryAt === null ? (
          "Reconnecting when the page is visible."
        ) : (
          <>
            Reconnecting at <Time value={stream.retryAt} timeOnly />.
          </>
        )}
      </>
    );
  return (
    <div className="activity-notice" data-state={stream.kind} role="status">
      <p>{text}</p>
      {feed.loadError && stream.kind !== "live" && (
        <p className="activity-notice-detail">
          The last refresh failed: {feed.loadError.message}
          {feed.loadError.hint && ` ${feed.loadError.hint}`}
        </p>
      )}
    </div>
  );
}

// The libraries the filter offers: those of the jobs shown, and the one chosen.
// Libraries have no names until milestone M4 (work package 4.3) adds them.
function librariesOf(rows: readonly JobSummary[], filters: Filters): number[] {
  const ids = new Set<number>();
  for (const row of rows) if (row.library_id !== null) ids.add(row.library_id);
  if (filters.libraryId !== null) ids.add(filters.libraryId);
  return [...ids].sort((a, b) => a - b);
}

function JobFilters({
  filters,
  onChange,
  libraries,
}: {
  filters: Filters;
  onChange(filters: Filters): void;
  libraries: number[];
}) {
  const toggle = (status: string, on: boolean) => {
    const statuses = on ? [...filters.statuses, status] : filters.statuses.filter((s) => s !== status);
    onChange({ ...filters, statuses: STATUSES.filter((s) => statuses.includes(s)) });
  };
  return (
    <form className="activity-filters" aria-label="Filter the jobs" onSubmit={(event) => event.preventDefault()}>
      <fieldset>
        <legend>Status</legend>
        <p className="activity-filters-hint">None chosen shows every status.</p>
        <div className="activity-filters-options">
          {STATUSES.map((status) => (
            <label key={status} className="activity-check">
              <input
                type="checkbox"
                checked={filters.statuses.includes(status)}
                onChange={(event) => toggle(status, event.currentTarget.checked)}
              />
              {statusLabel(status)}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="field activity-library">
        <label htmlFor="activity-library">Library</label>
        <select
          id="activity-library"
          value={filters.libraryId === null ? "" : String(filters.libraryId)}
          onChange={(event) => {
            const value = event.currentTarget.value;
            onChange({ ...filters, libraryId: value === "" ? null : Number(value) });
          }}
        >
          <option value="">All libraries</option>
          {libraries.map((id) => (
            <option key={id} value={String(id)}>
              Library {id}
            </option>
          ))}
        </select>
      </div>
      {isFiltered(filters) && (
        <button type="button" onClick={() => onChange(NO_FILTERS)}>
          Clear the filters
        </button>
      )}
    </form>
  );
}

function StatusCell({ job }: { job: JobSummary }) {
  const waiting = waitingFor(job);
  return (
    <span className="activity-status">
      <JobStatus status={job.status} />
      {waiting?.kind === "job" && (
        <span className="activity-status-note">
          Waits for <Link to={activityJobPath(waiting.id)}>job {waiting.id}</Link>
        </span>
      )}
      {waiting?.kind === "time" && (
        <span className="activity-status-note">
          {waiting.rateLimited ? "Rate limited by its source: next attempt at " : "Next attempt at "}
          <Time value={waiting.at} timeOnly />
        </span>
      )}
    </span>
  );
}

const COLUMNS: Column<JobSummary>[] = [
  { key: "job", header: "Job", cell: (job) => <Link to={activityJobPath(job.id)}>Job {job.id}</Link> },
  { key: "operation", header: "Operation", cell: (job) => kindLabel(job.kind) },
  { key: "target", header: "Target", cell: (job) => <JobTarget job={job} /> },
  { key: "library", header: "Library", cell: (job) => libraryText(job) },
  { key: "status", header: "Status", cell: (job) => <StatusCell job={job} /> },
  { key: "stage", header: "Stage", cell: (job) => stageText(job) ?? <span className="activity-none">None</span> },
  {
    key: "progress",
    header: "Progress",
    cell: (job) => <Progress job={job} />,
    numeric: true,
  },
  { key: "attempts", header: "Attempts", cell: (job) => attemptsText(job), numeric: true },
  { key: "queued", header: "Queued", cell: (job) => <Time value={job.created_at} /> },
  { key: "started", header: "Started", cell: (job) => <Time value={job.started_at} /> },
  { key: "updated", header: "Last updated", cell: (job) => <Time value={job.updated_at} /> },
];

function JobTable({ feed, filtered }: { feed: Feed; filtered: boolean }) {
  const { list, loaded } = feed;
  const empty = !loaded ? (
    feed.loadError ? (
      "The jobs could not be loaded yet."
    ) : (
      "Loading the jobs."
    )
  ) : (
    <>
      {filtered ? "No jobs match these filters. " : "No jobs yet. "}
      Jobs appear here when you add a recording on the <Link to="ingest">Ingest screen</Link>.
    </>
  );
  return (
    <section className="activity-list" aria-label="Jobs">
      <DataTable caption="Jobs, newest first" columns={COLUMNS} rows={list.rows} rowKey={(job) => job.id} empty={empty} />
      {feed.moreError && <ErrorSummary title={`Could not load older jobs. ${feed.moreError.message}`} />}
      {list.nextCursor !== null && (
        <button
          type="button"
          onClick={() => void feed.loadMore()}
          disabled={feed.loadingMore}
          aria-busy={feed.loadingMore || undefined}
        >
          Show older jobs
        </button>
      )}
    </section>
  );
}
