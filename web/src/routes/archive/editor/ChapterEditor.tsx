// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The chapter editor, at archive/<id>/editor (work package 5.7): the active
// tracklist as rows of timecode, artist and title, each of which the operator
// can change, add, delete and move (SET-4). The rules are checked as the
// operator types, and each problem is marked on its row; saving is refused
// while any row has one, a failed save keeps every edit, and leaving the
// editor with unsaved edits asks first (SET-5). Beside
// each row is what the chapter plan does with it, and below the rows the
// chapters it gives: the server's own plan, from the preview route, so the
// operator checks the planner's answer, not a copy of it (SET-6). Saving
// stores the edit as a new tracklist, keeps the original, makes the edit
// active and queues a republish (SET-7). What a save did, or why it failed, is
// said beside the button, which keeps the focus (#530).

import "./editor.css";

import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";

import type { DraftRow, DraftTracklist, ErrorResponse, PerformanceDetail, TracklistEdited } from "../../../api/schema";
import { ConfirmDialog } from "../../../components/ConfirmDialog";
import { DataTable, type Column } from "../../../components/DataTable";
import { ErrorSummary } from "../../../components/FormField";
import { StatusBadge } from "../../../components/StatusBadge";
import { formatTimecode } from "../../../lib/timecode";
import { useUnsavedChanges } from "../../../router/context";
import { Link } from "../../../router/router";
import { activityJobPath, archivePerformancePath } from "../../../router/routes";
import { useFetch } from "../../../session/http";
import { Page } from "../../../shell/Page";
import { getPerformance } from "../calls";
import { durationText, performanceTitle, tracklistOrigin, useOnDenied } from "../performances";
import { previewEdit, readTracklist, saveEdit } from "./calls";
import {
  blankRow,
  editOf,
  moved,
  problemsOf,
  rowsOf,
  sameRows,
  type EditorRow,
  type RowProblem,
} from "./rows";

// How long the plan preview waits for typing to pause before it asks the server.
export const PREVIEW_DELAY_MS = 400;

type Loaded =
  | { kind: "loading" }
  | { kind: "loaded"; performance: PerformanceDetail; base: Base }
  | { kind: "none"; performance: PerformanceDetail }
  | { kind: "missing"; error: ErrorResponse }
  | { kind: "failed"; error: ErrorResponse };

// The tracklist the edit starts from.
interface Base {
  tracklistId: number;
  origin: string;
  rows: EditorRow[];
  durationMs: number | null;
  content: DraftTracklist;
}

// The plan the server gave for some rows, by their keys, and what each row
// said then: a problem it named holds only while its row says the same.
interface Preview {
  keys: string[];
  content: DraftTracklist;
  problems: Map<string, RowProblem>;
  said: Map<string, string>;
}

function saying(row: EditorRow): string {
  return JSON.stringify([row.timecode, row.artist, row.title, row.fromPosition]);
}

// Problems the server named, as "rows.<n>.<field>", put on the rows they were for.
function byRow(fields: readonly { field: string; message: string; code: string }[], keys: readonly string[]) {
  const found = new Map<string, RowProblem>();
  for (const f of fields) {
    const match = /^rows\.(\d+)\./.exec(f.field);
    const key = match ? keys[Number(match[1])] : undefined;
    if (key !== undefined && !found.has(key)) found.set(key, { code: f.code, message: f.message });
  }
  return found;
}

// Where the Save button stands in the window, or null while it is out of it: the
// operator has scrolled away from it.
function saveTop(saveId: string): number | null {
  const save = document.getElementById(saveId)?.getBoundingClientRect();
  return !save || save.bottom < 0 || save.top > window.innerHeight ? null : save.top;
}

