// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Subscribing to a playlist or a channel from its preview, ING-4's second
// action (work package 6.4). The operator chooses how often it runs, a preset
// or a cron expression, and sees its next three run times at once (SUB-1); how
// far back its first run goes, new items only by default (SUB-2, PD-7); and an
// optional filter on the item title (SUB-7). The count of what subscribing
// queues now is shown before confirmation, for every choice (SUB-2, ING-4).
// The server checks the schedule and counts on the preview's listing; nothing
// is stored until the operator presses Subscribe. Where the listing was cut off
// and the choice reaches past it, the count is "or more". A library already
// subscribed to the listing is told so, with a link to that subscription in
// Settings, before it subscribes and when subscribing is refused.

import { useEffect, useId, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";

import type { ErrorResponse } from "../../api/schema";
import { ErrorSummary, FormField } from "../../components/FormField";
import type { LibraryOut } from "../../lib/libraries";
import { Link } from "../../router/router";
import { settingsSectionPath, settingsSubscriptionPath } from "../../router/routes";
import { fieldError, useFetch } from "../../session/http";
import { Time } from "../../components/Time";
import { useOnDenied } from "../archive/performances";
import {
  checkSchedule,
  estimateSubscription,
  subscribe,
  type IngestPreview,
  type ScheduleOut,
  type SubscriptionEstimate,
  type SubscriptionOut,
} from "./calls";
import {
  BACKFILLS,
  browserTimeZone,
  choiceOf,
  draftErrors,
  hasErrors,
  newDraft,
  PRESETS,
  recordings,
  scheduleOf,
  type Backfill,
  type DraftErrors,
  type FilterMode,
  type ScheduleKind,
  type SubscriptionDraft,
} from "./subscription";

// How long a change must settle before the server is asked about it.
export const CHECK_DELAY_MS = 250;

type Answer<T> = { key: string; data: T } | { key: string; error: ErrorResponse };

// Ask the server about `key` once it has stopped changing; null skips asking.
function useAnswer<T>(
  key: string | null,
  ask: () => Promise<{ ok: true; data: T } | { ok: false; denied: boolean; error: ErrorResponse }>,
): Answer<T> | null {
  const onDenied = useOnDenied();
  const [answer, setAnswer] = useState<Answer<T> | null>(null);
  const latest = useRef(ask);
  useEffect(() => {
    latest.current = ask;
  });
  useEffect(() => {
    if (key === null) return;
    let current = true;
    const timer = window.setTimeout(() => {
      void latest.current().then((result) => {
        if (!current) return;
        if (result.ok) setAnswer({ key, data: result.data });
        else if (result.denied) onDenied();
        else setAnswer({ key, error: result.error });
      });
    }, CHECK_DELAY_MS);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [key, onDenied]);
  return answer !== null && answer.key === key ? answer : null;
}

interface SubscribeFormProps {
  preview: IngestPreview;
  library: LibraryOut | null;
  onSubscribed(subscription: SubscriptionOut): void;
  onCancel(): void;
}

export function SubscribeForm({ preview, library, onSubscribed, onCancel }: SubscribeFormProps) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const id = useId();
  const timezone = useMemo(() => browserTimeZone(), []);
  const [draft, setDraft] = useState<SubscriptionDraft>(newDraft);
  const [shown, setShown] = useState<DraftErrors>({});
  const [serverErrors, setServerErrors] = useState<DraftErrors>({});
  const [failure, setFailure] = useState<{ title: string; error: ErrorResponse } | null>(null);
  // Subscribing was refused: the library's subscription to this listing.
  const [refusedFor, setRefusedFor] = useState<number | "unknown" | null>(null);
  const [busy, setBusy] = useState(false);
  const cronField = useRef<HTMLInputElement>(null);
  const countField = useRef<HTMLInputElement>(null);
  const filterField = useRef<HTMLInputElement>(null);

  const errors = draftErrors(draft);
  const libraryId = preview.library_id;
  const scheduleKey = errors.cron ? null : JSON.stringify(scheduleOf(draft, timezone));
  const choiceKey = hasErrors(errors) ? null : JSON.stringify(choiceOf(draft, timezone));
  const schedule = useAnswer<ScheduleOut>(scheduleKey, () =>
    checkSchedule(fetchFn, scheduleOf(draft, timezone)),
  );
  const estimate = useAnswer<SubscriptionEstimate>(choiceKey, () =>
    estimateSubscription(fetchFn, libraryId, preview.id, choiceOf(draft, timezone)),
  );

  const change = (next: Partial<SubscriptionDraft>) => {
    setDraft((d) => ({ ...d, ...next }));
    setShown({});
    setServerErrors({});
    setFailure(null);
    setRefusedFor(null);
  };

  const scheduleError = schedule && "error" in schedule ? (fieldError(schedule.error, "cron") ?? schedule.error.message) : undefined;
  const cronError = shown.cron ?? serverErrors.cron ?? (draft.schedule === "cron" ? scheduleError : undefined);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setFailure(null);
    setRefusedFor(null);
    if (hasErrors(errors)) {
      setShown(errors);
      (errors.cron ? cronField : errors.count ? countField : filterField).current?.focus();
      return;
    }
    setBusy(true);
    const result = await subscribe(fetchFn, libraryId, preview.id, choiceOf(draft, timezone));
    setBusy(false);
    if (result.ok) {
      onSubscribed(result.data);
    } else if (result.denied) {
      onDenied();
    } else if (result.error.code === "subscription.exists") {
      // Which subscription: the estimate names it.
      const known = estimate && "data" in estimate ? estimate.data.subscribed : null;
      const asked = known ?? (await estimateSubscription(fetchFn, libraryId, preview.id, choiceOf(draft, timezone)));
      setRefusedFor(typeof asked === "number" ? asked : asked.ok && asked.data.subscribed !== null ? asked.data.subscribed : "unknown");
    } else {
      const cron = fieldError(result.error, "schedule.cron");
      if (cron) {
        setServerErrors({ cron });
        cronField.current?.focus();
      }
      setFailure({ title: "The subscription was not created.", error: result.error });
    }
  };

  const into = library ? ` to ${library.name}` : "";
  return (
    <form className="ingest-subscribe" noValidate aria-labelledby={`${id}-heading`} onSubmit={(e) => void submit(e)}>
      <h3 id={`${id}-heading`}>Subscribe{into}</h3>
      <p className="field-hint">Boardtape checks it on a schedule and adds each new recording it finds.</p>

      <fieldset className="ingest-choices">
        <legend>How often it is checked</legend>
        {PRESETS.map((p) => (
          <Choice
            key={p.value}
            name={`${id}-schedule`}
            label={p.label}
            checked={draft.schedule === p.value}
            onChange={() => change({ schedule: p.value as ScheduleKind })}
          />
        ))}
        <Choice
          name={`${id}-schedule`}
          label="On a cron expression"
          checked={draft.schedule === "cron"}
          onChange={() => change({ schedule: "cron" })}
        />
        {draft.schedule === "cron" && (
          <FormField
            ref={cronField}
            label="Cron expression"
            hint="Five fields: minute, hour, day of month, month, day of week. For example, 30 2 * * * is 02:30 every day."
            autoComplete="off"
            spellCheck={false}
            value={draft.cron}
            error={cronError}
            onChange={(e) => change({ cron: e.currentTarget.value })}
          />
        )}
        <NextRuns schedule={schedule} />
      </fieldset>

      <fieldset className="ingest-choices">
        <legend>How far back to go</legend>
        {BACKFILLS.map((b) => (
          <Choice
            key={b.value}
            name={`${id}-backfill`}
            label={b.label}
            hint={b.hint}
            checked={draft.backfill === b.value}
            onChange={() => change({ backfill: b.value as Backfill })}
          />
        ))}
        {draft.backfill === "recent" && (
          <FormField
            ref={countField}
            label="How many of the newest items"
            type="number"
            inputMode="numeric"
            min={1}
            value={draft.count}
            error={shown.count}
            onChange={(e) => change({ count: e.currentTarget.value })}
          />
        )}
      </fieldset>

      <fieldset className="ingest-choices">
        <legend>Title filter</legend>
        <FilterChoice name={`${id}-filter`} value={draft.filterMode} onChange={(filterMode) => change({ filterMode })} />
        {draft.filterMode !== "none" && (
          <FormField
            ref={filterField}
            label="Words in the title"
            hint="Looked for anywhere in the title. Capitals do not matter."
            autoComplete="off"
            value={draft.filterText}
            error={shown.filterText}
            onChange={(e) => change({ filterText: e.currentTarget.value })}
          />
        )}
      </fieldset>

      <Count estimate={estimate} pending={choiceKey !== null && estimate === null} kind={preview.kind} />

      {refusedFor !== null && (
        <ErrorSummary title={`This library is already subscribed to this ${preview.kind}.`}>
          <p>
            Nothing was changed. Its schedule, backfill and title filter are set on that subscription:{" "}
            <SubscriptionLink id={refusedFor} />
          </p>
        </ErrorSummary>
      )}

      {failure && (
        <ErrorSummary title={failure.title}>
          <p>{failure.error.message}</p>
          {failure.error.hint && <p>{failure.error.hint}</p>}
        </ErrorSummary>
      )}

      <p className="ingest-actions">
        <button type="submit" className="primary" disabled={busy} aria-busy={busy || undefined}>
          {busy ? "Subscribing" : "Subscribe"}
        </button>
        <button type="button" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
      </p>
    </form>
  );
}

