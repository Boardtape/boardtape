// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The tracklist half of the Ingest screen (work package 5.5; ING-6 to ING-11,
// ING-13, ARC-4). A tracklist arrives from the bookmarklet in the page's
// address (lib/handoff.ts: taken out of the address at once, inflated only up
// to 2 MiB and held to the parser's limits, ING-6), or is dropped, picked or
// pasted; when the bookmarklet fell back to a download, the screen says why
// and points at the file first and the paste box second (ING-7). The server's
// preview route reads it and says what it holds, row by row, and the chapters
// it gives (ING-8), and which performance it is for; when it names none, or
// one not in the library, the operator picks a performance or enters its
// recording's address (ING-9). A tracklist that cannot be read says which
// limit or rule it broke (ING-10). Nothing is stored or queued until the
// operator confirms, and the server checks the draft again then (ING-11). The
// draft is kept in the tab's session storage, so a submission that fails
// because the session ended, or the server did not answer, keeps it, and
// signing in again brings it back (ING-13). A performance's page opens the
// screen at ingest/attach/<id>, with that performance chosen (ARC-4). When the
// tracklist would replace the performance's active one but give fewer
// chapters, the preview says so with both counts, and the operator confirms by
// choosing which stays active (SET-2); a confirm the server refuses because
// the active tracklist changed meanwhile previews the draft again and asks anew.
//
// Every string of a tracklist is shown as text, never as markup.

import { useCallback, useEffect, useEffectEvent, useRef, useState, type ReactNode } from "react";

import type {
  DraftRow,
  DraftTracklist,
  ErrorResponse,
  FewerChapters,
  FewerChaptersAnswer,
  JobDetail,
  PerformanceSummary,
  TracklistTarget,
} from "../../api/schema";
import { DataTable, type Column } from "../../components/DataTable";
import { ErrorSummary, FormField } from "../../components/FormField";
import { StatusBadge } from "../../components/StatusBadge";
import {
  HandoffError,
  MAX_BYTES,
  pendingHandoff,
  readHandoff,
  takeHandoff,
  type Handoff,
  type PasteReason,
  type Refusal,
} from "../../lib/handoff";
import { LibraryPicker } from "../../lib/LibraryPicker";
import { soleLibrary, type LibraryOut } from "../../lib/libraries";
import { formatTimecode } from "../../lib/timecode";
import { useRouter } from "../../router/context";
import { Link } from "../../router/router";
import { activityJobPath, archivePerformancePath } from "../../router/routes";
import { useFetch } from "../../session/http";
import { JobStatus } from "../activity/format";
import { isActive, kindLabel } from "../activity/jobs";
import { getPerformance, listPerformances, NO_FILTERS } from "../archive/calls";
import { performanceTitle, useOnDenied } from "../archive/performances";
import { getJob, previewTracklist, submitTracklist, type TracklistBody, type TracklistPreview, type TracklistSubmitted } from "./calls";
import { delayBeforeAsking, oneMore, type Unread } from "./polling";
import {
  EMPTY_TRACKLIST_DRAFT,
  pastedBytes,
  clearTracklistDraft,
  readTracklistDraft,
  toBase64,
  writeTracklistDraft,
  type DocumentFrom,
  type TracklistDraft,
} from "./tracklist-draft";

// How long the typing in the performance search must pause before it asks.
export const SEARCH_DELAY_MS = 250;
// How often a queued import is asked about.
export const IMPORT_POLL_MS = 1000;
// How many performances the search lists.
const SEARCH_RESULTS = 8;

// Why a tracklist did not come with the bookmarklet, in plain words: it fell
// back to a download (ING-7), or Home Assistant's sign-in dropped it (HA-11).
type FallBack = PasteReason | "unknown" | "dropped";
const FELL_BACK: Record<FallBack, string> = {
  "popup-blocked": "Your browser blocked the tab the bookmarklet tried to open, so the tracklist could not come with it.",
  "tab-closed": "The tab the bookmarklet opened was closed before the tracklist could be handed over.",
  "no-compression": "This browser cannot pack the tracklist small enough to hand it over in the address.",
  "too-long": "The tracklist is too long to hand over in the address.",
  error: "Something went wrong in the bookmarklet as it handed the tracklist over.",
  unknown: "The bookmarklet could not hand the tracklist over.",
  dropped: "You were not signed in to Home Assistant, and its sign-in page dropped the tracklist.",
};

// What a refused tracklist broke, in the operator's terms (ING-10): the same
// words as the server's refusals.
const REFUSED: Record<Refusal, string> = {
  too_large: "The tracklist is too large.",
  too_many_rows: "The tracklist has too many rows.",
  field_too_long: "A field of the tracklist is too long.",
  not_an_export: "This is not a tracklist Boardtape can read.",
  damaged: "The tracklist is damaged: it was cut short or changed on its way here.",
  invalid: "The tracklist breaks a rule Boardtape checks.",
};

const FROM: Record<DocumentFrom, string> = {
  handoff: "from the bookmarklet",
  file: "from a file",
  paste: "pasted",
};

