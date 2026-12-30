// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// One job, at activity/<id> (ACT-3, ACT-6, ACT-8): what it is and how far it
// has got, the job it waits for, its failure with whether a retry can help, its
// warnings and log, and Retry or Cancel, with the reason when one is not
// available. The screen's stream keeps it current: each `job` event for it
// updates what is shown and fetches the log lines written since.

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";

import type { ErrorResponse, JobDetail, JobLogLine } from "../../api/schema";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ErrorSummary } from "../../components/FormField";
import { useRouter } from "../../router/context";
import { Link } from "../../router/router";
import { activityJobPath } from "../../router/routes";
import { useFetch } from "../../session/http";
import { cancelJob, getJob, jobLogSince, retryJob, type Result } from "./calls";
import type { Feed } from "./feed";
import { JobStatus, JobTarget, Progress } from "./format";
import { Time } from "../../components/Time";
import {
  attemptsText,
  isNoOlder,
  kindLabel,
  libraryText,
  progressMessage,
  retryText,
  stageText,
  statusLabel,
  waitingFor,
  type JobSummary,
} from "./jobs";
import { useNames } from "./names";

// The detail as shown: the last one fetched, with the newest summary over it.
function merged(detail: JobDetail | null, summary: JobSummary | null): JobDetail | null {
  if (!detail) return null;
  if (!summary || summary.id !== detail.id || !isNoOlder(summary, detail)) return detail;
  return { ...detail, ...summary };
}

