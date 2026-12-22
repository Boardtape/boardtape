// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The diagnostics report (work package 7.2; CFG-10, CFG-11, SEC-7): the same
// report as `boardtape doctor` prints, from GET /api/v1/system/diagnostics.
// The server makes and redacts it, the text included, so what is copied here
// is what it sent. Checks and groups this UI has never heard of are shown as
// the server words them.

import { useEffect, useRef, useState } from "react";

import type { DiagnosticCheck, DiagnosticsReport, ErrorResponse } from "../../../api/schema";
import { DataTable, type Column } from "../../../components/DataTable";
import { ErrorSummary, Field } from "../../../components/FormField";
import { insideHomeAssistant } from "../../../lib/home-assistant";
import { StatusBadge, type Tone } from "../../../components/StatusBadge";
import { clientFor, useFetch } from "../../../session/http";
import { Time } from "../../../components/Time";
import { attempt } from "../../archive/calls";
import { useOnDenied } from "../../archive/performances";

import "./diagnostics.css";

type State =
  | { kind: "loading" }
  | { kind: "loaded"; report: DiagnosticsReport }
  | { kind: "failed"; error: ErrorResponse };

const GROUPS: Record<string, string> = {
  versions: "Versions",
  tools: "Tools",
  database: "Database",
  storage: "Storage",
  jobs: "Worker and scheduler",
  plugins: "Plugin instances",
};

const STATUSES: Record<string, { tone: Tone; text: string }> = {
  ok: { tone: "success", text: "OK" },
  warning: { tone: "warning", text: "Warning" },
  fail: { tone: "failure", text: "Failure" },
  off: { tone: "neutral", text: "Off" },
  unknown: { tone: "neutral", text: "Not known" },
};

const RESULTS: Record<string, { tone: Tone; text: string }> = {
  ok: { tone: "success", text: "Every check passed" },
  warning: { tone: "warning", text: "Passed, with warnings" },
  fail: { tone: "failure", text: "A check failed" },
};

function Badge({ of, value }: { of: Record<string, { tone: Tone; text: string }>; value: string }) {
  const { tone, text } = of[value] ?? { tone: "neutral", text: value };
  return <StatusBadge tone={tone}>{text}</StatusBadge>;
}

export function Report() {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [state, setState] = useState<State>({ kind: "loading" });
  const [asked, setAsked] = useState(0);
  const [checking, setChecking] = useState(false);

  useEffect(() => {
    let current = true;
    void attempt(() => clientFor(fetchFn).GET("/api/v1/system/diagnostics")).then((result) => {
      if (!current) return;
      setChecking(false);
      if (result.ok) setState({ kind: "loaded", report: result.data });
      else if (result.denied) onDenied();
      else setState({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied, asked]);

  return (
    <>
      <h3>Report</h3>
      <p className="settings-muted">
        {/* Inside Home Assistant there is no command line to run doctor in (HA-2). */}
        {insideHomeAssistant() ? (
          "How this installation is doing."
        ) : (
          <>
            How this installation is doing, as <code>boardtape doctor</code> also prints it.
          </>
        )}{" "}
        It changes nothing, and runs no plugin&apos;s health check: each plugin instance shows its last one.
      </p>
      {state.kind === "loading" && <p className="empty">Making the report. Asking each tool for its version takes a moment.</p>}
      {state.kind === "failed" && (
        <ErrorSummary title="The report could not be made.">
          <p>{state.error.message}</p>
          {state.error.hint && <p>{state.error.hint}</p>}
        </ErrorSummary>
      )}
      {state.kind === "loaded" && (
        <Loaded
          report={state.report}
          checking={checking}
          onAgain={() => {
            setChecking(true);
            setAsked((n) => n + 1);
          }}
        />
      )}
    </>
  );
}

function Loaded({ report, checking, onAgain }: { report: DiagnosticsReport; checking: boolean; onAgain: () => void }) {
  const groups = [...new Set(report.checks.map((c) => c.group))];
  return (
    <>
      <p>
        <Badge of={RESULTS} value={report.status} /> Made <Time value={report.generated_at} />.
      </p>
      <div className="settings-actions">
        <button type="button" onClick={onAgain} disabled={checking}>
          {checking ? "Checking" : "Check again"}
        </button>
      </div>
      <div className="diagnostics-report">
        {groups.map((group) => (
          <DataTable
            key={group}
            caption={GROUPS[group] ?? group}
            columns={COLUMNS}
            rows={report.checks.filter((c) => c.group === group)}
            rowKey={(c) => c.id}
            empty="Nothing was checked."
          />
        ))}
      </div>
      <CopyText text={report.text} />
    </>
  );
}

const COLUMNS: Column<DiagnosticCheck>[] = [
  { key: "name", header: "Check", cell: (c) => <span className="settings-name">{c.name}</span> },
  { key: "status", header: "Status", cell: (c) => <Badge of={STATUSES} value={c.status} /> },
  {
    key: "found",
    header: "Found",
    cell: (c) => (
      <div className="settings-cell">
        {c.value && <span className="settings-url">{c.value}</span>}
        {c.message && <span>{c.message}</span>}
        {c.hint && <span className="settings-muted">{c.hint}</span>}
      </div>
    ),
  },
];

function CopyText({ text }: { text: string }) {
  const [said, setSaid] = useState("");
  const field = useRef<HTMLTextAreaElement>(null);
  // A screen reader skips a message that repeats the last one.
  const say = (words: string) => setSaid((last) => (last === words ? `${words}\u00a0` : words));

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      say("Copied.");
    } catch {
      // Over plain HTTP there is no clipboard API: copy what the field shows.
      field.current?.select();
      say(document.execCommand?.("copy") ? "Copied." : "It could not be copied. The text is selected: copy it from there.");
    }
  };

  return (
    <>
      <h3>For a bug report</h3>
      <p className="settings-muted">
        The same report as text, with passwords, keys, tokens and every secret Boardtape knows removed. Paste it into an
        issue as it is.
      </p>
      <div className="form diagnostics-text">
        <Field label="The report as text">
          {(control) => <textarea {...control} ref={field} readOnly rows={12} value={text} spellCheck={false} />}
        </Field>
        <div className="form-actions">
          <button type="button" onClick={() => void copy()}>
            Copy as text
          </button>
        </div>
      </div>
      <p className="settings-said" role="status">
        {said}
      </p>
    </>
  );
}