type Refused =
  | { kind: "local"; reason: Refusal; message: string; from: DocumentFrom; filename: string | null }
  | { kind: "server"; error: ErrorResponse };

// `named` is the performance the tracklist's own recording is in, asked for
// apart when the operator chose one: null when it names none, or one in no
// performance of the library (ING-9).
type Previewed = { key: string; preview: TracklistPreview; named: number | null } | { key: string; failed: ErrorResponse };

type Chosen = { id: number; title: string; libraryId: number } | null;

type FewerChoice = FewerChaptersAnswer["choice"];

// The answer the confirm sent, and the question it answered (SET-2).
type Answered = { choice: FewerChoice; question: FewerChapters } | null;

// The server refused the confirm because the question needs asking again.
const ASK_AGAIN = new Set(["tracklist.fewer_chapters", "tracklist.active_changed"]);

function attached(d: TracklistDraft, attach: number | null): TracklistDraft {
  return attach === null ? d : { ...EMPTY_TRACKLIST_DRAFT, libraryId: d.libraryId, performanceId: attach };
}

function keyOf(d: TracklistDraft): string {
  return JSON.stringify([d.libraryId, d.document?.content ?? null, d.document?.filename ?? null, d.performanceId, d.url.trim()]);
}

function bodyOf(d: TracklistDraft, answer: FewerChaptersAnswer | null = null): TracklistBody {
  const url = d.url.trim();
  return {
    content: d.document?.content ?? null,
    filename: d.document?.filename ?? null,
    media_type: d.document?.mediaType ?? null,
    performance_id: d.performanceId,
    url: d.performanceId === null && url !== "" ? url : null,
    fewer_chapters: answer,
  };
}

function chapters(n: number): string {
  return n === 1 ? "1 chapter" : `${n} chapters`;
}

// The active tracklist a question is about, in the operator's words: its name,
// whether that name is plural, and the answer that keeps it.
function activeName(q: FewerChapters): { name: string; plural: boolean; keep: string } {
  const provider = q.active_provider === "youtube" ? "YouTube" : q.active_provider;
  switch (q.active_origin) {
    case "source_chapters":
      return { name: `the set's ${provider} chapters`, plural: true, keep: `Keep the ${provider} chapters` };
    case "source_description":
      return { name: `the timestamps in the set's ${provider} description`, plural: true, keep: "Keep the description's timestamps" };
    case "import":
      return { name: "the tracklist imported before", plural: false, keep: "Keep the tracklist imported before" };
    default:
      return { name: "the active tracklist", plural: false, keep: "Keep the active tracklist" };
  }
}

// "This tracklist gives 1 chapter; the set's YouTube chapters give 14."
function fewerChaptersText(q: FewerChapters): string {
  const active = activeName(q);
  const count = active.name.endsWith("chapters") ? String(q.active_chapters) : chapters(q.active_chapters);
  return `This tracklist gives ${chapters(q.import_chapters)}; ${active.name} ${active.plural ? "give" : "gives"} ${count}.`;
}

// A refusal of the document itself, as against a failure to answer.
function refusesDocument(error: ErrorResponse): boolean {
  return error.code.startsWith("tracklist.") || error.code.startsWith("setlist.") || error.code === "request.body_too_large";
}

