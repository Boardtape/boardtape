// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What is done to a library's files: moving them to a new layout, which only
// this button does (PUB-12), and checking them, now or on a schedule (REC-2,
// REC-9). The two are jobs, so each links to its own in Activity.

import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import type { CheckScheduleOut, ErrorResponse, JobSummary } from "../../../api/schema";
import { ErrorSummary, Field, FormField } from "../../../components/FormField";
import type { LibraryOut } from "../../../lib/libraries";
import { useUnsavedChanges } from "../../../router/context";
import { Link } from "../../../router/router";
import { activityJobPath } from "../../../router/routes";
import { fieldError, useFetch, type Fetch } from "../../../session/http";
import { Time } from "../../../components/Time";
import type { Result } from "../../archive/calls";
import { useOnDenied } from "../../archive/performances";
import { browserTimeZone, PRESETS, scheduleText, type Preset } from "../../ingest/subscription";
import { Check } from "../forms/ConfigFields";
import { checkFiles, moveFiles, readSchedule, setSchedule } from "./calls";

// `layout` is the one in the form above, which may not be saved yet.
export function LibraryFiles({ library, layout }: { library: LibraryOut; layout: string }) {
  const unsaved = layout !== library.path_layout;
  return (
    <>
      <h3>Files</h3>
      <p>
        A new layout applies to what is published from now on. Files that are already published stay where they are, and
        nothing moves until you press this button. It moves them to the paths that the saved layout gives, and tells the
        library's players: <span className="tc library-path">{library.path_layout}</span>
      </p>
      <JobButton label="Move files to new layout" link="The move in Activity" run={(f) => moveFiles(f, library.id)} disabled={unsaved} />
      {unsaved && <p className="settings-muted">Save the layout above first.</p>}
      <p>A check compares every published file with what Boardtape published, and changes no file.</p>
      <JobButton label="Check files" link="The check in Activity" run={(f) => checkFiles(f, library.id)} />
      <ScheduledCheck libraryId={library.id} />
    </>
  );
}

// A button that queues a job, and then says so beside itself, with a link to it.
function JobButton({
  label,
  link,
  run,
  disabled = false,
}: {
  label: string;
  link: string;
  run: (fetchFn: Fetch) => Promise<Result<JobSummary>>;
  disabled?: boolean;
}) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [busy, setBusy] = useState(false);
  const [job, setJob] = useState<JobSummary | null>(null);
  const [error, setError] = useState<ErrorResponse | null>(null);

  const press = async () => {
    setBusy(true);
    setJob(null);
    setError(null);
    const result = await run(fetchFn);
    setBusy(false);
    if (result.ok) setJob(result.data);
    else if (result.denied) onDenied();
    else setError(result.error);
  };

  return (
    <div className="settings-cell">
      <span>
        <button type="button" onClick={() => void press()} disabled={busy || disabled}>
          {label}
        </button>
      </span>
      <p role="status">
        {job && (
          <>
            Queued. <Link to={activityJobPath(job.id)}>{link}</Link>
          </>
        )}
      </p>
      {error && (
        <ErrorSummary title={`${label}: this was not queued.`}>
          <p>{error.message}</p>
          {error.hint && <p>{error.hint}</p>}
        </ErrorSummary>
      )}
    </div>
  );
}

type Loaded = { kind: "loading" } | { kind: "loaded"; saved: CheckScheduleOut } | { kind: "failed"; error: ErrorResponse };

