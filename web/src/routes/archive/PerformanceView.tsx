// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// One performance, at archive/<id> (ARC-3, ARC-5, ARC-6): what is wrong with
// its files, each problem named with its next step; its metadata; the source
// item each recording came from; its tracklists; the chapter plan; its
// publication, each file at its path in the library with what the last check
// found; each player's latest result; and its latest jobs. From it the
// operator opens the chapter editor and switches the active tracklist (ARC-4,
// work package 5.7), edits the title, performer and date and replaces the
// artwork (PUB-3, PUB-5, work package 5.8, PerformanceEdits.tsx), and attaches
// a tracklist, on the Ingest screen with the performance chosen (ARC-4, work
// package 5.5), deletes it to the library's trash or restores it from
// there (REC-7, REC-8, work package 6.6, PerformanceTrash.tsx), and checks and
// republishes it, each repair beside the problem it repairs (ARC-4, work
// package 6.5, PerformanceRepairs.tsx).

import { useEffect, useRef, useState, type ReactNode } from "react";

import type { ErrorResponse, JobSummary, PerformanceDetail, Problem } from "../../api/schema";
import { DataTable, type Column } from "../../components/DataTable";
import { StatusBadge } from "../../components/StatusBadge";
import { Link } from "../../router/router";
import { activityJobPath, archiveEditorPath, ingestAttachPath } from "../../router/routes";
import { useFetch } from "../../session/http";
import { Page } from "../../shell/Page";
import { JobStatus } from "../activity/format";
import { Time } from "../../components/Time";
import { kindLabel } from "../activity/jobs";
import { activateTracklist, getPerformance } from "./calls";
import { editable } from "./edits";
import { ArtworkSection, DetailsForm, Republished } from "./PerformanceEdits";
import { ProblemAction, PublicationActions } from "./PerformanceRepairs";
import { DeleteSection, TrashState } from "./PerformanceTrash";
import {
  attentionText,
  dateText,
  deliveryName,
  durationText,
  fileStatusName,
  performanceTitle,
  problemText,
  recordingOrigin,
  renditionName,
  sizeText,
  stateName,
  tracklistOrigin,
  useOnDenied,
  webAddress,
} from "./performances";

type Loaded =
  | { kind: "loading" }
  | { kind: "loaded"; performance: PerformanceDetail }
  | { kind: "missing"; error: ErrorResponse }
  | { kind: "failed"; error: ErrorResponse };