export function TracklistForm({ libraries, attach }: { libraries: readonly LibraryOut[]; attach: number | null }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const { navigate } = useRouter();
  // Opened at ingest/attach/<id> (ARC-4): a fresh draft for that performance.
  const [draft, setDraft] = useState<TracklistDraft>(() => attached(readTracklistDraft(), attach));
  const [attachedTo, setAttachedTo] = useState(attach);
  if (attach !== null && attach !== attachedTo) {
    setAttachedTo(attach);
    setDraft((d) => attached(d, attach));
  }
  const [fellBack, setFellBack] = useState<FallBack | null>(null);
  const [unpacking, setUnpacking] = useState(false);
  const [refused, setRefused] = useState<Refused | null>(null);
  const [previewed, setPreviewed] = useState<Previewed | null>(null);
  const [retry, setRetry] = useState(0);
  const [pasted, setPasted] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [failure, setFailure] = useState<ErrorResponse | null>(null);
  const [submitted, setSubmitted] = useState<{ result: TracklistSubmitted; job: JobDetail | null; answered: Answered } | null>(null);
  const [chosen, setChosen] = useState<Chosen>(null);
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => writeTracklistDraft(draft), [draft]);

  const key = keyOf(draft);
  const shown = previewed && previewed.key === key ? previewed : null;
  const preview = shown && "preview" in shown ? shown.preview : null;

  // The only library needs no choosing, and the address half names it already.
  const sole = soleLibrary(libraries);
  const library = sole ?? libraries.find((l) => l.id === draft.libraryId) ?? null;
  const libraryId = library?.id ?? null;

  const startOver = useCallback((next: Partial<TracklistDraft>) => {
    setDraft((d) => ({ ...d, ...next }));
    setRefused(null);
    setFailure(null);
    setSubmitted(null);
  }, []);

  // A hand-off from the bookmarklet (ING-6, ING-7): taken from the address as
  // the page loaded, or now, if the address changed under the screen.
  const receive = useCallback(
    (handoff: Handoff) => {
      if (handoff.kind !== "tracklist") {
        setFellBack(handoff.kind === "dropped" ? "dropped" : (handoff.reason ?? "unknown"));
        return;
      }
      setFellBack(null);
      setUnpacking(true);
      readHandoff(handoff).then(
        (bytes) => {
          setUnpacking(false);
          startOver({
            document: { content: toBase64(bytes), filename: null, mediaType: "application/json", from: "handoff" },
            performanceId: null,
            url: "",
          });
        },
        (error: unknown) => {
          setUnpacking(false);
          const reason = error instanceof HandoffError ? error.reason : "damaged";
          const message = error instanceof HandoffError ? error.message : "";
          startOver({ document: null });
          setRefused({ kind: "local", reason, message, from: "handoff", filename: null });
        },
      );
    },
    [startOver],
  );

  useEffect(() => {
    const take = () => {
      takeHandoff();
      const handoff = pendingHandoff();
      if (handoff) receive(handoff);
    };
    take();
    window.addEventListener("hashchange", take);
    return () => window.removeEventListener("hashchange", take);
  }, [receive]);

  // Then the screen's own address.
  useEffect(() => {
    if (attach !== null) navigate("ingest", { replace: true, quiet: true });
  }, [attach, navigate]);

  // The chosen performance's title and library.
  const performanceId = draft.performanceId;
  useEffect(() => {
    if (performanceId === null || chosen?.id === performanceId) return;
    let current = true;
    void getPerformance(fetchFn, performanceId).then((result) => {
      if (!current) return;
      if (result.ok) {
        const p = result.data;
        setChosen({ id: p.id, title: performanceTitle(p), libraryId: p.library.id });
        setDraft((d) => (d.performanceId === p.id && d.libraryId !== p.library.id ? { ...d, libraryId: p.library.id } : d));
      } else if (result.denied) {
        onDenied();
      } else if (result.status === 404) {
        setDraft((d) => (d.performanceId === performanceId ? { ...d, performanceId: null } : d));
      }
    });
    return () => {
      current = false;
    };
  }, [performanceId, chosen, fetchFn, onDenied]);

  const chooseLibrary = useCallback((id: number | null) => {
    setDraft((d) => (d.libraryId === id ? d : { ...d, libraryId: id, performanceId: null }));
  }, []);

  // The server's preview of the draft, again whenever it changes (ING-8).
  useEffect(() => {
    if (draft.document === null || libraryId === null || submitted) return;
    let current = true;
    const asked = keyOf(draft);
    // With a performance chosen, also what the tracklist names by itself, so
    // the preview can say when the two differ. It stores nothing either.
    const naming =
      draft.performanceId === null
        ? Promise.resolve(null)
        : previewTracklist(fetchFn, libraryId, { ...bodyOf(draft), performance_id: null, url: null }).then((named) =>
            named.ok && named.data.tracklists.some((t) => t.recording !== null) ? (named.data.target.performance?.id ?? null) : null,
          );
    void Promise.all([naming, previewTracklist(fetchFn, libraryId, bodyOf(draft))]).then(([named, result]) => {
      if (!current) return;
      if (result.ok) {
        setPreviewed({ key: asked, preview: result.data, named });
      } else if (result.denied) {
        onDenied();
      } else if (refusesDocument(result.error)) {
        setPreviewed(null);
        setRefused({ kind: "server", error: result.error });
        setDraft((d) => ({ ...d, document: null }));
      } else {
        setPreviewed({ key: asked, failed: result.error });
      }
    });
    return () => {
      current = false;
    };
  }, [draft, libraryId, submitted, retry, fetchFn, onDenied]);

  // A queued import, followed until it has run. A request that fails is asked
  // again too, more slowly (polling.ts, #507).
  const importJob = submitted?.job ?? null;
  const importId = submitted?.result.job.id ?? null;
  const settled = importJob !== null && !isActive(importJob.status);
  const [unread, setUnread] = useState<Unread | null>(null);
  const failures = unread !== null && unread.id === importId ? unread.times : 0;
  useEffect(() => {
    if (importId === null || settled) return;
    let current = true;
    const delay = importJob === null && failures === 0 ? 0 : delayBeforeAsking(IMPORT_POLL_MS, failures);
    const timer = window.setTimeout(() => {
      void getJob(fetchFn, importId).then((result) => {
        if (!current) return;
        if (result.ok) {
          setUnread(null);
          setSubmitted((s) => (s && s.result.job.id === importId ? { ...s, job: result.data } : s));
        } else if (result.denied) onDenied();
        else setUnread((u) => oneMore(u, importId));
      });
    }, delay);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [importId, importJob, settled, failures, fetchFn, onDenied]);

  const take = (bytes: Uint8Array, from: DocumentFrom, filename: string | null, mediaType: string | null) => {
    setFellBack(null);
    setPreviewed(null);
    startOver({ document: { content: toBase64(bytes), filename, mediaType, from } });
  };

  const refuseLocally = (reason: Refusal, message: string, from: DocumentFrom, filename: string | null) => {
    setPreviewed(null);
    startOver({ document: null });
    setRefused({ kind: "local", reason, message, from, filename });
  };

  const readFile = async (file: File) => {
    const filename = file.name.slice(0, 255) || null;
    if (file.size > MAX_BYTES) {
      refuseLocally("too_large", `It is ${file.size.toLocaleString("en-GB")} bytes, and the limit is 2 MiB.`, "file", filename);
      return;
    }
    let bytes: Uint8Array;
    try {
      bytes = new Uint8Array(await file.arrayBuffer());
    } catch {
      refuseLocally("damaged", "The browser could not read the file.", "file", filename);
      return;
    }
    take(bytes, "file", filename, file.type ? file.type.slice(0, 255) : null);
  };

  const readPasted = () => {
    const bytes = pastedBytes(pasted);
    if (pasted.trim() === "") return;
    if (bytes.byteLength > MAX_BYTES) {
      refuseLocally("too_large", `It is ${bytes.byteLength.toLocaleString("en-GB")} bytes, and the limit is 2 MiB.`, "paste", null);
      return;
    }
    take(bytes, "paste", null, null);
  };

  // A file dropped anywhere on the screen is the tracklist (ING-7, #510). The
  // fall-back's texts say "drop it on this page", and a drop that nothing
  // cancels makes the browser open the file in place of Boardtape. So the
  // window listens, not the box. A drag that carries no file, such as text
  // dragged into a field, is left to the browser.
  const readDropped = useEffectEvent((file: File) => void readFile(file));
  useEffect(() => {
    const carriesFile = (event: DragEvent) => event.dataTransfer?.types.includes("Files") ?? false;
    const over = (event: DragEvent) => {
      if (!carriesFile(event)) return;
      event.preventDefault(); // without it the browser never sends the drop
      if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
      setDragging(true);
    };
    // Leaving one element for another is followed by the next dragover at once.
    const leave = (event: DragEvent) => {
      if (event.relatedTarget === null) setDragging(false);
    };
    const drop = (event: DragEvent) => {
      if (!carriesFile(event)) return;
      event.preventDefault();
      setDragging(false);
      const file = event.dataTransfer?.files[0];
      if (file) readDropped(file);
    };
    window.addEventListener("dragover", over);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragover", over);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", drop);
    };
  }, []);

  const discard = () => {
    setPreviewed(null);
    setPasted("");
    setChosen(null);
    setFellBack(null);
    // Gone from the tab's storage at once, so a reload cannot bring it back.
    clearTracklistDraft();
    startOver({ ...EMPTY_TRACKLIST_DRAFT, libraryId: draft.libraryId });
  };

  const submit = async (choice: FewerChoice | null = null) => {
    if (libraryId === null || !draft.document || submitting) return;
    const question = preview?.fewer_chapters ?? null;
    const answered: Answered = choice !== null && question !== null ? { choice, question } : null;
    setFailure(null);
    setSubmitting(true);
    const answer = answered ? { choice: answered.choice, active_tracklist_id: answered.question.active_tracklist_id } : null;
    const result = await submitTracklist(fetchFn, libraryId, bodyOf(draft, answer));
    setSubmitting(false);
    if (result.ok) {
      setSubmitted({ result: result.data, job: null, answered });
      setPreviewed(null);
      setPasted("");
      setChosen(null);
      // Confirmed: gone from the tab's storage, so a reload cannot send it again.
      clearTracklistDraft();
      setDraft({ ...EMPTY_TRACKLIST_DRAFT, libraryId });
    } else if (result.denied) {
      // The draft stays in session storage; signing in again brings it back (ING-13).
      onDenied();
    } else {
      setFailure(result.error);
      // SET-2: what the operator answered no longer holds; preview again and ask anew.
      if (ASK_AGAIN.has(result.error.code)) setRetry((n) => n + 1);
    }
  };

  return (
    <section className="ingest-tracklist" aria-labelledby="ingest-tracklist-heading">
      <h2 id="ingest-tracklist-heading">Attach a tracklist</h2>
      <p className="ingest-lead">
        A tracklist from the Boardtape bookmarklet, or a CUE sheet. It can go to a recording in the library, or bring a
        new one: give the recording&apos;s address, and Boardtape adds it with the tracklist. You see what was found before
        anything is stored.
      </p>

      {fellBack && <FellBack reason={fellBack} />}
      {unpacking && (
        <p role="status" className="ingest-reading">
          Reading the tracklist from the bookmarklet.
        </p>
      )}
      {refused && <RefusedView refused={refused} />}

      {sole === null && (
        <LibraryPicker
          id="ingest-tracklist-library"
          label="Library for the tracklist"
          libraries={libraries}
          value={libraryId}
          onChange={chooseLibrary}
          // Nothing is submitted here: a tracklist that was read waits for the choice.
          error={draft.document && libraryId === null ? "Choose the library the tracklist is for." : undefined}
        />
      )}

      <div className="ingest-drop" data-dragging={dragging ? "" : undefined}>
        <div className="field">
          <label htmlFor="ingest-tracklist-file">Tracklist file</label>
          <p id="ingest-tracklist-file-hint" className="field-hint">
            Drop the file anywhere on this page, or choose it: the .json file the bookmarklet downloads, or a .cue file. At most 2 MiB.
          </p>
          <input
            ref={fileInput}
            id="ingest-tracklist-file"
            type="file"
            accept=".json,.cue,application/json,application/x-cue,text/x-cue"
            aria-describedby="ingest-tracklist-file-hint"
            onChange={(e) => {
              const file = e.currentTarget.files?.[0];
              e.currentTarget.value = "";
              if (file) void readFile(file);
            }}
          />
        </div>
      </div>

      <div className="field ingest-paste">
        <label htmlFor="ingest-tracklist-paste">Or paste the tracklist</label>
        <p id="ingest-tracklist-paste-hint" className="field-hint">
          What the bookmarklet copied, or the text of a CUE sheet.
        </p>
        <textarea
          id="ingest-tracklist-paste"
          aria-describedby="ingest-tracklist-paste-hint"
          spellCheck={false}
          rows={4}
          value={pasted}
          onChange={(e) => setPasted(e.currentTarget.value)}
        />
        <p>
          <button type="button" onClick={readPasted} disabled={pasted.trim() === ""}>
            Read the pasted tracklist
          </button>
        </p>
      </div>

      {draft.document && (
        <div className="ingest-preview" role="region" aria-labelledby="ingest-tracklist-preview-heading" aria-busy={!shown || undefined}>
          <h3 id="ingest-tracklist-preview-heading">The tracklist</h3>
          <p className="ingest-from">
            {draft.document.filename ? `${draft.document.filename}, ` : "A tracklist "}
            {FROM[draft.document.from]}.
          </p>
          {libraryId === null && <p role="status">Choose the library it is for.</p>}
          {libraryId !== null && !shown && <p role="status">Reading the tracklist.</p>}
          {shown && "failed" in shown && (
            <ErrorSummary title="The tracklist could not be read just now.">
              <p>{shown.failed.message}</p>
              {shown.failed.hint && <p>{shown.failed.hint}</p>}
              <p>
                <button type="button" onClick={() => setRetry((n) => n + 1)}>
                  Try again
                </button>
              </p>
            </ErrorSummary>
          )}
          {preview && (
            <>
              {preview.tracklists.map((tracklist, index) => (
                <TracklistView key={index} tracklist={tracklist} index={index} count={preview.tracklists.length} />
              ))}
              <TargetView
                target={preview.target}
                asks={preview.fewer_chapters !== null}
                named={shown && "preview" in shown ? shown.named : null}
                draft={draft}
                chosen={chosen}
                library={library}
                onChoose={(p) => {
                  setChosen({ id: p.id, title: performanceTitle(p), libraryId: p.library.id });
                  startOver({ performanceId: p.id, url: "" });
                }}
                onAddress={(url) => {
                  setChosen(null);
                  startOver({ performanceId: null, url });
                }}
                onClear={() => {
                  setChosen(null);
                  startOver({ performanceId: null, url: "" });
                }}
              />
            </>
          )}
          {failure && (
            <ErrorSummary title="The tracklist was not attached.">
              <p>{failure.message}</p>
              {failure.hint && <p>{failure.hint}</p>}
              <p>The tracklist is still here: try again when you are ready.</p>
            </ErrorSummary>
          )}
          {preview?.fewer_chapters ? (
            <FewerChaptersView question={preview.fewer_chapters} submitting={submitting} onChoose={(c) => void submit(c)} onDiscard={discard} />
          ) : (
            <p className="ingest-actions">
              <button
                type="button"
                className="primary"
                onClick={() => void submit()}
                disabled={!preview || !canSubmit(preview.target)}
                // Marked as disabled while it is sent, so that it keeps the focus (UI-3).
                aria-disabled={submitting || undefined}
              >
                {submitting ? "Attaching" : submitLabel(preview?.target ?? null)}
              </button>
              <button type="button" onClick={discard}>
                Discard
              </button>
            </p>
          )}
        </div>
      )}

      {submitted && (
        <SubmittedView
          submitted={submitted.result}
          job={submitted.job}
          answered={submitted.answered}
          unread={failures > 0 && !settled}
        />
      )}
    </section>
  );
}

