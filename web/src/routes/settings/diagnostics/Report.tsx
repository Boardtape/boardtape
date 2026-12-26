// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The diagnostics report (work package 7.2; CFG-10, CFG-11, SEC-7): the same
// report as `boardtape doctor` prints, from GET /api/v1/system/diagnostics.
// The server makes and redacts it, the text included, so what is copied here
// is what it sent. Checks and groups this UI has never heard of are shown as
// the server words them.
//
// It begins with its verdict, in one sentence, then what is wrong and what to
// do about it. The verdict is the server's (CFG-10, CLI-7), which leaves out a
// plugin instance whose health is not known: those are counted beside it.

import { useEffect, useRef, useState, type RefObject } from "react";

import type { DiagnosticCheck, DiagnosticsReport, ErrorResponse } from "../../../api/schema";
import { DataTable, type Column } from "../../../components/DataTable";
import { ErrorSummary, Field } from "../../../components/FormField";
import { insideHomeAssistant } from "../../../lib/home-assistant";
import { StatusBadge, type Tone } from "../../../components/StatusBadge";
import { clientFor, useFetch } from "../../../session/http";
import { Time } from "../../../components/Time";
import { Link } from "../../../router/router";
import { settingsSectionPath } from "../../../router/routes";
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

const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

// The overall result in a sentence. A failure that does not count, such as a
// plugin that is not in use, is a warning in it, as it is in the result.
function verdict(report: DiagnosticsReport): string {
  const failures = report.checks.filter((c) => c.status === "fail" && c.counts).length;
  const warnings = report.checks.filter((c) => isProblem(c)).length - failures;
  switch (report.status) {
    case "ok":
      return "Every check passed.";
    case "warning":
      return `Passed, with ${count(warnings, "warning")}.`;
    case "fail":
      return `${count(failures, "check")} failed${warnings > 0 ? `, with ${count(warnings, "warning")}` : ""}.`;
    default:
      return `Result: ${report.status}`;
  }
}

const isProblem = (c: DiagnosticCheck) => c.status === "fail" || c.status === "warning";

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
  // Failures before warnings; each in the report's order.
  const problems = report.checks.filter(isProblem).sort((a, b) => Number(b.status === "fail") - Number(a.status === "fail"));
  const unchecked = report.checks.filter((c) => c.group === "plugins" && c.status === "unknown").length;
  const text = useRef<HTMLTextAreaElement>(null);
  const { copy, said } = useCopy(report.text, text);
  return (
    <>
      <h3 className="diagnostics-verdict">{verdict(report)}</h3>
      {unchecked > 0 && (
        <p>
          {count(unchecked, "plugin instance has", "plugin instances have")} not been checked. Check{" "}
          {unchecked === 1 ? "it" : "them"} in <Link to={settingsSectionPath("plugins")}>Plugins</Link>.
        </p>
      )}
      <p className="settings-muted">
        Made <Time value={report.generated_at} />.
      </p>
      <div className="settings-actions">
        <button type="button" onClick={onAgain} disabled={checking}>
          {checking ? "Checking" : "Check again"}
        </button>
        <button type="button" onClick={(event) => void copy(event.currentTarget)}>
          Copy the report
        </button>
      </div>
      <p className="settings-said" role="status">
        {said.copied}
      </p>
      {problems.length > 0 && (
        <>
          <h3>What to look at</h3>
          {/* list-style: none drops list semantics in WebKit/VoiceOver; role restores them. */}
          <ul className="diagnostics-problems" role="list">
            {problems.map((c) => (
              <li key={c.id}>
                <span className="diagnostics-problem">
                  <Badge of={STATUSES} value={c.status} /> <span className="settings-name">{c.name}</span>
                </span>
                {c.message && <span className="settings-url">{c.message}</span>}
                {c.hint && <span className="settings-url">{c.hint}</span>}
              </li>
            ))}
          </ul>
        </>
      )}
      <h3>The whole report</h3>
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
      <h3>For a bug report</h3>
      <p className="settings-muted">
        The same report as text, with passwords, keys, tokens and every secret Boardtape knows removed. Paste it into an
        issue as it is.
      </p>
      <div className="form diagnostics-text">
        <Field label="The report as text">
          {(control) => <textarea {...control} ref={text} readOnly rows={12} value={report.text} spellCheck={false} />}
        </Field>
      </div>
      <p className="settings-said" role="status">
        {said.selected}
      </p>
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

// Copies the report from the button at its top. What came of it is said where
// the person is then: at the button, or at the text they are to copy.
function useCopy(text: string, field: RefObject<HTMLTextAreaElement | null>) {
  const [said, setSaid] = useState({ copied: "", selected: "" });
  // A screen reader skips a message that repeats the last one.
  const say = (where: "copied" | "selected", words: string) =>
    setSaid((last) => ({ copied: "", selected: "", [where]: last[where] === words ? `${words}\u00a0` : words }));

  const copy = async (button: HTMLButtonElement) => {
    try {
      await navigator.clipboard.writeText(text);
      say("copied", "Copied.");
    } catch {
      // Over plain HTTP there is no clipboard API: copy what the field shows,
      // without leaving the button.
      field.current?.focus({ preventScroll: true });
      field.current?.select();
      if (document.execCommand?.("copy")) {
        button.focus({ preventScroll: true });
        say("copied", "Copied.");
      } else {
        field.current?.scrollIntoView?.({ block: "center" });
        say("selected", "It could not be copied. The text is selected: copy it from there.");
      }
    }
  };
  return { copy, said };
}