function Choice({
  name,
  label,
  hint,
  checked,
  onChange,
}: {
  name: string;
  label: string;
  hint?: string;
  checked: boolean;
  onChange(): void;
}) {
  const id = useId();
  return (
    <div className="ingest-choice">
      <input
        id={id}
        type="radio"
        name={name}
        checked={checked}
        onChange={onChange}
        aria-describedby={hint ? `${id}-hint` : undefined}
      />
      <label htmlFor={id}>{label}</label>
      {hint && (
        <p id={`${id}-hint`} className="field-hint">
          {hint}
        </p>
      )}
    </div>
  );
}

const FILTERS: readonly { value: FilterMode; label: string }[] = [
  { value: "none", label: "Add every new item" },
  { value: "include", label: "Only items whose title contains some words" },
  { value: "exclude", label: "Leave out items whose title contains some words" },
];

function FilterChoice({ name, value, onChange }: { name: string; value: FilterMode; onChange(mode: FilterMode): void }) {
  return (
    <>
      {FILTERS.map((f) => (
        <Choice key={f.value} name={name} label={f.label} checked={value === f.value} onChange={() => onChange(f.value)} />
      ))}
    </>
  );
}

// SUB-1: the next three run times, as soon as the schedule can be read.
function NextRuns({ schedule }: { schedule: Answer<ScheduleOut> | null }) {
  return (
    <div className="ingest-next-runs" aria-live="polite">
      {schedule && "data" in schedule && (
        <>
          <p className="ingest-label">Next checks</p>
          <ol>
            {schedule.data.upcoming.map((at) => (
              <li key={at}>
                <Time value={at} />
              </li>
            ))}
          </ol>
          <p className="field-hint">
            Shown in this browser's time zone; the schedule is read in {schedule.data.timezone}.
          </p>
        </>
      )}
    </div>
  );
}