function canSubmit(target: TracklistTarget): boolean {
  return target.performance !== null || target.adds_recording !== null;
}

function submitLabel(target: TracklistTarget | null): string {
  if (target?.performance) return `Attach to ${performanceTitle(target.performance)}`;
  if (target?.adds_recording) return "Add the recording and attach the tracklist";
  return "Attach the tracklist";
}

// SET-2: the tracklist would replace the active one but give fewer chapters.
// Both counts, then the confirm is the operator's answer: keep the active
// tracklist, or use this one. Either way this one is stored.
function FewerChaptersView({
  question,
  submitting,
  onChoose,
  onDiscard,
}: {
  question: FewerChapters;
  submitting: boolean;
  onChoose(choice: FewerChoice): void;
  onDiscard(): void;
}) {
  const active = activeName(question);
  return (
    <div className="ingest-fewer" role="group" aria-labelledby="ingest-fewer-heading" aria-describedby="ingest-fewer-counts">
      <h4 id="ingest-fewer-heading">Fewer chapters than the set has now</h4>
      <p id="ingest-fewer-counts" role="status">
        {fewerChaptersText(question)}
      </p>
      <p>
        {active.keep}, or use this tracklist? Either way this tracklist is stored, and <em>Make active</em> on the
        set's page can switch later.
      </p>
      <p className="ingest-actions">
        <button type="button" className="primary" onClick={() => onChoose("keep_active")} aria-disabled={submitting || undefined}>
          {submitting ? "Attaching" : active.keep}
        </button>
        <button type="button" onClick={() => onChoose("use_import")} aria-disabled={submitting || undefined}>
          Use this tracklist
        </button>
        <button type="button" onClick={onDiscard}>
          Discard
        </button>
      </p>
    </div>
  );
}

