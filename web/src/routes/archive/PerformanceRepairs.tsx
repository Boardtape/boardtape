// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A performance's page's checks and repairs (ARC-4, work package 6.5): *Check
// the files* and *Republish* in its Publication section, and each repair
// beside the problem it repairs (ARC-5, as M6's intro asks). Missing files are
// written again by a republish (REC-3); a changed file is replaced only once
// the operator chooses it and confirms (REC-3, UI-6); a path conflict and an
// unreachable storage are checked again once the operator has seen to them.
// When the downloaded audio a republish makes the files from is gone, or the
// latest probe or render refused it because it changed (`source_audio.refused`),
// the page says so, and offers to download it again if its source is known
// (REC-6, #461), whether or not the performance was ever published.
// Each action reports the job it queued, with a link to it in Activity. None
// is offered for a performance in the trash, or one whose files are on their
// way to or from it: its Trash section says what to do then (`repairable`).

import { useState, type ReactNode } from "react";

import type { ErrorResponse, JobSummary, PerformanceDetail, Problem } from "../../api/schema";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { Link } from "../../router/router";
import { activityJobPath } from "../../router/routes";
import { useFetch } from "../../session/http";
import { useOnDenied } from "./performances";
import { changedFiles, checkPerformance, downloadPerformance, repairable, republishPerformance } from "./repairs";

import "./repairs.css";

type Outcome =
  | { kind: "checking"; job: JobSummary }
  | { kind: "republishing"; republish: JobSummary | null; replaced: number }
  | { kind: "downloading"; job: JobSummary }
  | { kind: "refused"; title: string; error: ErrorResponse };

type Busy = "check" | "republish" | "download" | null;

function useRepair(p: PerformanceDetail) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [busy, setBusy] = useState<Busy>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);

  async function run<T>(
    what: Exclude<Busy, null>,
    title: string,
    call: () => Promise<{ ok: true; data: T } | { ok: false; denied: boolean; error: ErrorResponse }>,
    done: (data: T) => Outcome,
  ) {
    setBusy(what);
    setOutcome(null);
    const result = await call();
    setBusy(null);
    if (result.ok) setOutcome(done(result.data));
    else if (result.denied) onDenied();
    else setOutcome({ kind: "refused", title, error: result.error });
  }

  return {
    busy,
    outcome,
    check: () =>
      run("check", "The files were not checked.", () => checkPerformance(fetchFn, p.id), (job) => ({
        kind: "checking",
        job,
      })),
    republish: (overwrite: readonly number[] = []) =>
      run(
        "republish",
        "The performance was not published again.",
        () => republishPerformance(fetchFn, p.id, overwrite),
        (data) => ({ kind: "republishing", republish: data.republish, replaced: data.overwrite.length }),
      ),
    download: () =>
      run(
        "download",
        "The recording was not downloaded again.",
        () => downloadPerformance(fetchFn, p.id),
        (job) => ({ kind: "downloading", job }),
      ),
  };
}

type Repair = ReturnType<typeof useRepair>;

function JobLink({ job }: { job: JobSummary }) {
  return <Link to={activityJobPath(job.id)}>job {job.id}</Link>;
}

function Said({ outcome }: { outcome: Outcome | null }) {
  if (outcome === null) return null;
  if (outcome.kind === "refused") {
    return (
      <div className="archive-failed" role="alert">
        <p>
          {outcome.title} {outcome.error.message}
          {outcome.error.hint && ` ${outcome.error.hint}`}
        </p>
      </div>
    );
  }
  return (
    <p className="archive-notice" role="status">
      {outcome.kind === "checking" && (
        <>
          The files are being checked: <JobLink job={outcome.job} />. Open this page again once it has finished
          to see what it found.
        </>
      )}
      {outcome.kind === "downloading" && (
        <>
          The recording is being downloaded again, then published: <JobLink job={outcome.job} />.
        </>
      )}
      {outcome.kind === "republishing" &&
        (outcome.republish ? (
          <>
            The performance is being published again: <JobLink job={outcome.republish} />.
            {outcome.replaced > 0 &&
              ` It replaces ${outcome.replaced === 1 ? "the file" : `the ${outcome.replaced} files`} you chose with Boardtape's version.`}
          </>
        ) : (
          "Nothing could be queued: a cancelled step holds the performance. Retry that step in Activity first."
        ))}
    </p>
  );
}

// Whether a republish can make the files from the downloaded audio: it is there,
// and the latest probe or render did not refuse it (REC-6, PUB-11, #461).
function audioUsable(p: PerformanceDetail): boolean {
  return p.source_audio.kept && !p.source_audio.refused;
}

// REC-6: the downloaded audio is gone, or changed, so nothing can be made again from it.
function SourceGone({ performance: p, repair }: { performance: PerformanceDetail; repair: Repair }) {
  return (
    <div className="archive-repair-gone">
      <p>
        {p.source_audio.kept
          ? "The downloaded audio the performance's files are made from is no longer the file that was downloaded, so a republish cannot make them from it."
          : "The downloaded audio the performance's files are made from is gone, so a republish cannot make them again."}{" "}
        {p.source_audio.downloadable
          ? "Download it again from its source: the performance is published once it is done."
          : "Its source is not known, so it cannot be downloaded again: add the recording again, or import the file."}
      </p>
      {p.source_audio.downloadable && (
        <p className="archive-repair-actions">
          <button
            type="button"
            disabled={repair.busy !== null}
            aria-busy={repair.busy === "download" || undefined}
            onClick={() => void repair.download()}
          >
            {repair.busy === "download" ? "Downloading" : "Download again"}
          </button>
        </p>
      )}
    </div>
  );
}

