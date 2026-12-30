// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Ingest screen, its URL half (work package 4.7; ING-1 to ING-5, ING-12,
// ING-13). The operator pastes an address; the screen says at once which
// source recognises it and what it is (ING-2), with the library it would go
// to (LIB-4: the only library is chosen without asking, and named). Fetching
// the preview is a job of its own, shown with its progress and a Cancel
// button, and its failure is explained as Activity explains a job's (ING-3).
// Nothing is queued until the operator confirms (ING-1); a live or upcoming
// item is refused with that reason (ING-5). After confirmation the screen
// shows the performance and its jobs, with links to them (ING-12). The draft
// (address, library, preview) is kept in the tab's session storage, so that a
// submission refused because the session ended, or one the server never
// answered, leaves it on screen, and signing in again brings it back (ING-13).
// A playlist or a channel also offers Subscribe, ING-4's second action
// (SubscribeForm, work package 6.4), with its schedule, how far back it goes
// and its count before confirmation. The tracklist half of the screen, apart
// from the address (ING-1), is TracklistForm (work package 5.5): the
// bookmarklet's hand-off, a dropped, picked or pasted tracklist, its preview
// and the performance it is for; a performance's page opens it at
// ingest/attach/<id> with that performance chosen (ARC-4).

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import type { ErrorResponse, JobSummary } from "../../api/schema";
import { ErrorSummary, FormField } from "../../components/FormField";
import { insideHomeAssistant } from "../../lib/home-assistant";
import { LibraryPicker } from "../../lib/LibraryPicker";
import { useLibraries, type LibraryOut } from "../../lib/libraries";
import { useRouter } from "../../router/context";
import { Link } from "../../router/router";
import {
  activityJobPath,
  archivePerformancePath,
  INGEST_BOOKMARKLET,
  ingestAttachOf,
  settingsSectionPath,
  SETUP_LIBRARY,
} from "../../router/routes";
import { Time } from "../../components/Time";
import { fieldError, useFetch } from "../../session/http";
import { Page } from "../../shell/Page";
import { JobStatus } from "../activity/format";
import { isActive, kindLabel, progressMessage } from "../activity/jobs";
import { dateText, durationText, performanceTitle, useOnDenied } from "../archive/performances";
import { NEW_LIBRARY } from "../settings/libraries/addresses";
import {
  cancelPreview,
  confirmPreview,
  createPreview,
  getPreview,
  recognise,
  thumbnailUrl,
  type IngestAdded,
  type IngestPreview,
  type Recognition,
  type SubscriptionOut,
} from "./calls";
import { clearDraft, readDraft, writeDraft, type Draft } from "./draft";
import { delayBeforeAsking, oneMore, type Unread } from "./polling";
import { ImportForm } from "./ImportForm";
import { SubscribeForm } from "./SubscribeForm";
import { TracklistForm } from "./TracklistForm";
import { scheduleWhen } from "./subscription";

import "./ingest.css";

// How long the typing must pause before the address is recognised.
export const RECOGNISE_DELAY_MS = 250;
// How often a preview being fetched is asked about.
export const POLL_MS = 1000;

const KINDS: Record<string, string> = {
  item: "a single recording",
  playlist: "a playlist",
  channel: "a channel",
  feed: "a feed",
};

function kindText(kind: string): string {
  return KINDS[kind] ?? kind;
}

type Recognised = { url: string; result: Recognition } | { url: string; error: ErrorResponse };