// Why the bookmarklet fell back (ING-7): the downloaded file first, the paste
// box second, since the copy usually fails once a tab was opened.
function FellBack({ reason }: { reason: FallBack }) {
  if (reason === "dropped") {
    return (
      <div className="ingest-fell-back" role="status">
        <p className="ingest-fell-back-title">The tracklist did not come with the bookmarklet.</p>
        <p>{FELL_BACK.dropped}</p>
        <p>
          <strong>Click the bookmarklet again</strong> on the tracklist&rsquo;s page, now that you are signed in.
        </p>
        <p>If the bookmarklet downloaded a file, you can drop it on this page or choose it below instead.</p>
      </div>
    );
  }
  return (
    <div className="ingest-fell-back" role="status">
      <p className="ingest-fell-back-title">The tracklist did not come with the bookmarklet.</p>
      <p>{FELL_BACK[reason]}</p>
      <p>
        <strong>Use the file it downloaded:</strong> drop it on this page or choose it below. It is a .json file in
        your downloads.
      </p>
      <p>
        If the bookmarklet also copied the tracklist, you can paste it in the box below instead. The copy often fails
        once the bookmarklet has opened a tab, so the file is the surer way.
      </p>
      {reason === "popup-blocked" && (
        <p>
          Or click the bookmarklet again on the tracklist's page, and if it asks which recording the tracklist is for,
          answer at once: if you take long, the browser blocks the tab.
        </p>
      )}
    </div>
  );
}