// A link to the library's subscription in Settings, or to the subscriptions when
// which one is not known.
function SubscriptionLink({ id }: { id: number | "unknown" }) {
  return id === "unknown" ? (
    <Link to={settingsSectionPath("subscriptions")}>find it in Settings</Link>
  ) : (
    <Link to={settingsSubscriptionPath(id)}>see the subscription in Settings</Link>
  );
}

// SUB-2, ING-4: what subscribing adds now, before confirmation.
function Count({
  estimate,
  pending,
  kind,
}: {
  estimate: Answer<SubscriptionEstimate> | null;
  pending: boolean;
  kind: string;
}) {
  let text: ReactNode = "";
  let details: string[] = [];
  if (estimate && "data" in estimate && estimate.data.subscribed !== null) {
    text = (
      <>
        This library is already subscribed to this {kind}: <SubscriptionLink id={estimate.data.subscribed} />.
      </>
    );
  } else if (estimate && "data" in estimate) {
    const e = estimate.data;
    text =
      e.would_queue === 0 && !e.at_least
        ? "Subscribing adds nothing now: only new items, as they appear."
        : `Subscribing adds ${recordings(e.would_queue, e.at_least)} now, then each new one.`;
    details = [
      e.in_library > 0 ? `${recordings(e.in_library)} in this library already` : "",
      e.live_or_upcoming > 0 ? `${e.live_or_upcoming} live or upcoming, added once ended` : "",
      e.filtered > 0 ? `${e.filtered} left out by the title filter` : "",
      e.truncated ? `it holds more than the ${e.listed.toLocaleString("en-GB")} items counted` : "",
    ].filter(Boolean);
  } else if (estimate && "error" in estimate) {
    text = `The count could not be read: ${estimate.error.message}`;
  } else if (pending) {
    text = "Counting.";
  }
  return (
    <div className="ingest-count" role="status">
      {text && <p>{text}</p>}
      {details.length > 0 && <p className="field-hint">{details.join("; ")}.</p>}
    </div>
  );
}