function RepublishButton({ repair, label }: { repair: Repair; label: string }) {
  return (
    <button
      type="button"
      disabled={repair.busy !== null}
      aria-busy={repair.busy === "republish" || undefined}
      onClick={() => void repair.republish()}
    >
      {repair.busy === "republish" ? "Republishing" : label}
    </button>
  );
}

function CheckButton({ repair, label }: { repair: Repair; label: string }) {
  return (
    <button
      type="button"
      disabled={repair.busy !== null}
      aria-busy={repair.busy === "check" || undefined}
      onClick={() => void repair.check()}
    >
      {repair.busy === "check" ? "Checking" : label}
    </button>
  );
}

// REC-3: the changed files, each replaced only once the operator chooses it, and confirms.
function ReplaceChanged({ performance: p, repair }: { performance: PerformanceDetail; repair: Repair }) {
  const files = changedFiles(p);
  const [chosen, setChosen] = useState<ReadonlySet<number>>(new Set());
  const [asking, setAsking] = useState(false);
  const picked = files.filter((f) => chosen.has(f.id));
  if (files.length === 0) return null;

  function toggle(id: number, on: boolean) {
    setChosen((current) => {
      const next = new Set(current);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  return (
    <div className="archive-repair-replace">
      <fieldset>
        <legend>Replace with Boardtape&apos;s version</legend>
        {files.map((f) => (
          <label key={f.id} className="archive-check">
            <input type="checkbox" checked={chosen.has(f.id)} onChange={(e) => toggle(f.id, e.target.checked)} />
            <span className="archive-path">{f.key}</span>
          </label>
        ))}
      </fieldset>
      <p className="archive-repair-actions">
        <button
          type="button"
          disabled={picked.length === 0 || repair.busy !== null}
          aria-busy={repair.busy === "republish" || undefined}
          onClick={() => setAsking(true)}
        >
          {repair.busy === "republish" ? "Republishing" : "Republish, replacing the chosen files"}
        </button>
      </p>
      <ConfirmDialog
        open={asking}
        title="Replace the changed files?"
        confirmLabel="Replace and republish"
        busy={repair.busy !== null}
        files={
          <>
            <p>
              {picked.length === 1 ? "This file is" : "These files are"} overwritten with Boardtape&apos;s version,
              and what {picked.length === 1 ? "it holds" : "they hold"} now is lost:
            </p>
            <ul>
              {picked.map((f) => (
                <li key={f.id} className="archive-path">
                  {f.key}
                </li>
              ))}
            </ul>
            <p>A file changed again before the republish runs is left as it is.</p>
          </>
        }
        onCancel={() => setAsking(false)}
        onConfirm={() => {
          setAsking(false);
          void repair.republish(picked.map((f) => f.id));
        }}
      >
        <p>The performance is published again from its downloaded audio.</p>
      </ConfirmDialog>
    </div>
  );
}

// ARC-5: the repair beside each problem it repairs; nothing for one it does not.
export function ProblemAction({ performance: p, problem }: { performance: PerformanceDetail; problem: Problem }) {
  const repair = useRepair(p);
  if (!repairable(p)) return null;
  let actions: ReactNode;
  switch (problem.code) {
    case "files_missing":
      actions = audioUsable(p) ? (
        <p className="archive-repair-actions">
          <RepublishButton repair={repair} label="Republish to restore them" />
        </p>
      ) : (
        <SourceGone performance={p} repair={repair} />
      );
      break;
    case "files_changed":
      actions = audioUsable(p) ? (
        <ReplaceChanged performance={p} repair={repair} />
      ) : (
        <SourceGone performance={p} repair={repair} />
      );
      break;
    case "path_conflict":
    case "storage_unreachable":
      actions = (
        <p className="archive-repair-actions">
          <CheckButton repair={repair} label="Check again" />
        </p>
      );
      break;
    default:
      return null;
  }
  return (
    <div className="archive-repair">
      {actions}
      <Said outcome={repair.outcome} />
    </div>
  );
}

// ARC-4: check the performance's files, and publish it again, whatever the last check found.
// Before its first publish, only Download again, once a probe or render refused the audio (#461).
export function PublicationActions({ performance: p }: { performance: PerformanceDetail }) {
  const repair = useRepair(p);
  if (!repairable(p)) return null;
  if (p.publication === null) {
    if (!p.source_audio.refused) return null;
    return (
      <div className="archive-repair">
        <SourceGone performance={p} repair={repair} />
        <Said outcome={repair.outcome} />
      </div>
    );
  }
  return (
    <div className="archive-repair">
      <p className="archive-repair-actions">
        <CheckButton repair={repair} label="Check the files" />
        {audioUsable(p) && <RepublishButton repair={repair} label="Republish" />}
      </p>
      <p className="archive-repair-hint">
        A check compares each file with what Boardtape published, and changes nothing in the library. A republish
        writes missing files again; it never overwrites a file changed outside Boardtape unless you choose it.
      </p>
      {!audioUsable(p) && <SourceGone performance={p} repair={repair} />}
      <Said outcome={repair.outcome} />
    </div>
  );
}