// A tracklist that was not read, and the limit or rule it broke (ING-10). A
// hand-off refused says nothing of the file the bookmarklet downloaded: the
// two can differ.
function RefusedView({ refused }: { refused: Refused }) {
  if (refused.kind === "server") {
    return (
      <ErrorSummary title="The tracklist was not read.">
        <p>{refused.error.message}</p>
        {refused.error.hint && <p>{refused.error.hint}</p>}
      </ErrorSummary>
    );
  }
  const what =
    refused.from === "handoff"
      ? "The tracklist from the bookmarklet was not read."
      : refused.filename
        ? `${refused.filename} was not read.`
        : "The tracklist was not read.";
  return (
    <ErrorSummary title={what}>
      <p>
        {REFUSED[refused.reason]} {refused.message}
      </p>
      {refused.from === "handoff" && (
        <p>If the bookmarklet downloaded a file as well, try that: drop it on this page or choose it below.</p>
      )}
    </ErrorSummary>
  );
}

function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="ingest-row">
      <dt>{term}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function recordingText(r: DraftTracklist["recording"]): string {
  if (!r) return "None named";
  return r.url ?? `${r.id} (${r.source})`;
}

function startText(ms: number | null): string | null {
  return ms === null ? null : formatTimecode(ms / 1000);
}

// What the chapter plan does with a row (ING-8): it starts a chapter, it is
// merged into one and why, or it is skipped and why.
function RowStatus({ row }: { row: DraftRow }) {
  if (row.status === "chapter") {
    return <StatusBadge tone="success">{row.chapter !== null ? `Chapter ${row.chapter}` : "Chapter"}</StatusBadge>;
  }
  if (row.status === "merged") {
    const why =
      row.merged_because === "with"
        ? "played with the row before"
        : row.merged_because === "same_time" && row.merged_into !== null
          ? `same time as row ${row.merged_into + 1}`
          : null;
    return (
      <>
        <StatusBadge tone="neutral">Merged</StatusBadge>{" "}
        <span className="ingest-row-detail">
          {row.chapter !== null ? `into chapter ${row.chapter}` : "into the chapter before"}
          {why ? `: ${why}` : ""}
        </span>
      </>
    );
  }
  if (row.status === "skipped") {
    return (
      <>
        <StatusBadge tone="warning">Skipped</StatusBadge>{" "}
        <span className="ingest-row-detail">{row.skip_reason ?? "no reason given"}</span>
      </>
    );
  }
  return <StatusBadge tone="neutral">{row.status}</StatusBadge>;
}