export function JobView({ id, feed }: { id: number; feed: Feed }) {
  const fetchFn = useFetch();
  const { navigate } = useRouter();
  const [detail, setDetail] = useState<JobDetail | null>(null);
  const [summary, setSummary] = useState<JobSummary | null>(null);
  const [error, setError] = useState<ErrorResponse | null>(null);
  const [lines, setLines] = useState<JobLogLine[]>([]);
  const [logError, setLogError] = useState<ErrorResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<ErrorResponse | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const current = useRef({ id, lines, detail });
  useLayoutEffect(() => {
    current.current = { id, lines, detail };
  });

  // A detail answer, from a fetch or from Retry or Cancel. Several can be on
  // their way at once and arrive in any order, so one older than the detail
  // shown is dropped: the page never goes back to an earlier state (ACT-4).
  const showDetail = useCallback((result: Result<JobDetail>) => {
    if (result.ok) {
      const shown = current.current.detail;
      if (shown && shown.id === result.data.id && !isNoOlder(result.data, shown)) return;
      setDetail(result.data);
      current.current = { ...current.current, detail: result.data };
      setError(null);
    } else if (!result.denied) {
      setError(result.error);
    }
  }, []);
  const loadDetail = useCallback(
    () =>
      getJob(fetchFn, id).then((result) => {
        if (current.current.id === id) showDetail(result);
      }),
    [fetchFn, id, showDetail],
  );

  // The log lines written since the last one shown; one call at a time, and
  // one more if asked for while it ran.
  const tail = useRef<{ running: boolean; again: boolean }>({ running: false, again: false });
  const loadLog = useCallback(async () => {
    if (tail.current.running) {
      tail.current.again = true;
      return;
    }
    tail.current.running = true;
    try {
      do {
        tail.current.again = false;
        const shown = current.current.lines;
        const after = shown.length > 0 ? shown[shown.length - 1].id : undefined;
        const result: Result<JobLogLine[]> = await jobLogSince(fetchFn, id, after);
        if (current.current.id !== id) return;
        if (result.ok) {
          setLogError(null);
          if (result.data.length > 0) {
            const known = new Set(current.current.lines.map((line) => line.id));
            const added = result.data.filter((line) => !known.has(line.id));
            const next = [...current.current.lines, ...added];
            current.current = { ...current.current, lines: next };
            setLines(next);
          }
        } else if (!result.denied) {
          setLogError(result.error);
        }
      } while (tail.current.again);
    } finally {
      tail.current.running = false;
    }
  }, [fetchFn, id]);

  // After each snapshot (the first, and after every reconnection), fetch the
  // detail and the log again, since events may have been missed. (A new job is
  // a new JobView: the screen keys it by id.)
  const { snapshots, subscribe } = feed;
  useEffect(() => {
    void Promise.all([loadDetail(), loadLog()]);
  }, [loadDetail, loadLog, snapshots]);

  // Each change to this job, or to the job it waits for, as the stream reports it.
  useEffect(
    () =>
      subscribe((job) => {
        const shown = current.current.detail;
        if (job.id === id) {
          setSummary((before) => (before && !isNoOlder(job, before) ? before : job));
          // The actions and what it waits for depend on its status.
          if (!shown || shown.status !== job.status) void loadDetail();
          void loadLog();
        } else if (shown?.waits_on && shown.waits_on.id === job.id) {
          void loadDetail();
        }
      }),
    [subscribe, id, loadDetail, loadLog],
  );

  const act = async (action: "retry" | "cancel") => {
    setBusy(true);
    setActionError(null);
    setNote(null);
    const result = await (action === "retry" ? retryJob : cancelJob)(fetchFn, id);
    setBusy(false);
    setConfirming(false);
    if (!result.ok) {
      setActionError(result.error);
      return;
    }
    if (result.data.id !== id) {
      // A retry found another job already doing the same work: show that one.
      navigate(activityJobPath(result.data.id));
      return;
    }
    // The stream may already have reported a later state than this answer;
    // the newer of the two stays shown.
    showDetail(result);
    setNote(action === "retry" ? "The job is queued again." : null);
  };

  const job = useMemo(() => merged(detail, summary), [detail, summary]);
  const names = useNames(useMemo(() => (job ? [job] : []), [job]), feed.snapshots);
  if (error && !job) {
    return (
      <>
        <BackLink />
        <ErrorSummary title={error.message}>{error.hint && <p>{error.hint}</p>}</ErrorSummary>
      </>
    );
  }
  if (!job) {
    return (
      <>
        <BackLink />
        <p className="empty">Loading the job.</p>
      </>
    );
  }
  const waiting = waitingFor(job);
  const warnings = lines.filter((line) => line.level === "warning");

  return (
    <>
      <BackLink />
      <section className="activity-job" aria-labelledby="activity-job-about">
        <h2 id="activity-job-about">About this job</h2>
        <dl className="activity-facts">
          <Fact term="Operation">{kindLabel(job.kind)}</Fact>
          <Fact term="Status">
            <JobStatus status={job.status} />
          </Fact>
          <Fact term="Stage">{stageText(job) ?? "None"}</Fact>
          <Fact term="Progress">
            <Progress job={job} />
            {progressMessage(job) && <span className="activity-status-note">{progressMessage(job)}</span>}
          </Fact>
          <Fact term="Attempts">{attemptsText(job)}</Fact>
          <Fact term="Target">
            <JobTarget job={job} names={names} />
          </Fact>
          <Fact term="Library">{libraryText(job, names.libraries)}</Fact>
          <Fact term="Queued">
            <Time value={job.created_at} />
          </Fact>
          <Fact term="Started">
            <Time value={job.started_at} />
          </Fact>
          <Fact term="Finished">
            <Time value={job.finished_at} />
          </Fact>
          <Fact term="Last updated">
            <Time value={job.updated_at} />
          </Fact>
          {job.worker && <Fact term="Worker">{job.worker}</Fact>}
        </dl>
        {job.waits_on && (
          <p className="activity-waits">
            {job.status === "queued" ? "Waits for " : "Waited for "}
            <Link to={activityJobPath(job.waits_on.id)}>job {job.waits_on.id}</Link> ({kindLabel(job.waits_on.kind)},{" "}
            {statusLabel(job.waits_on.status).toLowerCase()}).
          </p>
        )}
        {!job.waits_on && waiting?.kind === "job" && (
          <p className="activity-waits">Waits for job {waiting.id}, which has been removed.</p>
        )}
        {waiting?.kind === "time" && (
          <p className="activity-waits">
            {waiting.rateLimited ? "Rate limited by its source: next attempt at " : "Next attempt at "}
            <Time value={waiting.at} />.
          </p>
        )}
      </section>

      {job.error && <Failure job={job} />}

      <section className="activity-actions" aria-labelledby="activity-job-actions">
        <h2 id="activity-job-actions">Actions</h2>
        {note && (
          <p role="status" className="activity-action-note">
            {note}
          </p>
        )}
        {actionError && (
          <ErrorSummary title={actionError.message}>{actionError.hint && <p>{actionError.hint}</p>}</ErrorSummary>
        )}
        <div className="activity-action-list">
          <Action available={job.retry} label="Retry" busy={busy} onClick={() => void act("retry")} />
          <Action available={job.cancel} label="Cancel" busy={busy} onClick={() => setConfirming(true)} />
        </div>
        {job.status === "cancelling" && (
          <p>It stays cancelling until everything the job started has stopped.</p>
        )}
      </section>

      <section className="activity-log" aria-labelledby="activity-job-log">
        <h2 id="activity-job-log">Log</h2>
        <p>
          {job.warnings === 1 ? "1 warning" : `${job.warnings} warnings`}. The log is redacted before it is stored:
          passwords, keys and tokens never appear in it.
        </p>
        {logError && <ErrorSummary title={`Could not load the log. ${logError.message}`} />}
        {lines.length === 0 ? (
          <p className="empty">Nothing logged yet.</p>
        ) : (
          <ol className="activity-log-lines">
            {lines.map((line) => (
              <li key={line.id} data-level={line.level}>
                <span className="activity-log-meta">
                  <Time value={line.logged_at} timeOnly /> <span className="activity-log-level">{line.level}</span>{" "}
                  <span>attempt {line.attempt}</span>
                </span>
                <span className="activity-log-message">{line.message}</span>
                {line.code && <span className="activity-log-code tc">{line.code}</span>}
                {line.hint && <span className="activity-log-hint">{line.hint}</span>}
              </li>
            ))}
          </ol>
        )}
        {warnings.length > 0 && warnings.length < job.warnings && (
          <p className="activity-status-note">Some warnings are on log pages not loaded yet.</p>
        )}
      </section>

      <ConfirmDialog
        open={confirming}
        title="Cancel this job?"
        files="Nothing in your libraries changes. What the job had fetched into its working folder is removed."
        confirmLabel="Cancel the job"
        cancelLabel="Keep the job"
        busy={busy}
        onConfirm={() => void act("cancel")}
        onCancel={() => setConfirming(false)}
      >
        <p>
          Job {job.id} ({kindLabel(job.kind)}) stops. It shows as cancelling until everything it started has stopped,
          then as cancelled. You can retry it later.
        </p>
      </ConfirmDialog>
    </>
  );
}

