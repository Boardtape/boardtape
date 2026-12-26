// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The local import half of the Ingest screen (work package 6.7, ING-15): what
// `boardtape import-dir` does, from the browser. The import roots are read
// only when the operator asks for them, so opening Ingest asks the server
// nothing more. A scan is the dry run: each file that would be imported, with
// the performance it would become, and each that would be skipped, with why
// (IMP-2). Nothing is queued until the operator confirms; then one job per
// accepted file (IMP-3), and importing the same folder again queues nothing
// (IMP-5). Every path and title is shown as text.

import { useRef, useState, type FormEvent } from "react";

import type { ErrorResponse } from "../../api/schema";
import { ErrorSummary, FormField } from "../../components/FormField";
import { LibraryPicker } from "../../lib/LibraryPicker";
import { insideHomeAssistant } from "../../lib/home-assistant";
import { soleLibrary, type LibraryOut } from "../../lib/libraries";
import { Link } from "../../router/router";
import { activityJobPath } from "../../router/routes";
import { useFetch } from "../../session/http";
import { JobStatus } from "../activity/format";
import { useOnDenied } from "../archive/performances";
import { importRoots, queueImport, scanImport, type ImportQueued, type ImportReport, type ImportRoots } from "./import-calls";

import "./import.css";

type Roots = { kind: "unasked" } | { kind: "loading" } | { kind: "loaded"; roots: ImportRoots } | { kind: "failed"; error: ErrorResponse };

function count(n: number, noun: string): string {
  return n === 1 ? `1 ${noun}` : `${n} ${noun}s`;
}

export function ImportForm({ libraries }: { libraries: readonly LibraryOut[] }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [roots, setRoots] = useState<Roots>({ kind: "unasked" });
  const [root, setRoot] = useState("");
  const [directory, setDirectory] = useState("");
  const [libraryId, setLibraryId] = useState<number | null>(soleLibrary(libraries)?.id ?? null);
  const [libraryError, setLibraryError] = useState<string | undefined>();
  const libraryField = useRef<HTMLSelectElement>(null);
  const [directoryError, setDirectoryError] = useState<string | undefined>();
  const [report, setReport] = useState<ImportReport | null>(null);
  const [queued, setQueued] = useState<ImportQueued | null>(null);
  const [failure, setFailure] = useState<{ title: string; error: ErrorResponse } | null>(null);
  const [busy, setBusy] = useState<"scan" | "import" | null>(null);

  const library = libraries.find((l) => l.id === libraryId) ?? null;
  const folder = { root, directory: directory.trim() || "." };

  const findRoots = async () => {
    setRoots({ kind: "loading" });
    const result = await importRoots(fetchFn);
    if (result.ok) {
      setRoots({ kind: "loaded", roots: result.data });
      setRoot(result.data.roots[0]?.path ?? "");
    } else {
      if (result.denied) onDenied();
      setRoots({ kind: "failed", error: result.error });
    }
  };

  const refused = (title: string, error: ErrorResponse) => {
    const onDirectory = error.fields?.find((f) => f.field === "directory");
    if (onDirectory) setDirectoryError(onDirectory.message);
    else setFailure({ title, error });
  };

  const scan = async (event?: FormEvent) => {
    event?.preventDefault();
    setFailure(null);
    setDirectoryError(undefined);
    setQueued(null);
    if (library === null) {
      setLibraryError("Choose the library to import into.");
      libraryField.current?.focus();
      return;
    }
    setBusy("scan");
    const result = await scanImport(fetchFn, library.id, folder);
    setBusy(null);
    if (result.ok) {
      setReport(result.data);
      return;
    }
    setReport(null);
    if (result.denied) onDenied();
    refused("The folder could not be scanned.", result.error);
  };

  const confirm = async () => {
    if (library === null || report === null) return;
    setFailure(null);
    setBusy("import");
    const result = await queueImport(fetchFn, library.id, { root: report.root, directory: report.directory });
    setBusy(null);
    if (result.ok) {
      setQueued(result.data);
      setReport(null);
      return;
    }
    if (result.denied) onDenied();
    refused("Nothing was imported.", result.error);
  };

  return (
    <section className="ingest-import" aria-labelledby="ingest-import-heading">
      <h2 id="ingest-import-heading">Import files from a folder</h2>
      {/* Inside Home Assistant there is no command line (HA-2), and the
          app's import root is Home Assistant's share folder. */}
      {insideHomeAssistant() ? (
        <p className="ingest-lead">
          Import the <code>.m4a</code> files in Home Assistant&apos;s <code>share</code> folder, or a folder in it, named
          as yt-dlp names them: <code>Title [id].m4a</code>, in the folder or one level below it. Put them there with the
          Samba share app, for example. The files are only copied, never changed.
        </p>
      ) : (
        <p className="ingest-lead">
          Import the <code>.m4a</code> files in a folder on the server, named as yt-dlp names them:{" "}
          <code>Title [id].m4a</code>, in the folder or one level below it. The folder must be in an import root, and
          its files are only copied, never changed. <code>boardtape import-dir</code> does the same from the command
          line.
        </p>
      )}

      {roots.kind === "unasked" && (
        <p>
          <button type="button" onClick={() => void findRoots()}>
            Find the import roots
          </button>
        </p>
      )}
      {roots.kind === "loading" && <p role="status">Asking the server for its import roots.</p>}
      {roots.kind === "failed" && (
        <ErrorSummary title="The import roots could not be read.">
          <p>{roots.error.message}</p>
          {roots.error.hint && <p>{roots.error.hint}</p>}
        </ErrorSummary>
      )}
      {roots.kind === "loaded" && roots.roots.roots.length === 0 && (
        <p className="ingest-import-off" role="status">
          {roots.roots.hint ?? "Local import is off: no import root is set up."}
        </p>
      )}
      {roots.kind === "loaded" && roots.roots.roots.length > 0 && (
        <form className="ingest-form" noValidate onSubmit={(e) => void scan(e)}>
          {roots.roots.roots.length === 1 ? (
            <p className="ingest-import-root">
              Import root: <code>{root}</code>
            </p>
          ) : (
            <div className="field">
              <label htmlFor="ingest-import-root">Import root</label>
              <select id="ingest-import-root" value={root} onChange={(e) => setRoot(e.currentTarget.value)}>
                {roots.roots.roots.map((r) => (
                  <option key={r.path} value={r.path}>
                    {r.path}
                  </option>
                ))}
              </select>
            </div>
          )}
          <FormField
            label="Folder"
            autoComplete="off"
            spellCheck={false}
            hint="A folder inside the import root. Leave it empty to import the root itself."
            value={directory}
            error={directoryError}
            onChange={(e) => {
              setDirectoryError(undefined);
              setDirectory(e.currentTarget.value);
            }}
          />
          <LibraryPicker
            id="ingest-import-library"
            label="Library"
            libraries={[...libraries]}
            value={libraryId}
            onChange={(id) => {
              setLibraryError(undefined);
              setLibraryId(id);
            }}
            error={libraryError}
            ref={libraryField}
          />
          <p>
            <button type="submit" disabled={busy !== null}>
              {busy === "scan" ? "Scanning" : "Scan"}
            </button>
          </p>
        </form>
      )}

      {failure && (
        <ErrorSummary title={failure.title}>
          <p>{failure.error.message}</p>
          {failure.error.hint && <p>{failure.error.hint}</p>}
        </ErrorSummary>
      )}

      {report && (
        <ReportView
          report={report}
          library={library}
          busy={busy === "import"}
          onConfirm={() => void confirm()}
        />
      )}
      {queued && <QueuedView queued={queued} library={library} />}
    </section>
  );
}