// Scrolls so that the Save button stands there again, after what is above it
// grew or shrank. No browser does it by itself here: the button, and the report
// under it, would move down the window and out of it. It measures twice: WebKit
// on Linux moves the button by one more pixel in the layout after the first. What
// is left is under a pixel, which WebKit and Chromium do not scroll by.
function keepSaveAt(saveId: string, top: number): void {
  const page = document.scrollingElement;
  const save = document.getElementById(saveId);
  if (!page || !save) return;
  for (let pass = 0; pass < 2; pass++) {
    const by = save.getBoundingClientRect().top - top;
    if (Math.abs(by) >= 1) page.scrollTop += by;
  }
}

export function ChapterEditor({ performanceId }: { performanceId: number }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [loaded, setLoaded] = useState<Loaded>({ kind: "loading" });
  const [attempt, setAttempt] = useState(0);
  // After a save, the edit is the tracklist to start from.
  const [startFrom, setStartFrom] = useState<number | null>(null);
  const [rows, setRows] = useState<EditorRow[]>([]);
  // The last save, shown once the editor has moved on to the edit it made.
  const [saved, setSaved] = useState<TracklistEdited | null>(null);
  // The editor is made again for the edit a save made. The new one stands where
  // the old one did: the page keeps its place, which WebKit loses while the old
  // one goes, and the Save button takes the focus again if it had it. If the
  // button was in the window it stays where it was there, also when the new
  // editor's plan is longer than the one the old editor still showed.
  const saveId = useId();
  const place = useRef<{ top: number; save: number | null; onSave: boolean } | null>(null);
  useLayoutEffect(() => {
    const before = place.current;
    if (!before) return;
    place.current = null;
    if (before.onSave) document.getElementById(saveId)?.focus({ preventScroll: true });
    if (document.scrollingElement) document.scrollingElement.scrollTop = before.top;
    if (before.save !== null) keepSaveAt(saveId, before.save);
  }, [loaded, saveId]);

  useEffect(() => {
    let current = true;
    void (async () => {
      const performance = await getPerformance(fetchFn, performanceId);
      if (!current) return;
      if (!performance.ok) {
        if (performance.denied) onDenied();
        else setLoaded({ kind: performance.status === 404 ? "missing" : "failed", error: performance.error });
        return;
      }
      const tracklistId = startFrom ?? performance.data.tracklists.find((t) => t.is_active)?.id;
      if (tracklistId === undefined) {
        setLoaded({ kind: "none", performance: performance.data });
        return;
      }
      const detail = await readTracklist(fetchFn, performanceId, tracklistId);
      if (!current) return;
      if (!detail.ok) {
        if (detail.denied) onDenied();
        else setLoaded({ kind: "failed", error: detail.error });
        return;
      }
      const base: Base = {
        tracklistId,
        origin: detail.data.tracklist.origin,
        rows: rowsOf(detail.data.content),
        durationMs: detail.data.content.plan.duration_ms,
        content: detail.data.content,
      };
      if (startFrom !== null) {
        place.current = {
          top: document.scrollingElement?.scrollTop ?? 0,
          save: saveTop(saveId),
          onSave: document.activeElement?.id === saveId,
        };
      }
      setRows(base.rows);
      setLoaded({ kind: "loaded", performance: performance.data, base });
    })();
    return () => {
      current = false;
    };
  }, [fetchFn, performanceId, onDenied, attempt, startFrom, saveId]);

  if (loaded.kind !== "loaded") {
    const title =
      loaded.kind === "missing"
        ? "Performance not found"
        : loaded.kind === "none"
          ? `Edit chapters: ${performanceTitle(loaded.performance)}`
          : `Edit chapters of performance ${performanceId}`;
    return (
      <Page title={title} className="archive chapter-editor">
        <BackLink performanceId={performanceId} />
        {loaded.kind === "loading" && <p>Loading the tracklist.</p>}
        {loaded.kind === "missing" && <p>{loaded.error.message} It may have been removed from the archive.</p>}
        {loaded.kind === "none" && (
          <p>This performance has no tracklist to edit yet. Attach one on the Ingest screen first.</p>
        )}
        {loaded.kind === "failed" && (
          <div className="archive-failed" role="alert">
            <p>
              The tracklist could not be loaded. {loaded.error.message}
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

  // Saved, and the edit that the save made is still being loaded: the rows
  // shown are about to be replaced by its rows (#512).
  const moving = startFrom !== null && loaded.base.tracklistId !== startFrom;

  return (
    <Editor
      key={loaded.base.tracklistId}
      saveId={saveId}
      performance={loaded.performance}
      base={loaded.base}
      moving={moving}
      rows={rows}
      setRows={setRows}
      saved={saved}
      setSaved={setSaved}
      onSaved={(edited) => setStartFrom(edited.tracklist_id)}
    />
  );
}

function BackLink({ performanceId }: { performanceId: number }) {
  return (
    <p className="archive-back">
      <Link to={archivePerformancePath(performanceId)}>Back to the performance</Link>
    </p>
  );
}

interface EditorProps {
  // The Save button's id, the same when the editor is made again.
  saveId: string;
  performance: PerformanceDetail;
  base: Base;
  rows: EditorRow[];
  // The editor is moving on to the edit just saved; see ChapterEditor.
  moving: boolean;
  setRows(update: (rows: EditorRow[]) => EditorRow[]): void;
  saved: TracklistEdited | null;
  setSaved(saved: TracklistEdited | null): void;
  onSaved(saved: TracklistEdited): void;
}

// Which rows a plan is for: their keys and what they say.
function signature(rows: readonly EditorRow[]): string {
  return JSON.stringify([rows.map((r) => r.key), editOf(rows)]);
}

function Editor({ saveId, performance, base, moving, rows, setRows, saved, setSaved, onSaved }: EditorProps) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const id = useId();
  const performanceId = performance.id;

  // The plan: first the tracklist's own, then each edit's, from the server.
  const [preview, setPreview] = useState<Preview>(() => ({
    keys: base.rows.map((r) => r.key),
    content: base.content,
    problems: new Map(),
    said: new Map(base.rows.map((r) => [r.key, saying(r)])),
  }));
  const [previewState, setPreviewState] = useState<"current" | "updating" | "failed">("current");
  const latestPreview = useRef(0);
  const shownFor = useRef(signature(base.rows));

  const [saving, setSaving] = useState(false);
  const [refused, setRefused] = useState(false);
  const [saveError, setSaveError] = useState<ErrorResponse | null>(null);
  const [serverProblems, setServerProblems] = useState<Map<string, RowProblem>>(new Map());
  const [discarding, setDiscarding] = useState(false);
  const [announcement, setAnnouncement] = useState("");
  const focusNext = useRef<string | null>(null);
  // What the last save did stands under the Save button. Each answer brings it
  // into view, unless the operator has scrolled away from the button meanwhile.
  const report = useRef<HTMLDivElement>(null);
  const [answers, setAnswers] = useState(0);
  useEffect(() => {
    if (answers === 0 || saveTop(saveId) === null) return;
    report.current?.scrollIntoView?.({ block: "nearest" });
  }, [answers, saveId]);
  // The plan for the rows a save was pressed for may come after the save's
  // answer, and a refused save may mark rows: both change the height of what is
  // above the button. It then stays where it is in the window, and the report
  // with it. Only for those rows: while the operator types in a row, that row is
  // what must not move.
  const pressedFor = useRef<string | null>(null);
  const held = useRef<number | null>(null);
  useLayoutEffect(() => {
    const top = held.current;
    held.current = null;
    if (top !== null) keepSaveAt(saveId, top);
  });

  const changed = !sameRows(rows, base.rows);
  // While an edit is saved, and until the editor has moved on to it, the rows
  // cannot be changed. The saved edit's rows replace them, so what was typed
  // meanwhile was lost, under "Saved" (#512). The fields are read-only, not
  // disabled: they keep the focus, and look as they did.
  const busy = saving || moving;

  useUnsavedChanges(changed && saved === null);

  // SET-5: the rules as the operator types; then what the server named, on a
  // row the operator has not changed since.
  const problems = useMemo(() => {
    const found = problemsOf(rows, base.durationMs);
    for (const row of rows) {
      if (found.has(row.key)) continue;
      const named = preview.said.get(row.key) === saying(row) ? preview.problems.get(row.key) : undefined;
      const problem = serverProblems.get(row.key) ?? named;
      if (problem) found.set(row.key, problem);
    }
    return found;
  }, [rows, base.durationMs, preview, serverProblems]);

  // SET-6: the server's plan for the rows, once typing pauses.
  useEffect(() => {
    const keys = rows.map((r) => r.key);
    const wanted = signature(rows);
    const request = ++latestPreview.current;
    if (keys.length === 0 || wanted === shownFor.current) {
      setPreviewState("current");
      return;
    }
    setPreviewState("updating");
    const timer = window.setTimeout(() => {
      void previewEdit(fetchFn, performanceId, base.tracklistId, editOf(rows)).then((result) => {
        if (request !== latestPreview.current) return;
        if (pressedFor.current === wanted) held.current = saveTop(saveId);
        if (result.ok) {
          shownFor.current = wanted;
          setPreview({
            keys,
            content: result.data.content,
            problems: byRow(result.data.problems, keys),
            said: new Map(rows.map((r) => [r.key, saying(r)])),
          });
          setPreviewState("current");
        } else {
          // Refused because the session ended, too: the plan shown is an
          // earlier one, and the next change asks again.
          if (result.denied) onDenied();
          setPreviewState("failed");
        }
      });
    }, PREVIEW_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [rows, fetchFn, performanceId, base.tracklistId, onDenied, saveId]);

  // Focus follows a moved, added or deleted row.
  useEffect(() => {
    const target = focusNext.current;
    if (target === null) return;
    focusNext.current = null;
    const element = document.getElementById(target);
    if (element instanceof HTMLButtonElement && element.disabled) {
      const fallback = target.endsWith("-up") ? target.replace(/-up$/, "-down") : target.replace(/-down$/, "-up");
      document.getElementById(fallback)?.focus();
    } else {
      element?.focus();
    }
  });

  function update(key: string, field: "timecode" | "artist" | "title", value: string) {
    if (busy) return;
    setSaved(null);
    setRows((current) => current.map((row) => (row.key === key ? { ...row, [field]: value } : row)));
    setServerProblems((current) => {
      if (!current.has(key)) return current;
      const next = new Map(current);
      next.delete(key);
      return next;
    });
  }

  function move(index: number, by: -1 | 1) {
    const row = rows[index];
    if (!row || busy) return;
    setSaved(null);
    setRows((current) => moved(current, index, index + by));
    focusNext.current = `${id}-${row.key}-${by < 0 ? "up" : "down"}`;
    setAnnouncement(`Row ${index + 1} moved ${by < 0 ? "up" : "down"}, to row ${index + 1 + by}.`);
  }

  function remove(index: number) {
    if (busy) return;
    const next = rows[index + 1] ?? rows[index - 1];
    setSaved(null);
    setRows((current) => current.filter((_, i) => i !== index));
    focusNext.current = next ? `${id}-${next.key}-delete` : `${id}-add`;
    setAnnouncement(`Row ${index + 1} deleted.`);
  }

  function add() {
    if (busy) return;
    const row = blankRow();
    setSaved(null);
    setRows((current) => [...current, row]);
    focusNext.current = `${id}-${row.key}-timecode`;
    setAnnouncement(`Row ${rows.length + 1} added.`);
  }

  async function save() {
    if (busy || !changed) return;
    pressedFor.current = signature(rows);
    setRefused(true);
    setSaveError(null);
    if (problems.size > 0) {
      setAnswers((n) => n + 1);
      return;
    }
    const keys = rows.map((r) => r.key);
    setSaving(true);
    const result = await saveEdit(fetchFn, performanceId, base.tracklistId, editOf(rows));
    setSaving(false);
    if (result.ok) {
      setRefused(false);
      setSaved(result.data);
      setAnswers((n) => n + 1);
      onSaved(result.data);
      return;
    }
    if (result.denied) {
      onDenied();
      return;
    }
    // SET-5: the edits stay as they are.
    held.current = saveTop(saveId);
    setSaveError(result.error);
    setAnswers((n) => n + 1);
    setServerProblems(byRow(result.error.fields, keys));
  }

  function discard() {
    setRows(() => base.rows);
    setServerProblems(new Map());
    setSaveError(null);
    setRefused(false);
    setDiscarding(false);
    setAnnouncement("Your changes were discarded.");
  }

  const planRows = useMemo(() => {
    const found = new Map<string, DraftRow>();
    preview.content.rows.forEach((row, index) => {
      const key = preview.keys[index];
      if (key !== undefined) found.set(key, row);
    });
    return found;
  }, [preview]);
  const chapterStarts = useMemo(
    () => new Map(preview.content.plan.chapters.map((c) => [c.number, c.start_ms])),
    [preview],
  );
  const indexOf = useMemo(() => new Map(rows.map((row, index) => [row.key, index])), [rows]);

  const columns: Column<EditorRow>[] = [
    { key: "number", header: "Row", cell: (row) => (indexOf.get(row.key) ?? 0) + 1, numeric: true },
    {
      key: "timecode",
      header: "Timecode",
      cell: (row) => (
        // No inputMode: a phone's keypad for numbers may have no colon (#522).
        <RowInput
          id={`${id}-${row.key}-timecode`}
          label={`Timecode of row ${(indexOf.get(row.key) ?? 0) + 1}`}
          value={row.timecode}
          problem={problems.get(row.key)}
          className="tc"
          readOnly={busy}
          onChange={(value) => update(row.key, "timecode", value)}
        />
      ),
    },
    {
      key: "artist",
      header: "Artist",
      cell: (row) => (
        <RowInput
          id={`${id}-${row.key}-artist`}
          label={`Artist of row ${(indexOf.get(row.key) ?? 0) + 1}`}
          value={row.artist}
          readOnly={busy}
          onChange={(value) => update(row.key, "artist", value)}
        />
      ),
    },
    {
      key: "title",
      header: "Title",
      cell: (row) => (
        <RowInput
          id={`${id}-${row.key}-title`}
          label={`Title of row ${(indexOf.get(row.key) ?? 0) + 1}`}
          value={row.title}
          readOnly={busy}
          onChange={(value) => update(row.key, "title", value)}
        />
      ),
    },
    {
      key: "plan",
      header: "In the plan",
      cell: (row) => <PlanStatus row={planRows.get(row.key)} starts={chapterStarts} />,
    },
    {
      key: "actions",
      header: "Move or delete",
      cell: (row) => {
        const index = indexOf.get(row.key) ?? 0;
        return (
          <div className="editor-row-actions">
            <button
              id={`${id}-${row.key}-up`}
              type="button"
              aria-label={`Move row ${index + 1} up`}
              disabled={busy || index === 0}
              onClick={() => move(index, -1)}
            >
              Up
            </button>
            <button
              id={`${id}-${row.key}-down`}
              type="button"
              aria-label={`Move row ${index + 1} down`}
              disabled={busy || index === rows.length - 1}
              onClick={() => move(index, 1)}
            >
              Down
            </button>
            <button
              id={`${id}-${row.key}-delete`}
              type="button"
              aria-label={`Delete row ${index + 1}`}
              disabled={busy}
              onClick={() => remove(index)}
            >
              Delete
            </button>
          </div>
        );
      },
    },
  ];

  const invalid = rows.filter((row) => problems.has(row.key));
  const plan = preview.content.plan;

  return (
    <Page title={`Edit chapters: ${performanceTitle(performance)}`} className="archive chapter-editor">
      <BackLink performanceId={performanceId} />
      <p className="page-lead">
        Editing the tracklist from {base.content.provider} ({tracklistOrigin(base.origin)}). Saving keeps it, and
        makes your edit the active tracklist.
      </p>
      <dl className="archive-facts">
        <div className="archive-fact">
          <dt>Recording length</dt>
          <dd className="tc">
            {durationText(base.durationMs) ?? (
              <span className="archive-none">Not known yet: timecodes past the end are not marked</span>
            )}
          </dd>
        </div>
        <div className="archive-fact">
          <dt>Timecodes</dt>
          <dd>H:MM:SS, MM:SS or seconds; leave it blank for a row with no time</dd>
        </div>
      </dl>

      <section className="archive-section" aria-labelledby={`${id}-rows`} aria-busy={busy || undefined}>
        <h2 id={`${id}-rows`}>Rows</h2>
        <div className="editor-rows">
          <DataTable
            caption={`${rows.length} ${rows.length === 1 ? "row" : "rows"}, in order`}
            columns={columns}
            rows={rows}
            rowKey={(row) => row.key}
            empty="No rows. Add one, or discard your changes."
          />
        </div>
        <div className="form-actions">
          <button id={`${id}-add`} type="button" onClick={add} disabled={busy}>
            Add a row
          </button>
        </div>
      </section>

      <section
        className="archive-section editor-plan"
        aria-labelledby={`${id}-plan`}
        aria-busy={previewState === "updating" || undefined}
      >
        <h2 id={`${id}-plan`}>Chapter plan</h2>
        <p className="editor-plan-state" role="status">
          {previewState === "updating" && "Updating the plan for your changes."}
          {previewState === "failed" && "The plan could not be updated. It is shown for an earlier version of the rows."}
          {previewState === "current" && (changed ? "The plan your edit gives." : "The plan the tracklist gives now.")}
        </p>
        {!plan.available ? (
          <p className="archive-none">
            No chapters. {plan.reason} It is still published: its rows are in the CUE file as skipped, and the audio
            has no chapters.
          </p>
        ) : (
          <DataTable
            caption={`${plan.chapters.length} ${plan.chapters.length === 1 ? "chapter" : "chapters"}`}
            columns={CHAPTER_COLUMNS}
            rows={plan.chapters}
            rowKey={(c) => c.number}
            empty="No chapters."
          />
        )}
      </section>

      <div className="form-actions editor-actions">
        <button
          id={saveId}
          type="button"
          className="primary"
          onClick={() => void save()}
          // A disabled button loses the focus. From the press until the next
          // change it is only marked as one, and save() does nothing.
          disabled={!busy && !saved && (rows.length === 0 || !changed)}
          aria-disabled={busy || saved !== null || undefined}
          aria-busy={saving || undefined}
        >
          {saving ? "Saving" : "Save the edit"}
        </button>
        <button type="button" onClick={() => setDiscarding(true)} disabled={busy || !changed}>
          Discard changes
        </button>
        {!changed && !saved && <p className="editor-unchanged">No changes yet.</p>}
      </div>
      <div ref={report} className="editor-report">
        {refused && invalid.length > 0 && (
          <ErrorSummary title="The edit was not saved: correct the rows marked first.">
            <ul className="link-list">
              {invalid.map((row) => (
                <li key={row.key}>
                  <a href={`#${id}-${row.key}-timecode`}>
                    Row {(indexOf.get(row.key) ?? 0) + 1}: {problems.get(row.key)?.message}
                  </a>
                </li>
              ))}
            </ul>
          </ErrorSummary>
        )}
        {saveError && invalid.length === 0 && (
          <ErrorSummary title="The edit was not saved. Your changes are still here.">
            <p>
              {saveError.message}
              {saveError.hint && ` ${saveError.hint}`}
            </p>
          </ErrorSummary>
        )}
        {saved && (
          <div className="sheet editor-saved" role="status">
            <p>
              Saved. Your edit is now the active tracklist, and the original is kept.{" "}
              {saved.republish ? (
                <>
                  The performance will be published again:{" "}
                  <Link to={activityJobPath(saved.republish.id)}>job {saved.republish.id}</Link>.
                </>
              ) : (
                "Nothing had changed, so nothing is published again."
              )}
            </p>
          </div>
        )}
      </div>

      <p className="visually-hidden" role="status">
        {announcement}
      </p>

      <ConfirmDialog
        open={discarding}
        title="Discard your changes?"
        files="Untouched: nothing has been saved or published."
        confirmLabel="Discard changes"
        cancelLabel="Keep editing"
        onConfirm={discard}
        onCancel={() => setDiscarding(false)}
      >
        <p>The rows go back to the tracklist as it was saved.</p>
      </ConfirmDialog>
    </Page>
  );
}

const CHAPTER_COLUMNS: Column<DraftTracklist["plan"]["chapters"][number]>[] = [
  { key: "number", header: "No.", cell: (c) => c.number, numeric: true },
  { key: "start", header: "Starts at", cell: (c) => formatTimecode(c.start_ms / 1000), numeric: true },
  { key: "performer", header: "Performer", cell: (c) => c.performer },
  { key: "title", header: "Title", cell: (c) => c.title },
];

function RowInput({
  id,
  label,
  value,
  problem,
  className,
  readOnly,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  problem?: RowProblem;
  className?: string;
  readOnly?: boolean;
  onChange(value: string): void;
}) {
  const errorId = `${id}-error`;
  return (
    <div className="field editor-field" data-invalid={problem ? "" : undefined} data-code={problem?.code}>
      <label htmlFor={id} className="visually-hidden">
        {label}
      </label>
      <input
        id={id}
        className={className}
        value={value}
        readOnly={readOnly}
        autoComplete="off"
        spellCheck={false}
        aria-invalid={problem ? true : undefined}
        aria-describedby={problem ? errorId : undefined}
        onChange={(event) => onChange(event.target.value)}
      />
      {problem && (
        <p id={errorId} className="field-error">
          <span className="visually-hidden">Error: </span>
          {problem.message}
        </p>
      )}
    </div>
  );
}

// What the plan does with a row (SET-6): it starts a chapter, at its start;
// it is part of another row's chapter, and why; or it is skipped, and why.
// The badge says which, in a word; the words beside it say the rest.
function PlanStatus({ row, starts }: { row: DraftRow | undefined; starts: Map<number, number> }) {
  if (!row) return <span className="archive-none">Updating</span>;
  let badge: ReactNode;
  let detail: ReactNode = null;
  if (row.status === "chapter" && row.chapter !== null) {
    const start = starts.get(row.chapter);
    badge = <StatusBadge tone="success">{`Chapter ${row.chapter}`}</StatusBadge>;
    if (start !== undefined) {
      detail = (
        <>
          from <span className="tc">{formatTimecode(start / 1000)}</span>
        </>
      );
    }
  } else if (row.status === "merged" && row.chapter !== null) {
    const why =
      row.merged_because === "with"
        ? "played with the row before"
        : row.merged_because === "same_time" && row.merged_into !== null
          ? `same time as row ${row.merged_into + 1}`
          : null;
    badge = <StatusBadge tone="neutral">Merged</StatusBadge>;
    detail = `into chapter ${row.chapter}${why ? `: ${why}` : ""}`;
  } else if (row.status === "skipped") {
    badge = <StatusBadge tone="warning">Skipped</StatusBadge>;
    detail = row.skip_reason ?? "no reason given";
  } else {
    badge = <StatusBadge tone="neutral">{row.status}</StatusBadge>;
  }
  return (
    <span className="editor-plan-status">
      {badge}
      {detail !== null && (
        <>
          {" "}
          <span className="editor-plan-detail">{detail}</span>
        </>
      )}
    </span>
  );
}