const ROW_COLUMNS: Column<DraftRow>[] = [
  { key: "row", header: "Row", cell: (r) => r.position + 1, numeric: true },
  { key: "number", header: "No.", cell: (r) => r.number ?? "" },
  { key: "timecode", header: "Timecode", cell: (r) => r.timecode ?? "None", numeric: true },
  { key: "artist", header: "Artist", cell: (r) => r.artist ?? "" },
  { key: "title", header: "Title", cell: (r) => r.title ?? "" },
  { key: "plan", header: "In the chapters", cell: (r) => <RowStatus row={r} /> },
  {
    key: "warnings",
    header: "Warnings",
    cell: (r) =>
      r.warnings.length === 0 ? (
        ""
      ) : (
        <ul className="ingest-warnings">
          {r.warnings.map((w, i) => (
            <li key={i}>{w}</li>
          ))}
        </ul>
      ),
  },
];

// One tracklist the draft holds (ING-8): its provider, set title, performer
// and recording, its rows, and the chapters they give.
function TracklistView({ tracklist: t, index, count }: { tracklist: DraftTracklist; index: number; count: number }) {
  const plan = t.plan;
  return (
    <div className="ingest-tracklist-found">
      {count > 1 && <h4>{index === 0 ? "Tracklist 1, the one made active" : `Tracklist ${index + 1}`}</h4>}
      <dl className="ingest-details">
        <Fact term="Provider">{t.provider}</Fact>
        <Fact term="Set title">{t.title ?? "Not given"}</Fact>
        <Fact term="Performer">{t.performer ?? "Not given"}</Fact>
        <Fact term="Recording it names">{recordingText(t.recording)}</Fact>
        <Fact term="Rows">
          <span className="tc">{t.row_count}</span>
        </Fact>
        <Fact term="Chapters">
          {plan.available ? <span className="tc">{plan.chapters.length}</span> : `None: ${plan.reason ?? "it gives no chapters"}`}
        </Fact>
      </dl>
      {/* The first is the one made active, whose performer is credited (PUB-5, #617). */}
      {index === 0 && t.performer === null && (
        <p className="ingest-note">
          This tracklist names no performer. Unless you have set one yourself, the set is credited to the recording&apos;s
          uploader, often a channel&apos;s name. You can change that on the performance&apos;s page.
        </p>
      )}
      {plan.available && plan.duration_ms === null && (
        <p className="ingest-note">
          The recording's length is not known yet, so rows past its end are found only once it is.
        </p>
      )}
      <DataTable
        caption={count > 1 ? `The rows of tracklist ${index + 1}` : "The rows"}
        columns={ROW_COLUMNS}
        rows={t.rows}
        rowKey={(r) => r.position}
        empty="No rows."
      />
      {plan.available && plan.chapters.length > 0 && (
        <p className="ingest-note">
          The first chapter starts at <span className="tc">{startText(plan.chapters[0].start_ms)}</span>, the last at{" "}
          <span className="tc">{startText(plan.chapters[plan.chapters.length - 1].start_ms)}</span>.
        </p>
      )}
    </div>
  );
}

interface TargetViewProps {
  target: TracklistTarget;
  // Whether the screen asks which tracklist stays active (SET-2).
  asks: boolean;
  named: number | null;
  draft: TracklistDraft;
  chosen: Chosen;
  library: LibraryOut | null;
  onChoose(performance: PerformanceSummary): void;
  onAddress(url: string): void;
  onClear(): void;
}

// The performance the tracklist is for (ING-9): the one it names or the
// operator chose, the recording the import adds, or a choice to make.
function TargetView({ target, asks, named, draft, chosen, library, onChoose, onAddress, onClear }: TargetViewProps) {
  const [choosing, setChoosing] = useState(false);
  const found = target.performance !== null || target.adds_recording !== null;
  const open = choosing || !found;
  const picked = draft.performanceId !== null || draft.url.trim() !== "";
  return (
    <div className="ingest-target">
      <h4>The performance it is for</h4>
      {target.performance && (
        <p>
          {draft.performanceId !== null ? "You chose " : "It is for "}
          <Link to={archivePerformancePath(target.performance.id)}>
            {chosen?.id === target.performance.id ? chosen.title : performanceTitle(target.performance)}
          </Link>
          {library ? `, in ${library.name}` : ""}.{asks ? "" : " Its chapters are published again with this tracklist."}
        </p>
      )}
      {target.performance && draft.performanceId !== null && named !== null && named !== target.performance.id && (
        <p className="ingest-mismatch">
          This tracklist names a different recording from the performance you chose.
        </p>
      )}
      {target.adds_recording && (
        <p>
          The recording is not in {library?.name ?? "the library"} yet. Attaching the tracklist adds it:{" "}
          <span className="ingest-value">{recordingText(target.adds_recording)}</span>.
        </p>
      )}
      {target.reason && (
        <p className="ingest-refusal" role="alert">
          {target.reason} Choose the performance it is for, or enter the address of its recording, such as a
          YouTube video&apos;s.
        </p>
      )}
      {picked && (
        <p>
          <button type="button" onClick={onClear}>
            Clear my choice
          </button>
        </p>
      )}
      {!open && (
        <p>
          <button type="button" onClick={() => setChoosing(true)}>
            Choose another performance
          </button>
        </p>
      )}
      {open && library && <Chooser library={library} onChoose={onChoose} onAddress={onAddress} initialUrl={draft.url} />}
    </div>
  );
}