export function PerformanceView({ id }: { id: number }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [loaded, setLoaded] = useState<Loaded>({ kind: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    void getPerformance(fetchFn, id).then((result) => {
      if (!current) return;
      if (result.ok) setLoaded({ kind: "loaded", performance: result.data });
      else if (result.denied) onDenied();
      else setLoaded({ kind: result.status === 404 ? "missing" : "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, id, onDenied, attempt]);

  if (loaded.kind !== "loaded") {
    const title = loaded.kind === "missing" ? "Performance not found" : `Performance ${id}`;
    return (
      <Page title={title} className="archive archive-performance">
        <BackLink />
        {loaded.kind === "loading" && <p>Loading the performance.</p>}
        {loaded.kind === "missing" && <p>{loaded.error.message} It may have been removed from the archive.</p>}
        {loaded.kind === "failed" && (
          <div className="archive-failed" role="alert">
            <p>
              The performance could not be loaded. {loaded.error.message}
              {loaded.error.hint && ` ${loaded.error.hint}`}
            </p>
            <button type="button" onClick={() => setAttempt((n) => n + 1)}>
              Try again
            </button>
          </div>
        )}
      </Page>
    );
  }

  const p = loaded.performance;
  return (
    <Page title={performanceTitle(p)} className="archive archive-performance">
      <BackLink />
      <Summary performance={p} onChanged={() => setAttempt((n) => n + 1)} />
      <TrashState performance={p} onChanged={() => setAttempt((n) => n + 1)} />
      <ArtworkSection performance={p} onChanged={() => setAttempt((n) => n + 1)} />
      {p.problems.length > 0 && <Problems performance={p} />}
      <Sources performance={p} />
      <Tracklists performance={p} onChanged={() => setAttempt((n) => n + 1)} />
      <ChapterPlan performance={p} />
      <Publication performance={p} />
      <Jobs performance={p} />
      <DeleteSection performance={p} onChanged={() => setAttempt((n) => n + 1)} />
    </Page>
  );
}

function BackLink() {
  return (
    <p className="archive-back">
      <Link to="archive">Back to the Archive</Link>
    </p>
  );
}

function NotKnown({ children = "Not known" }: { children?: string }) {
  return <span className="archive-none">{children}</span>;
}

function Fact({ term, children, numeric = false }: { term: string; children: ReactNode; numeric?: boolean }) {
  return (
    <div className="archive-fact">
      <dt>{term}</dt>
      <dd className={numeric ? "tc" : undefined}>{children}</dd>
    </div>
  );
}

function Summary({ performance: p, onChanged }: { performance: PerformanceDetail; onChanged(): void }) {
  const state = stateName(p.state);
  const [editing, setEditing] = useState(false);
  const [saved, setSaved] = useState<{ changed: boolean; republish: JobSummary | null } | null>(null);
  // The form gives the focus back to the button that opened it, as a dialog does (UI-3).
  const edit = useRef<HTMLButtonElement>(null);
  const closed = useRef(false);
  useEffect(() => {
    if (editing || !closed.current) return;
    closed.current = false;
    edit.current?.focus();
  }, [editing]);
  const close = () => {
    closed.current = true;
    setEditing(false);
  };
  return (
    <section className="archive-section" aria-labelledby="archive-details">
      <h2 id="archive-details">Details</h2>
      {saved && (
        <Republished
          what={saved.changed ? "The details are saved." : "The details were already these."}
          republish={saved.republish}
        />
      )}
      {editing && (
        <DetailsForm
          performance={p}
          onCancel={close}
          onSaved={(result) => {
            close();
            setSaved(result);
            if (result.changed) onChanged();
          }}
        />
      )}
      {!editing && editable(p) && (
        <p className="archive-edit">
          <button
            ref={edit}
            type="button"
            onClick={() => {
              setSaved(null);
              setEditing(true);
            }}
          >
            Edit the details
          </button>
        </p>
      )}
      <dl className="archive-facts">
        <Fact term="State">
          <span className="archive-state">
            <StatusBadge tone={state.tone}>{state.label}</StatusBadge>
            {p.attention && (
              <span className="archive-state-note">
                {attentionText(p.attention)}. See{" "}
                <Link to={activityJobPath(p.attention.job_id)}>job {p.attention.job_id}</Link>
                {p.attention.status === "cancelled" ? " to retry it." : " for why, and to retry it."}
              </span>
            )}
          </span>
        </Fact>
        <Fact term="Title">{p.title ?? <NotKnown />}</Fact>
        <Fact term="Performer">{p.performer ?? <NotKnown />}</Fact>
        <Fact term="Date">{dateText(p.performed_on) ?? <NotKnown />}</Fact>
        <Fact term="Duration" numeric>
          {durationText(p.duration_ms) ?? <NotKnown />}
        </Fact>
        <Fact term="Library">{p.library.name}</Fact>
        <Fact term="Added">
          <Time value={p.created_at} />
        </Fact>
        <Fact term="Last changed">
          <Time value={p.updated_at} />
        </Fact>
        {p.deleted_at && (
          <Fact term="Deleted">
            <Time value={p.deleted_at} />
          </Fact>
        )}
      </dl>
    </section>
  );
}

// ARC-5: each problem by name, what it concerns, and what to do about it.
function Problems({ performance: p }: { performance: PerformanceDetail }) {
  const problems: Problem[] = p.problems;
  return (
    <section className="archive-section archive-problems" aria-labelledby="archive-problems">
      <h2 id="archive-problems">Needs your attention</h2>
      <ul className="archive-problem-list">
        {problems.map((problem) => {
          const text = problemText(problem.code);
          return (
            <li key={problem.code} className="archive-problem" data-code={problem.code}>
              <h3>{text.title}</h3>
              <p>{text.next}</p>
              {problem.message && (
                <p className="archive-problem-message">
                  It said: <q>{problem.message}</q>
                </p>
              )}
              {problem.items.length > 0 && (
                <div className="archive-problem-items">
                  <p>{text.items}:</p>
                  <ul>
                    {problem.items.map((item) => (
                      <li key={item} className="archive-path">
                        {item}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {problem.observed_at && (
                <p className="archive-problem-observed">
                  Observed <Time value={problem.observed_at} />
                </p>
              )}
              <ProblemAction performance={p} problem={problem} />
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function Sources({ performance: p }: { performance: PerformanceDetail }) {
  return (
    <section className="archive-section" aria-labelledby="archive-source">
      <h2 id="archive-source">Source</h2>
      {p.recordings.length === 0 ? (
        <p className="archive-none">No recording yet.</p>
      ) : (
        p.recordings.map((recording) => {
          const address = webAddress(recording.source_url);
          return (
            <dl key={recording.id} className="archive-facts">
              <Fact term="Source">
                {recording.source} ({recording.source_kind})
              </Fact>
              <Fact term="Source identifier">
                <span className="archive-path">{recording.external_id}</span>
              </Fact>
              <Fact term="Address">
                {address ? (
                  <a className="archive-path" href={address} rel="noopener noreferrer" target="_blank">
                    {recording.source_url}
                  </a>
                ) : (
                  (recording.source_url ?? <NotKnown />)
                )}
              </Fact>
              <Fact term="How it came">{recordingOrigin(recording.origin)}</Fact>
              {recording.import_path && (
                <Fact term="Imported from">
                  <span className="archive-path">{recording.import_path}</span>
                </Fact>
              )}
              <Fact term="Length" numeric>
                {durationText(recording.duration_ms) ?? <NotKnown />}
              </Fact>
            </dl>
          );
        })
      )}
    </section>
  );
}

type TracklistRow = PerformanceDetail["tracklists"][number];

// The last switch of the active tracklist, as the page reports it.
type Switched =
  | { kind: "done"; tracklist: TracklistRow; republish: JobSummary | null }
  | { kind: "failed"; error: ErrorResponse };

// ARC-4: the tracklists, with the switch to make another one active, and the
// way into the chapter editor for the active one (SET-4).
function Tracklists({ performance: p, onChanged }: { performance: PerformanceDetail; onChanged(): void }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [switching, setSwitching] = useState<number | null>(null);
  const [switched, setSwitched] = useState<Switched | null>(null);
  const active = p.tracklists.find((t) => t.is_active);

  async function activate(tracklist: TracklistRow) {
    setSwitching(tracklist.id);
    const result = await activateTracklist(fetchFn, p.id, tracklist.id);
    setSwitching(null);
    if (result.ok) {
      setSwitched({ kind: "done", tracklist, republish: result.data.republish });
      onChanged();
    } else if (result.denied) {
      onDenied();
    } else {
      setSwitched({ kind: "failed", error: result.error });
    }
  }

  const columns: Column<TracklistRow>[] = [
    { key: "provider", header: "Provider", cell: (t) => t.provider },
    { key: "origin", header: "Origin", cell: (t) => tracklistOrigin(t.origin) },
    { key: "imported", header: "Imported", cell: (t) => <Time value={t.created_at} /> },
    { key: "rows", header: "Rows", cell: (t) => t.row_count, numeric: true },
    // How many rows have a time, as "1 of 16": a list with one timed row gives one chapter (#450).
    { key: "timed", header: "Timed", cell: (t) => `${t.timed_rows} of ${t.row_count}` },
    {
      key: "active",
      header: "In use",
      cell: (t) =>
        t.is_active ? (
          <StatusBadge tone="success">Active</StatusBadge>
        ) : (
          <button
            type="button"
            className="archive-activate"
            disabled={switching !== null}
            aria-busy={switching === t.id || undefined}
            aria-label={`Make the tracklist from ${t.provider} active (${tracklistOrigin(t.origin)})`}
            onClick={() => void activate(t)}
          >
            {switching === t.id ? "Switching" : "Make active"}
          </button>
        ),
    },
  ];

  return (
    <section className="archive-section" aria-labelledby="archive-tracklists">
      <h2 id="archive-tracklists">Tracklists</h2>
      {switched?.kind === "done" && (
        <p className="archive-notice" role="status">
          The tracklist from {switched.tracklist.provider} ({tracklistOrigin(switched.tracklist.origin)}) is active
          now.{" "}
          {switched.republish ? (
            <>
              The performance will be published again with it:{" "}
              <Link to={activityJobPath(switched.republish.id)}>job {switched.republish.id}</Link>.
            </>
          ) : (
            "Nothing had to be published again."
          )}
        </p>
      )}
      {switched?.kind === "failed" && (
        <div className="archive-failed" role="alert">
          <p>
            The tracklist was not switched. {switched.error.message}
            {switched.error.hint && ` ${switched.error.hint}`}
          </p>
        </div>
      )}
      <DataTable
        caption="Tracklists, the active one first"
        columns={columns}
        rows={p.tracklists}
        rowKey={(t) => t.id}
        empty="No tracklist yet."
      />
      {active && (
        <p className="archive-edit">
          <Link to={archiveEditorPath(p.id)}>Edit the chapters</Link> of the active tracklist: change, add, delete
          or move its rows, and see the chapters they give before you save.
        </p>
      )}
      <p className="archive-edit">
        <Link to={ingestAttachPath(p.id)}>Attach a tracklist</Link> on the Ingest screen, with this performance chosen.
      </p>
    </section>
  );
}

type ChapterRow = PerformanceDetail["chapter_plan"]["chapters"][number];

const CHAPTER_COLUMNS: Column<ChapterRow>[] = [
  { key: "number", header: "No.", cell: (c) => c.number, numeric: true },
  { key: "start", header: "Starts at", cell: (c) => durationText(c.start_ms), numeric: true },
  { key: "performer", header: "Performer", cell: (c) => c.performer },
  { key: "title", header: "Title", cell: (c) => c.title },
];

function ChapterPlan({ performance: p }: { performance: PerformanceDetail }) {
  const plan = p.chapter_plan;
  return (
    <section className="archive-section" aria-labelledby="archive-plan">
      <h2 id="archive-plan">Chapter plan</h2>
      {!plan.available ? (
        <p className="archive-none">No chapters. {plan.reason}</p>
      ) : (
        <>
          <DataTable
            caption={`${plan.chapters.length} chapters from the active tracklist`}
            columns={CHAPTER_COLUMNS}
            rows={plan.chapters}
            rowKey={(c) => c.number}
            empty="No chapters."
          />
          {plan.skipped.length > 0 && (
            <div className="archive-skipped">
              <h3>Rows left out of the plan</h3>
              <ul>
                {plan.skipped.map((row, index) => (
                  <li key={index}>
                    <span className="archive-path">{row.display}</span>: {row.reason}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </section>
  );
}

type FileRow = NonNullable<PerformanceDetail["publication"]>["files"][number];
type DeliveryRow = NonNullable<PerformanceDetail["publication"]>["deliveries"][number];

const FILE_COLUMNS: Column<FileRow>[] = [
  { key: "path", header: "Path in the library", cell: (f) => <span className="archive-path">{f.key}</span> },
  { key: "rendition", header: "Kind", cell: (f) => renditionName(f.rendition) },
  {
    key: "status",
    header: "Last check found",
    cell: (f) => {
      const name = fileStatusName(f.status);
      return <StatusBadge tone={name.tone}>{name.label}</StatusBadge>;
    },
  },
  { key: "checked", header: "Checked", cell: (f) => <Time value={f.checked_at} /> },
  { key: "size", header: "Size", cell: (f) => sizeText(f.size), numeric: true },
];

const DELIVERY_COLUMNS: Column<DeliveryRow>[] = [
  { key: "player", header: "Player", cell: (d) => (d.player_instance_id === null ? `${d.player_name} (deleted)` : d.player_name) },
  {
    key: "result",
    header: "Latest result",
    cell: (d) => {
      const name = deliveryName(d.status);
      return <StatusBadge tone={name.tone}>{name.label}</StatusBadge>;
    },
  },
  { key: "detail", header: "Detail", cell: (d) => d.detail ?? <NotKnown>None</NotKnown> },
  { key: "when", header: "When", cell: (d) => <Time value={d.attempted_at ?? d.created_at} /> },
];

function Publication({ performance: p }: { performance: PerformanceDetail }) {
  const publication = p.publication;
  return (
    <section className="archive-section" aria-labelledby="archive-publication">
      <h2 id="archive-publication">Publication</h2>
      <PublicationActions performance={p} />
      {publication === null ? (
        <p className="archive-none">Not published yet.</p>
      ) : (
        <>
          <dl className="archive-facts">
            <Fact term="Published">
              <Time value={publication.published_at} />
            </Fact>
            <Fact term="Last checked">
              {publication.checked_at ? <Time value={publication.checked_at} /> : <NotKnown>Not checked yet</NotKnown>}
            </Fact>
          </dl>
          <DataTable
            caption="Files"
            columns={FILE_COLUMNS}
            rows={publication.files}
            rowKey={(f) => f.id}
            empty="No files."
          />
          <DataTable
            caption="Players"
            columns={DELIVERY_COLUMNS}
            rows={publication.deliveries}
            // A deleted player's deliveries have no instance, only its name (CFG-12).
            rowKey={(d) => d.player_instance_id ?? `deleted:${d.player_name}`}
            empty="No player has been told of it yet."
          />
        </>
      )}
    </section>
  );
}

type JobRow = PerformanceDetail["jobs"][number];

const JOB_COLUMNS: Column<JobRow>[] = [
  { key: "job", header: "Job", cell: (j) => <Link to={activityJobPath(j.id)}>Job {j.id}</Link> },
  { key: "operation", header: "Operation", cell: (j) => kindLabel(j.kind) },
  { key: "status", header: "Status", cell: (j) => <JobStatus status={j.status} /> },
  { key: "queued", header: "Queued", cell: (j) => <Time value={j.created_at} /> },
  { key: "finished", header: "Finished", cell: (j) => <Time value={j.finished_at} /> },
];

function Jobs({ performance: p }: { performance: PerformanceDetail }) {
  return (
    <section className="archive-section" aria-labelledby="archive-jobs">
      <h2 id="archive-jobs">Latest jobs</h2>
      <DataTable
        caption="The latest job of each kind, newest first"
        columns={JOB_COLUMNS}
        rows={p.jobs}
        rowKey={(j) => j.id}
        empty="No jobs yet."
      />
    </section>
  );
}
