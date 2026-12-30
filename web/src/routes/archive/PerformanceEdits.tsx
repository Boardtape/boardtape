// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A performance's page's edits (ARC-4, work package 5.8): its title, performer
// and date (PUB-5), and its artwork (PUB-3). Each change publishes the
// performance again (PIPE-4); the page then reloads through `onChanged`, as
// the tracklist switch does. Replacing an uploaded image, and going back to
// the source's thumbnail, delete the uploaded image, so both ask first (UI-6).

import { useEffect, useRef, useState, type FormEvent } from "react";

import type { ErrorResponse, JobSummary, PerformanceDetail } from "../../api/schema";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ErrorSummary, FormField } from "../../components/FormField";
import { useUnsavedChanges } from "../../router/context";
import { Link } from "../../router/router";
import { activityJobPath } from "../../router/routes";
import { fieldError, useFetch } from "../../session/http";
import {
  ARTWORK_MAX_BYTES,
  ARTWORK_TYPES,
  artworkUrl,
  editable,
  editPerformance,
  removeArtwork,
  replaceArtwork,
} from "./edits";
import { performanceTitle, useOnDenied } from "./performances";

// What a change queued, as the page reports it.
export function Republished({ what, republish }: { what: string; republish: JobSummary | null }) {
  return (
    <p className="archive-notice" role="status">
      {what}{" "}
      {republish ? (
        <>
          The performance will be published again with it:{" "}
          <Link to={activityJobPath(republish.id)}>job {republish.id}</Link>.
        </>
      ) : (
        "Nothing had to be published again."
      )}
    </p>
  );
}

function Refused({ title, error }: { title: string; error: ErrorResponse }) {
  return (
    <div className="archive-failed" role="alert">
      <p>
        {title} {error.message}
        {error.hint && ` ${error.hint}`}
      </p>
    </div>
  );
}

// ---- the title, performer and date (PUB-5)

type Values = { title: string; performer: string; performed_on: string };

function valuesOf(p: PerformanceDetail): Values {
  return { title: p.title ?? "", performer: p.performer ?? "", performed_on: p.performed_on ?? "" };
}

function blankToNull(value: string): string | null {
  return value.trim() === "" ? null : value;
}