function Chooser({
  library,
  onChoose,
  onAddress,
  initialUrl,
}: {
  library: LibraryOut;
  onChoose(performance: PerformanceSummary): void;
  onAddress(url: string): void;
  initialUrl: string;
}) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [search, setSearch] = useState("");
  const [found, setFound] = useState<PerformanceSummary[] | null>(null);
  const [address, setAddress] = useState(initialUrl);
  const [addressError, setAddressError] = useState<string | undefined>();

  useEffect(() => {
    let current = true;
    const timer = window.setTimeout(() => {
      void listPerformances(fetchFn, { ...NO_FILTERS, search, libraryId: library.id }).then((result) => {
        if (!current) return;
        if (result.ok) setFound(result.data.items.slice(0, SEARCH_RESULTS));
        else if (result.denied) onDenied();
        else setFound([]);
      });
    }, SEARCH_DELAY_MS);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [search, library.id, fetchFn, onDenied]);

  return (
    <div className="ingest-chooser">
      <FormField
        label="Find a performance"
        type="search"
        autoComplete="off"
        hint={`By its title or performer, in ${library.name}.`}
        value={search}
        onChange={(e) => setSearch(e.currentTarget.value)}
      />
      <div aria-live="polite">
        {found !== null && found.length === 0 && <p>No performance in {library.name} matches.</p>}
        {found !== null && found.length > 0 && (
          <ul className="ingest-found">
            {found.map((p) => (
              <li key={p.id}>
                <button type="button" onClick={() => onChoose(p)}>
                  Choose <span className="visually-hidden">performance </span>
                  {performanceTitle(p)}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
      <form
        className="ingest-chooser-address"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          const url = address.trim();
          if (url === "") {
            setAddressError("Enter the address of the recording the tracklist is for.");
            return;
          }
          setAddressError(undefined);
          onAddress(url);
        }}
      >
        <FormField
          label="Or the address of its recording"
          type="url"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          hint="The page the recording plays on, such as a YouTube video's address. If it is not in the library yet, attaching the tracklist adds it."
          value={address}
          error={addressError}
          onChange={(e) => setAddress(e.currentTarget.value)}
        />
        <p>
          <button type="submit">Use this address</button>
        </p>
      </form>
    </div>
  );
}

// What confirming did: the import job, and the performance (ING-12); and,
// when the operator kept the active tracklist (SET-2), that it stays. The
// words before the job name no state: the status beside it is live, and they
// are written once.
// `unread`: the import's state could not be read just now, and is asked for again.
function SubmittedView({
  submitted,
  job,
  answered,
  unread,
}: {
  submitted: TracklistSubmitted;
  job: JobDetail | null;
  answered: Answered;
  unread: boolean;
}) {
  const current = job ?? submitted.job;
  const kept = answered?.choice === "keep_active" ? activeName(answered.question) : null;
  const performance = submitted.target.performance;
  const performanceId = performance?.id ?? current.performance_id;
  return (
    <div className="ingest-added" role="region" aria-labelledby="ingest-tracklist-submitted-heading">
      <h3 id="ingest-tracklist-submitted-heading">Tracklist sent</h3>
      <div role="status">
        <p>
          {submitted.queued ? "Its job: " : "It was sent before: "}
          <Link to={activityJobPath(current.id)}>{kindLabel(current.kind)}</Link> <JobStatus status={current.status} />
        </p>
        {unread && (
          <p>
            Its state could not be read just now, so what is shown may be out of date. Boardtape asks again by itself
            until the import has run.
          </p>
        )}
        {performanceId !== null && (
          <p>
            For <Link to={archivePerformancePath(performanceId)}>{performance ? performanceTitle(performance) : `performance ${performanceId}`}</Link>.
            {current.status === "succeeded" && !kept && " Its chapters are being published again."}
          </p>
        )}
        {kept && (
          <p>
            {kept.name[0].toUpperCase() + kept.name.slice(1)} {kept.plural ? "stay" : "stays"} active, and nothing is
            published again. This tracklist is stored beside {kept.plural ? "them" : "it"}: <em>Make active</em> on the
            set's page switches to it.
          </p>
        )}
        {current.status === "failed" && current.error && (
          <p>
            {current.error.message}
            {current.error.hint && ` ${current.error.hint}`}
          </p>
        )}
        <p>
          <Link to="activity">Follow it in Activity</Link>
        </p>
      </div>
    </div>
  );
}