export function IngestScreen() {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const libraries = useLibraries();
  const { path, navigate } = useRouter();
  const [draft, setDraft] = useState<Draft>(() => readDraft());
  const [recognised, setRecognised] = useState<Recognised | null>(null);
  const [urlError, setUrlError] = useState<string | undefined>();
  const [libraryError, setLibraryError] = useState<string | undefined>();
  const [preview, setPreview] = useState<IngestPreview | null>(null);
  // `reading`: the preview's state could not be read, which the next request
  // that succeeds takes back. Any other failure stays until the draft changes.
  const [failure, setFailure] = useState<{ title: string; error: ErrorResponse; reading?: true } | null>(null);
  const [unread, setUnread] = useState<Unread | null>(null);
  const [busy, setBusy] = useState<"preview" | "confirm" | "cancel" | null>(null);
  // With the library each went to, which is not the one chosen for the next (#513).
  const [added, setAdded] = useState<{ result: IngestAdded; preview: IngestPreview; library: LibraryOut | null } | null>(null);
  const [subscribing, setSubscribing] = useState(false);
  const [subscribed, setSubscribed] = useState<{ subscription: SubscriptionOut; library: LibraryOut | null } | null>(null);
  const urlField = useRef<HTMLInputElement>(null);
  const libraryField = useRef<HTMLSelectElement>(null);

  const list = libraries.kind === "loaded" ? libraries.libraries : [];
  // The library chosen: a stored one that no longer exists is no choice.
  const library = list.find((l) => l.id === draft.libraryId) ?? null;
  const libraryId = library?.id ?? null;

  useEffect(() => writeDraft(draft), [draft]);

  // Opened by a bookmarklet at ingest/bookmarklet: on to the screen's own address.
  useEffect(() => {
    if (path === INGEST_BOOKMARKLET) navigate("ingest", { replace: true, quiet: true });
  }, [path, navigate]);

  // Recognise the address once the typing pauses (ING-2).
  const address = draft.url.trim();
  useEffect(() => {
    if (address === "") return;
    let current = true;
    const timer = window.setTimeout(() => {
      void recognise(fetchFn, address).then((result) => {
        if (!current) return;
        if (result.ok) setRecognised({ url: address, result: result.data });
        else if (result.denied) onDenied();
        else setRecognised({ url: address, error: result.error });
      });
    }, RECOGNISE_DELAY_MS);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [address, fetchFn, onDenied]);

  // The preview the draft names, and again while its job runs. A request that
  // fails is asked again too, more slowly (polling.ts, #507).
  const previewId = draft.previewId;
  const settled = preview !== null && preview.id === previewId && !isActive(preview.job.status);
  const failures = unread !== null && unread.id === previewId ? unread.times : 0;
  useEffect(() => {
    if (previewId === null || libraryId === null || settled) return;
    let current = true;
    const delay = preview?.id === previewId || failures > 0 ? delayBeforeAsking(POLL_MS, failures) : 0;
    const timer = window.setTimeout(() => {
      void getPreview(fetchFn, libraryId, previewId).then((result) => {
        if (!current) return;
        if (result.ok) {
          setPreview(result.data);
          setUnread(null);
          setFailure((f) => (f?.reading ? null : f));
        } else if (result.denied) onDenied();
        else if (result.status === 404) setDraft((d) => ({ ...d, previewId: null }));
        else {
          setFailure({ title: "The preview could not be read.", error: result.error, reading: true });
          setUnread((u) => oneMore(u, previewId));
        }
      });
    }, delay);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [previewId, libraryId, settled, preview, failures, fetchFn, onDenied]);

  const shown = preview !== null && preview.id === previewId ? preview : null;

  const change = (next: Partial<Draft>) => {
    setDraft((d) => ({ ...d, ...next, previewId: null }));
    setPreview(null);
    setFailure(null);
    setAdded(null);
    setSubscribing(false);
    setSubscribed(null);
  };

  const onSubscribed = (subscription: SubscriptionOut) => {
    setSubscribed({ subscription, library: list.find((l) => l.id === subscription.library_id) ?? null });
    setSubscribing(false);
    setPreview(null);
    clearDraft();
    setDraft((d) => ({ ...d, url: "", previewId: null }));
  };

  const chooseLibrary = useCallback((id: number | null) => {
    setDraft((d) => (d.libraryId === id ? d : { ...d, libraryId: id, previewId: null }));
    setLibraryError(undefined);
  }, []);

  // The buttons below are marked as disabled while their request is under way,
  // not disabled, so that the one pressed keeps the focus (UI-3). A second press
  // does nothing.
  const fetchPreview = async (event?: FormEvent) => {
    event?.preventDefault();
    if (busy !== null) return;
    setFailure(null);
    const recognisedNow = recognised && "result" in recognised && recognised.url === address ? recognised.result : null;
    const noUrl = address === "" ? "Paste the address of a recording, a playlist or a channel." : undefined;
    const unknown = recognisedNow && !recognisedNow.recognised ? (recognisedNow.message ?? undefined) : undefined;
    setUrlError(noUrl ?? unknown);
    setLibraryError(libraryId === null && list.length > 0 ? "Choose the library to add it to." : undefined);
    if (noUrl || unknown) {
      urlField.current?.focus();
      return;
    }
    if (libraryId === null) {
      libraryField.current?.focus();
      return;
    }
    setBusy("preview");
    const result = await createPreview(fetchFn, libraryId, address);
    setBusy(null);
    if (result.ok) {
      setPreview(result.data);
      setAdded(null);
      setSubscribed(null);
      setSubscribing(false);
      setDraft((d) => ({ ...d, previewId: result.data.id }));
    } else if (result.denied) {
      onDenied();
    } else {
      setUrlError(fieldError(result.error, "url"));
      setFailure({ title: "The preview could not be fetched.", error: result.error });
    }
  };

  const cancel = async () => {
    if (!shown || busy !== null) return;
    setBusy("cancel");
    const result = await cancelPreview(fetchFn, shown.id);
    setBusy(null);
    if (result.ok) setPreview({ ...shown, job: result.data });
    else if (result.denied) onDenied();
    else if (result.status !== 409) setFailure({ title: "The preview could not be cancelled.", error: result.error });
  };

  const confirm = async () => {
    if (!shown || libraryId === null || busy !== null) return;
    setFailure(null);
    setBusy("confirm");
    const result = await confirmPreview(fetchFn, libraryId, shown.id);
    setBusy(null);
    if (result.ok) {
      setAdded({ result: result.data, preview: shown, library });
      setPreview(null);
      clearDraft();
      setDraft((d) => ({ ...d, url: "", previewId: null }));
    } else if (result.denied) {
      onDenied();
    } else {
      setFailure({ title: "Nothing was added.", error: result.error });
    }
  };

  return (
    <Page title="Ingest" className="ingest">
      <section className="ingest-url" aria-labelledby="ingest-url-heading">
        <h2 id="ingest-url-heading">Add from an address</h2>
        {libraries.kind === "failed" && (
          <ErrorSummary title="The libraries could not be read.">
            <p>{libraries.error.message}</p>
            {libraries.error.hint && <p>{libraries.error.hint}</p>}
          </ErrorSummary>
        )}
        {libraries.kind === "loaded" && list.length === 0 ? (
          <NoLibrary />
        ) : (
          <form className="ingest-form" noValidate onSubmit={(e) => void fetchPreview(e)}>
            <FormField
              ref={urlField}
              label="Address"
              type="url"
              inputMode="url"
              autoComplete="off"
              spellCheck={false}
              hint="The address of a recording, a playlist or a channel, such as a YouTube video's. Preview it first: nothing is added until you confirm."
              value={draft.url}
              error={urlError}
              onChange={(e) => {
                setUrlError(undefined);
                change({ url: e.currentTarget.value });
              }}
            />
            <RecognisedLine address={address} recognised={recognised} />
            <LibraryPicker
              id="ingest-library"
              label="Library"
              libraries={list}
              value={libraryId}
              onChange={chooseLibrary}
              error={libraryError}
              ref={libraryField}
            />
            <p>
              <button
                type="submit"
                className="primary"
                disabled={libraries.kind !== "loaded"}
                aria-disabled={busy === "preview" || undefined}
              >
                {busy === "preview" ? "Asking the source" : "Preview"}
              </button>
            </p>
          </form>
        )}
      </section>

      {failure && (
        <ErrorSummary title={failure.title}>
          <p>{failure.error.message}</p>
          {failure.error.hint && <p>{failure.error.hint}</p>}
          {failure.reading && <p>Boardtape asks again by itself until the preview has run.</p>}
        </ErrorSummary>
      )}

      {shown && (
        <PreviewView
          preview={shown}
          library={library}
          busy={busy}
          onCancel={() => void cancel()}
          onRetry={() => void fetchPreview()}
          onConfirm={() => void confirm()}
          subscribing={subscribing}
          onSubscribe={() => setSubscribing(true)}
          onSubscribed={onSubscribed}
          onCancelSubscribe={() => setSubscribing(false)}
        />
      )}

      {added && <AddedView added={added.result} preview={added.preview} library={added.library} />}
      {subscribed && <SubscribedView subscription={subscribed.subscription} library={subscribed.library} />}

      {!(libraries.kind === "loaded" && list.length === 0) && <TracklistForm libraries={list} attach={ingestAttachOf(path)} />}
      {libraries.kind === "loaded" && list.length > 0 && <ImportForm libraries={list} />}
    </Page>
  );
}

function NoLibrary() {
  return (
    <div className="ingest-no-library">
      <p>There is no library to add recordings to yet.</p>
      {/* The setup wizard is never shown inside Home Assistant (ADR-0023 decision 17). */}
      <p>
        <Link to={insideHomeAssistant() ? NEW_LIBRARY : SETUP_LIBRARY}>Create a library</Link>
      </p>
    </div>
  );
}

// What the source made of the address, at once (ING-2).
function RecognisedLine({ address, recognised }: { address: string; recognised: Recognised | null }) {
  if (address === "" || recognised === null || recognised.url !== address) {
    return <p className="ingest-recognised" aria-live="polite" />;
  }
  if ("error" in recognised) {
    return (
      <p className="ingest-recognised" aria-live="polite">
        The address could not be checked: {recognised.error.message}
      </p>
    );
  }
  const { result } = recognised;
  if (!result.recognised) {
    return (
      <div className="ingest-recognised ingest-unrecognised" aria-live="polite">
        <p>{result.message}</p>
        {result.hint && <p>{result.hint}</p>}
      </div>
    );
  }
  const found = result.recognised;
  return (
    <div className="ingest-recognised" aria-live="polite">
      <p>
        {found.source.name} ({found.source.plugin}) recognises {kindText(found.kind)}.
      </p>
      {found.canonical_url && (
        <p className="ingest-canonical">
          <span className="ingest-label">Canonical address:</span> <span className="ingest-value">{found.canonical_url}</span>
        </p>
      )}
    </div>
  );
}

interface PreviewViewProps {
  preview: IngestPreview;
  library: LibraryOut | null;
  busy: "preview" | "confirm" | "cancel" | null;
  onCancel(): void;
  onRetry(): void;
  onConfirm(): void;
  subscribing: boolean;
  onSubscribe(): void;
  onSubscribed(subscription: SubscriptionOut): void;
  onCancelSubscribe(): void;
}

function PreviewView({
  preview,
  library,
  busy,
  onCancel,
  onRetry,
  onConfirm,
  subscribing,
  onSubscribe,
  onSubscribed,
  onCancelSubscribe,
}: PreviewViewProps) {
  const { job } = preview;
  const active = isActive(job.status);
  return (
    <section className="ingest-preview" aria-labelledby="ingest-preview-heading" aria-busy={active || undefined}>
      <h2 id="ingest-preview-heading">Preview</h2>
      {/* Said when the preview arrives: the focus is still where it was asked for (UI-3). */}
      <p className="visually-hidden" role="status">
        {arrived(preview)}
      </p>
      <p className="ingest-job">
        <JobStatus status={job.status} /> {progressMessage(job) ?? (active ? "Asking the source." : null)}{" "}
        <Link to={activityJobPath(job.id)}>The preview in Activity</Link>
      </p>
      {active && (
        <p>
          <button
            type="button"
            onClick={job.status === "cancelling" ? undefined : onCancel}
            aria-disabled={busy === "cancel" || job.status === "cancelling" || undefined}
          >
            Cancel
          </button>
        </p>
      )}
      {job.status === "failed" && job.error && (
        <ErrorSummary title={job.error.message}>
          {job.error.hint && <p>{job.error.hint}</p>}
          <p className="ingest-code">Code: {job.error.code}</p>
        </ErrorSummary>
      )}
      {(job.status === "failed" || job.status === "cancelled") && (
        <p>
          {job.status === "cancelled" && "The preview was cancelled. "}
          <button type="button" onClick={onRetry} aria-disabled={busy === "preview" || undefined}>
            Fetch the preview again
          </button>
        </p>
      )}
      {preview.item && <ItemView preview={preview} library={library} />}
      {preview.listing && <ListingView preview={preview} library={library} />}
      {job.status === "succeeded" && preview.reason && (
        <p className="ingest-refusal" role="alert">
          Not added: {preview.reason}
        </p>
      )}
      {job.status === "succeeded" && (
        <p className="ingest-actions">
          <button
            type="button"
            className="primary"
            onClick={onConfirm}
            disabled={!preview.can_confirm}
            aria-disabled={busy === "confirm" || undefined}
          >
            {confirmLabel(preview, library)}
          </button>
          {preview.listing && !subscribing && (
            <button type="button" onClick={onSubscribe} disabled={preview.source === null}>
              Subscribe
            </button>
          )}
        </p>
      )}
      {job.status === "succeeded" && preview.listing && subscribing && (
        <SubscribeForm preview={preview} library={library} onSubscribed={onSubscribed} onCancel={onCancelSubscribe} />
      )}
    </section>
  );
}

// What a screen reader says once the preview's job has ended. A failure has
// its own alert, and so has a preview that cannot be added.
function arrived(preview: IngestPreview): string {
  switch (preview.job.status) {
    case "succeeded":
      if (preview.listing) {
        const n = preview.listing.to_queue;
        return `The preview is ready: adding it queues ${n} ${n === 1 ? "recording" : "recordings"}.`;
      }
      return preview.item?.title ? `The preview is ready: ${preview.item.title}.` : "The preview is ready.";
    case "cancelled":
      return "The preview was cancelled.";
    default:
      return "";
  }
}

function confirmLabel(preview: IngestPreview, library: LibraryOut | null): string {
  const into = library ? ` to ${library.name}` : "";
  if (preview.listing) {
    const n = preview.listing.to_queue;
    return `Add ${n} ${n === 1 ? "recording" : "recordings"}${into}`;
  }
  return `Add${into}`;
}

// `numeric` for a duration or a count: the figures face (UI-1).
function Row({ label, value, numeric = false }: { label: string; value: string | null; numeric?: boolean }) {
  return (
    <div className="ingest-row">
      <dt>{label}</dt>
      <dd className={numeric && value !== null ? "tc" : undefined}>{value ?? "Not known"}</dd>
    </div>
  );
}

// A single item, once fetched (ING-3).
function ItemView({ preview, library }: { preview: IngestPreview; library: LibraryOut | null }) {
  const item = preview.item!;
  const existing = item.in_library;
  return (
    <div className="ingest-item">
      {item.thumbnail && (
        <img
          className="ingest-thumbnail"
          src={thumbnailUrl(preview.library_id, preview.id)}
          alt={item.title ? `Thumbnail of ${item.title}` : "Thumbnail"}
        />
      )}
      <dl className="ingest-details">
        <Row label="Title" value={item.title} />
        <Row label="Uploader" value={item.uploader} />
        <Row label="Duration" value={durationText(item.duration_ms)} numeric />
        <Row label="Published" value={dateText(item.upload_date)} />
        <Row label="Library" value={library?.name ?? null} />
        <div className="ingest-row">
          <dt>In this library</dt>
          <dd>
            {existing ? (
              <>
                Already, as <Link to={archivePerformancePath(existing.id)}>{performanceTitle(existing)}</Link>
              </>
            ) : (
              "Not yet"
            )}
          </dd>
        </div>
      </dl>
      {/* Where PUB-5's performer and date come from, before anything is published (#617). */}
      {!existing && preview.can_confirm && (
        <p className="ingest-note">
          The set takes its performer from the uploader and its date from the day it was published. A tracklist that names a
          performer replaces the uploader, and you can edit both on the performance&apos;s page.
        </p>
      )}
    </div>
  );
}

// A playlist or a channel: how many items adding it would queue (ING-4).
function ListingView({ preview, library }: { preview: IngestPreview; library: LibraryOut | null }) {
  const listing = preview.listing!;
  return (
    <div className="ingest-listing">
      <dl className="ingest-details">
        <Row label="Items listed" value={String(listing.total)} numeric />
        <Row label="Live or upcoming, left out" value={String(listing.live_or_upcoming)} numeric />
        <Row label="In this library already" value={String(listing.in_library)} numeric />
        <Row label="Adding it queues" value={String(listing.to_queue)} numeric />
        <Row label="Library" value={library?.name ?? null} />
      </dl>
      {listing.truncated && <p>It holds more items than a preview lists: only the newest {listing.total} are counted.</p>}
    </div>
  );
}

function JobLine({ job }: { job: JobSummary }) {
  return (
    <li>
      <Link to={activityJobPath(job.id)}>{kindLabel(job.kind)}</Link> <JobStatus status={job.status} />
    </li>
  );
}

// What confirming did: the performance and its jobs (ING-12).
function AddedView({ added, preview, library }: { added: IngestAdded; preview: IngestPreview; library: LibraryOut | null }) {
  const into = library?.name ?? "the library";
  const created = added.performances.filter((p) => p.created).length;
  const already = added.performances.length - created;
  return (
    <section className="ingest-added" aria-labelledby="ingest-added-heading">
      <h2 id="ingest-added-heading">Added</h2>
      {preview.kind === "item" && added.performances.length === 1 ? (
        <SingleAdded added={added} into={into} title={preview.item?.title ?? null} />
      ) : (
        <div role="status">
          <p>
            Queued {created} {created === 1 ? "recording" : "recordings"} for {into}.
            {already > 0 && ` ${already} ${already === 1 ? "was" : "were"} in the library already.`}
            {added.skipped_live_or_upcoming > 0 &&
              ` ${added.skipped_live_or_upcoming} live or upcoming ${added.skipped_live_or_upcoming === 1 ? "item was" : "items were"} left out.`}
          </p>
          <p>
            <Link to="activity">Follow them in Activity</Link>
          </p>
        </div>
      )}
    </section>
  );
}

function SingleAdded({ added, into, title }: { added: IngestAdded; into: string; title: string | null }) {
  const [performance] = added.performances;
  const name = performanceTitle({ id: performance.performance_id, title });
  return (
    <div role="status">
      <p>
        {performance.created ? `Added to ${into}: ` : `Already in ${into}: `}
        <Link to={archivePerformancePath(performance.performance_id)}>{name}</Link>
      </p>
      <h3>Its jobs</h3>
      <ul className="ingest-jobs link-list">
        {performance.jobs.map((job) => (
          <JobLine key={job.id} job={job} />
        ))}
      </ul>
      <p>To give it chapters from a tracklist of your own, use Attach a tracklist, below.</p>
      <p>
        <Link to="activity">Follow them in Activity</Link>
      </p>
    </div>
  );
}

// What subscribing did: the subscription, its schedule and its first run.
function SubscribedView({ subscription, library }: { subscription: SubscriptionOut; library: LibraryOut | null }) {
  const into = library?.name ?? "the library";
  const what = kindText(subscription.kind);
  return (
    <section className="ingest-added" aria-labelledby="ingest-subscribed-heading">
      <h2 id="ingest-subscribed-heading">Subscribed</h2>
      <div role="status">
        <p>
          {into} is subscribed to {what}
          {subscription.url ? `, ${subscription.url}` : ""}. Its first check runs now.
        </p>
        {subscription.schedule && <p>Then it is checked {scheduleWhen(subscription.schedule)}.</p>}
        {subscription.next_run_at && (
          <p>
            Next check: <Time value={subscription.next_run_at} />
          </p>
        )}
        <p>
          <Link to={settingsSectionPath("subscriptions")}>Manage subscriptions in Settings</Link>
        </p>
      </div>
    </section>
  );
}