function ReportView({
  report,
  library,
  busy,
  onConfirm,
}: {
  report: ImportReport;
  library: LibraryOut | null;
  busy: boolean;
  onConfirm: () => void;
}) {
  const where = report.directory === "." ? report.root : `${report.root}/${report.directory}`;
  return (
    <div className="ingest-import-report" role="region" aria-labelledby="ingest-import-report-heading">
      <h3 id="ingest-import-report-heading">What importing {where} would do</h3>
      <Accepted report={report} heading={`Would import ${count(report.accepted.length, "file")}`} />
      <SkippedList report={report} />
      {report.accepted.length > 0 ? (
        <p className="ingest-actions">
          <button type="button" className="primary" disabled={busy} onClick={onConfirm}>
            {busy ? "Importing" : `Import ${count(report.accepted.length, "file")}${library ? ` into ${library.name}` : ""}`}
          </button>
        </p>
      ) : (
        <p className="ingest-import-nothing">Nothing to import.</p>
      )}
    </div>
  );
}

function Accepted({ report, heading }: { report: ImportReport; heading: string }) {
  if (report.accepted.length === 0) return <p className="ingest-import-accepted-none">No file would be imported.</p>;
  return (
    <>
      <h4>{heading}</h4>
      <ul className="ingest-import-files ingest-import-accepted">
        {report.accepted.map((file) => (
          <li key={file.path}>
            <span className="ingest-import-path">{file.path}</span>
            <span className="ingest-import-detail">
              a new performance, {file.title ? `“${file.title}”` : "untitled"}
              {file.performer ? ` by ${file.performer}` : ""}
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}

function SkippedList({ report }: { report: ImportReport }) {
  if (report.skipped.length === 0) return null;
  return (
    <>
      <h4>Skipping {count(report.skipped.length, "file")}</h4>
      <ul className="ingest-import-files ingest-import-skipped">
        {report.skipped.map((file) => (
          <li key={file.path}>
            <span className="ingest-import-path">{file.path}</span>
            <span className="ingest-import-detail">{file.message}</span>
          </li>
        ))}
      </ul>
    </>
  );
}

function QueuedView({ queued, library }: { queued: ImportQueued; library: LibraryOut | null }) {
  return (
    <div className="ingest-import-report" role="region" aria-labelledby="ingest-import-queued-heading">
      <h3 id="ingest-import-queued-heading">
        {queued.queued.length > 0
          ? `Queued ${count(queued.queued.length, "import")}${library ? ` into ${library.name}` : ""}`
          : "Nothing was queued"}
      </h3>
      {queued.queued.length > 0 ? (
        <ul className="ingest-import-files ingest-import-jobs link-list">
          {queued.queued.map((item) => (
            <li key={item.path}>
              <span className="ingest-import-path">{item.path}</span>
              <span className="ingest-import-detail">
                <JobStatus status={item.job.status} /> <Link to={activityJobPath(item.job.id)}>Job {item.job.id}</Link>
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <p>Every file is in the library already, or was skipped.</p>
      )}
      {queued.failed.length > 0 && (
        <ErrorSummary title={`${count(queued.failed.length, "file")} could not be queued.`}>
          <ul>
            {queued.failed.map((f) => (
              <li key={f.path}>
                {f.path}: {f.message}
              </li>
            ))}
          </ul>
        </ErrorSummary>
      )}
      <SkippedList report={queued.report} />
    </div>
  );
}