function ScheduledCheck({ libraryId }: { libraryId: number }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [state, setState] = useState<Loaded>({ kind: "loading" });
  useEffect(() => {
    let current = true;
    void readSchedule(fetchFn, libraryId).then((result) => {
      if (!current) return;
      if (result.ok) setState({ kind: "loaded", saved: result.data });
      else if (result.denied) onDenied();
      else setState({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied, libraryId]);

  return (
    <>
      <h3>Scheduled check</h3>
      {state.kind === "loading" && <p className="empty">Reading the schedule.</p>}
      {state.kind === "failed" && (
        <ErrorSummary title="The schedule could not be read.">
          <p>{state.error.message}</p>
          {state.error.hint && <p>{state.error.hint}</p>}
        </ErrorSummary>
      )}
      {state.kind === "loaded" && <ScheduleForm libraryId={libraryId} initial={state.saved} />}
    </>
  );
}

interface Draft {
  enabled: boolean;
  // A preset, or "cron".
  when: string;
  cron: string;
}

// One that was never set starts with every day.
function draftOf({ enabled, schedule }: CheckScheduleOut): Draft {
  if (!schedule) return { enabled, when: "daily", cron: "" };
  return { enabled, when: schedule.preset ?? "cron", cron: schedule.preset ? "" : schedule.cron };
}

function ScheduleForm({ libraryId, initial }: { libraryId: number; initial: CheckScheduleOut }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [saved, setSaved] = useState(initial);
  const [draft, setDraft] = useState(() => draftOf(initial));
  const [cronError, setCronError] = useState<string>();
  const [refused, setRefused] = useState<ErrorResponse | null>(null);
  const [said, setSaid] = useState("");
  const [busy, setBusy] = useState(false);
  const cron = useRef<HTMLInputElement>(null);
  const local = useMemo(() => browserTimeZone(), []);
  const timezone = saved.schedule?.timezone ?? local;

  const before = draftOf(saved);
  useUnsavedChanges(draft.enabled !== before.enabled || draft.when !== before.when || draft.cron !== before.cron);

  const change = (next: Partial<Draft>) => {
    setDraft((d) => ({ ...d, ...next }));
    setCronError(undefined);
    setSaid("");
  };

  const failCron = (message: string) => {
    setCronError(message);
    cron.current?.focus();
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setRefused(null);
    setSaid("");
    if (draft.when === "cron" && !draft.cron.trim()) {
      failCron("Enter a cron expression: minute, hour, day of month, month and day of week.");
      return;
    }
    setBusy(true);
    const when = draft.when === "cron" ? { cron: draft.cron.trim() } : { preset: draft.when as Preset };
    const result = await setSchedule(fetchFn, libraryId, { enabled: draft.enabled, timezone, ...when });
    setBusy(false);
    if (result.ok) {
      setSaved(result.data);
      setDraft(draftOf(result.data));
      setSaid(result.data.enabled ? "Saved. The library is checked on this schedule." : "Saved. The scheduled check is off.");
    } else if (result.denied) {
      onDenied();
    } else {
      const about = fieldError(result.error, "cron");
      if (about) failCron(about);
      else setRefused(result.error);
    }
  };

  return (
    <form className="form settings-form" onSubmit={(e) => void submit(e)} noValidate>
      <p>
        {saved.enabled && saved.schedule ? (
          <>
            {scheduleText(saved.schedule)}. Next check: <Time value={saved.next_run_at} />
          </>
        ) : (
          "Off: the library's files are checked only when you ask."
        )}
        {saved.last_run_at && (
          <>
            {" "}
            Last check on the schedule: <Time value={saved.last_run_at} />
          </>
        )}
      </p>
      {refused && (
        <ErrorSummary title="The schedule was not saved.">
          <p>{refused.message}</p>
          {refused.hint && <p>{refused.hint}</p>}
        </ErrorSummary>
      )}
      <Check label="Check files on a schedule" checked={draft.enabled} onChange={(enabled) => change({ enabled })} />
      <Field label="How often" hint={`Read in the time zone ${timezone}.`}>
        {(control) => (
          <select {...control} value={draft.when} onChange={(e) => change({ when: e.currentTarget.value })}>
            {PRESETS.map((p) => (
              <option key={p.value} value={p.value}>
                {p.label}
              </option>
            ))}
            <option value="cron">On a cron expression</option>
          </select>
        )}
      </Field>
      {draft.when === "cron" && (
        <FormField
          ref={cron}
          label="Cron expression"
          hint="Five fields: minute, hour, day of month, month, day of week. For example, 30 2 * * 0 is 02:30 every Sunday."
          className="tc"
          autoComplete="off"
          spellCheck={false}
          value={draft.cron}
          error={cronError}
          onChange={(e) => change({ cron: e.currentTarget.value })}
        />
      )}
      <div className="form-actions">
        <button type="submit" disabled={busy} aria-busy={busy || undefined}>
          Save the schedule
        </button>
      </div>
      <p className="settings-said" role="status">
        {said}
      </p>
    </form>
  );
}