export function DetailsForm({
  performance: p,
  onSaved,
  onCancel,
}: {
  performance: PerformanceDetail;
  onSaved(result: { changed: boolean; republish: JobSummary | null }): void;
  onCancel(): void;
}) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [values, setValues] = useState<Values>(() => valuesOf(p));
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<ErrorResponse | null>(null);
  const titleInput = useRef<HTMLInputElement>(null);

  // Typing that is not saved is asked about before a link, the browser's Back
  // or closing the tab loses it, as the chapter editor asks (#511). Cancel is
  // the operator's own choice, and a save takes the form away.
  const was = valuesOf(p);
  useUnsavedChanges(
    values.title !== was.title || values.performer !== was.performer || values.performed_on !== was.performed_on,
  );

  useEffect(() => {
    titleInput.current?.focus();
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    const result = await editPerformance(fetchFn, p.id, {
      title: blankToNull(values.title),
      performer: blankToNull(values.performer),
      performed_on: values.performed_on === "" ? null : values.performed_on,
    });
    setBusy(false);
    if (result.ok) {
      onSaved({ changed: result.data.changed, republish: result.data.republish });
    } else if (result.denied) {
      onDenied();
    } else {
      setRefused(result.error);
    }
  }

  const set = (name: keyof Values) => (e: { target: { value: string } }) =>
    setValues((v) => ({ ...v, [name]: e.target.value }));

  return (
    <form className="form archive-details-form" onSubmit={(e) => void submit(e)} noValidate>
      {refused && (
        <ErrorSummary title={`The details were not saved. ${refused.message}`}>
          {refused.hint && <p>{refused.hint}</p>}
        </ErrorSummary>
      )}
      <FormField
        ref={titleInput}
        label="Title"
        name="title"
        autoComplete="off"
        maxLength={500}
        value={values.title}
        onChange={set("title")}
        error={fieldError(refused, "title")}
      />
      <FormField
        label="Performer"
        name="performer"
        autoComplete="off"
        maxLength={500}
        value={values.performer}
        onChange={set("performer")}
        error={fieldError(refused, "performer")}
      />
      <FormField
        label="Date"
        name="performed_on"
        type="date"
        value={values.performed_on}
        onChange={set("performed_on")}
        error={fieldError(refused, "performed_on")}
      />
      <p className="field-hint">
        Tags, the CUE sheet and the paths in the library use these values. Saving publishes the performance again, and
        its files move if their path changes. A field you leave empty takes the source&apos;s value again when you save,
        and stays empty only if the source has none; an empty performer takes the active tracklist&apos;s performer
        first, when it names one.
      </p>
      <div className="form-actions">
        {/* Marked as disabled while it saves, so that it keeps the focus (UI-3). */}
        <button type="submit" className="primary" aria-disabled={busy || undefined} aria-busy={busy || undefined}>
          Save the details
        </button>
        <button type="button" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

// ---- the artwork (PUB-3)

type Done =
  | { kind: "done"; what: string; republish: JobSummary | null }
  | { kind: "failed"; title: string; error: ErrorResponse };

const SIZE_REFUSED: ErrorResponse = {
  code: "client.too_large",
  message: "The image is larger than 10 MiB.",
  hint: "Choose a smaller image: the cover is at most 1500 pixels square.",
  retryable: false,
  fields: [],
};

// Why there is no cover, as it is (#451): the source gave no thumbnail, or it did and the
// thumbnail is not on this server, which is not the same thing.
function noCover(p: PerformanceDetail, missing: PerformanceDetail["artwork"]["thumbnail_missing"]): string {
  const published = p.publication !== null ? " The cover already in the library is not changed." : "";
  switch (missing) {
    case "not_downloaded":
      return "No cover yet: the source's thumbnail comes with the download.";
    case "gone":
      return (
        "No cover on this server: the source's thumbnail was kept with the downloaded audio, which is gone, as after " +
        "restoring a backup that leaves out downloaded files." +
        published +
        (p.source_audio.downloadable
          ? " Download the recording again to get the thumbnail back, or upload an image."
          : " Upload an image to give it a cover.")
      );
    case "not_kept":
      return "No cover: the source's thumbnail was not kept with the downloaded audio, and no image has been uploaded.";
    default:
      return "No cover: the source gave no thumbnail, and no image has been uploaded.";
  }
}

export function ArtworkSection({ performance: p, onChanged }: { performance: PerformanceDetail; onChanged(): void }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [chosen, setChosen] = useState<File | null>(null);
  const [asking, setAsking] = useState<"replace" | "remove" | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<Done | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const { origin, version } = p.artwork;
  const missing = p.artwork.thumbnail_missing ?? null;
  const uploaded = origin === "upload";
  const canEdit = editable(p);

  function choose(file: File | null) {
    setDone(null);
    if (file && file.size > ARTWORK_MAX_BYTES) {
      setChosen(null);
      setDone({ kind: "failed", title: "The artwork was not replaced.", error: SIZE_REFUSED });
      if (input.current) input.current.value = "";
      return;
    }
    setChosen(file);
  }

  async function run(action: "replace" | "remove") {
    setBusy(true);
    const result = action === "replace" && chosen ? await replaceArtwork(fetchFn, p.id, chosen) : await removeArtwork(fetchFn, p.id);
    setBusy(false);
    setAsking(null);
    if (result.ok) {
      setChosen(null);
      if (input.current) input.current.value = "";
      const what =
        action === "replace" ? "The artwork is replaced by the image you chose." : "The cover comes from the source's thumbnail again.";
      setDone({ kind: "done", what, republish: result.data.republish });
      onChanged();
    } else if (result.denied) {
      onDenied();
    } else {
      const title = action === "replace" ? "The artwork was not replaced." : "The uploaded artwork was not removed.";
      setDone({ kind: "failed", title, error: result.error });
    }
  }

  function upload(event: FormEvent) {
    event.preventDefault();
    if (!chosen) return;
    if (uploaded) setAsking("replace");
    else void run("replace");
  }

  return (
    <section className="archive-section" aria-labelledby="archive-artwork">
      <h2 id="archive-artwork">Artwork</h2>
      <div className="archive-artwork">
        {version ? (
          <img
            className="archive-cover"
            src={artworkUrl(p.id, version)}
            alt={`Cover of ${performanceTitle(p)}`}
            width={160}
            height={160}
          />
        ) : null}
        <p className={origin ? undefined : "archive-none"}>
          {origin === "upload" && "The cover is made from an image you uploaded."}
          {origin === "source" && "The cover is made from the source's thumbnail."}
          {origin === null && noCover(p, missing)}
        </p>
      </div>
      {done?.kind === "done" && <Republished what={done.what} republish={done.republish} />}
      {done?.kind === "failed" && <Refused title={done.title} error={done.error} />}
      {canEdit && (
        <form className="form archive-artwork-form" onSubmit={upload} noValidate>
          <div className="field">
            <label htmlFor={`archive-artwork-file-${p.id}`}>Replace the artwork</label>
            <p id={`archive-artwork-hint-${p.id}`} className="field-hint">
              A JPEG, PNG, WebP or GIF image of at most 10 MiB. It is cropped to a square of at most 1500 pixels, as the
              source&apos;s thumbnail is.
            </p>
            <input
              ref={input}
              id={`archive-artwork-file-${p.id}`}
              type="file"
              accept={ARTWORK_TYPES}
              aria-describedby={`archive-artwork-hint-${p.id}`}
              disabled={busy}
              onChange={(e) => choose(e.target.files?.[0] ?? null)}
            />
          </div>
          <div className="form-actions">
            <button
              type="submit"
              className="primary"
              disabled={busy || chosen === null}
              aria-busy={(busy && asking !== "remove") || undefined}
            >
              Use this image
            </button>
            {uploaded && (
              <button type="button" disabled={busy} onClick={() => setAsking("remove")}>
                Use the source&apos;s thumbnail
              </button>
            )}
          </div>
        </form>
      )}
      <ConfirmDialog
        open={asking === "replace"}
        title="Replace the uploaded artwork?"
        confirmLabel="Replace the artwork"
        busy={busy}
        files="The image you uploaded before is deleted from Boardtape. The cover in the library is rewritten from the new image."
        onConfirm={() => void run("replace")}
        onCancel={() => setAsking(null)}
      >
        <p>The cover of {performanceTitle(p)} will be made from {chosen?.name ?? "the image you chose"}.</p>
      </ConfirmDialog>
      <ConfirmDialog
        open={asking === "remove"}
        title="Go back to the source's thumbnail?"
        confirmLabel="Delete the uploaded artwork"
        busy={busy}
        files="The image you uploaded is deleted from Boardtape. The cover in the library is rewritten from the source's thumbnail, or removed if the source gave none."
        onConfirm={() => void run("remove")}
        onCancel={() => setAsking(null)}
      >
        <p>The cover of {performanceTitle(p)} will be made from the source&apos;s thumbnail again.</p>
      </ConfirmDialog>
    </section>
  );
}