function BackLink() {
  return (
    <p className="back-link">
      <Link to="activity">All activity</Link>
    </p>
  );
}

function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="activity-fact">
      <dt>{term}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function Failure({ job }: { job: JobDetail }) {
  const error = job.error!;
  const finished = job.status === "failed";
  return (
    <section className="activity-failure" aria-labelledby="activity-job-failure">
      <h2 id="activity-job-failure">{finished ? "Why it failed" : "Why the last attempt failed"}</h2>
      <p>
        <strong>{error.message}</strong>
      </p>
      {error.hint && <p>{error.hint}</p>}
      <p>
        Code: <span className="tc">{error.code}</span>
      </p>
      <p>
        {retryText(error)}
      </p>
    </section>
  );
}

function Action({
  available,
  label,
  busy,
  onClick,
}: {
  available: JobDetail["retry"];
  label: string;
  busy: boolean;
  onClick(): void;
}) {
  if (available.available) {
    return (
      // Marked as disabled while the request is under way, so that the button
      // pressed keeps the focus (UI-3). A second press does nothing.
      <button type="button" onClick={busy ? undefined : onClick} aria-disabled={busy || undefined} aria-busy={busy || undefined}>
        {label}
      </button>
    );
  }
  return (
    <p className="activity-unavailable">
      <strong>{label}</strong> is not available. {available.reason ?? ""}
    </p>
  );
}
