// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A guided flow: one step at a time, with the list of its steps beside the body
// where there is room, and folded to one line above it where there is not. The
// body is centered on the page either way, so it never moves between steps
// (SETUP-6, SET-10; the layout is in guided.css).
//
// The flow's owner says which step is open, and keeps what it has to send to
// the server. Each step is a component of its own that draws a <Step>.
//
// - Back keeps what was entered. A step that has been open stays on the page,
//   out of sight, with its fields, its state and its effects, and is as it was
//   when it opens again. So a form that holds unsaved edits (useUnsavedChanges)
//   still does in the steps after it. A step that has not been open is not
//   drawn.
// - On Next and on Back the focus goes to the heading of the step that opens,
//   which is the page's (shell/Page.tsx), and the page goes to its top.
// - A screen reader also hears which step it is: "Step 2 of 4: Library".

import { createContext, useContext, useLayoutEffect, useState, type ReactNode } from "react";

import { HiddenContext } from "../shell/hidden";
import { Page } from "../shell/Page";
import { ActionButton, type Action } from "./ActionButton";
import { CheckResult, type Check } from "./CheckResult";
import { StatusBadge } from "./StatusBadge";
import "./guided.css";

export interface FlowStep {
  id: string;
  // Its name in the list. A step without one is not in the list: a welcome
  // page, or a part of another step.
  name?: string;
  // The listed step that this one is a part of.
  partOf?: string;
  // Nothing while it has not been finished.
  state?: "done" | "skipped";
  // What it settled, in a few words, such as the library's folder.
  note?: string;
  content: ReactNode;
}

export interface StepFlowProps {
  // Names the list for a screen reader, such as "Setup steps".
  label: string;
  steps: readonly FlowStep[];
  // The id of the step that is open.
  current: string;
}

// Whether the step was opened from another one, and not with the page.
const OpenedContext = createContext(false);

export function StepFlow({ label, steps, current }: StepFlowProps) {
  const hidden = useContext(HiddenContext);
  const [open, setOpen] = useState({ id: current, moved: false, visited: [current] });
  if (open.id !== current) setOpen({ id: current, moved: true, visited: [...open.visited, current] });

  // Before the step's heading takes the focus (Page), which would otherwise
  // scroll only as far as it needs to.
  useLayoutEffect(() => {
    if (open.moved && document.scrollingElement) document.scrollingElement.scrollTop = 0;
  }, [open]);

  const step = steps.find((s) => s.id === current);
  const listed = steps.filter((s) => s.name !== undefined);
  const at = listed.findIndex((s) => s.id === (step?.partOf ?? current));

  return (
    <div className="step-flow">
      <div className="step-flow-layout">
        <div className="step-flow-steps">
          {/* The list folded to a line. It is announced when it changes, in
              either layout, so it is always on the page. */}
          <p className="step-flow-now" role="status">
            {at >= 0 && `Step ${at + 1} of ${listed.length}: ${listed[at].name}`}
          </p>
          {at >= 0 && (
            // list-style: none drops list semantics in WebKit/VoiceOver; role restores them.
            <ol role="list" aria-label={label}>
              {listed.map((s, i) => (
                <ListedStep key={s.id} step={s} isCurrent={i === at} />
              ))}
            </ol>
          )}
        </div>
        {steps
          .filter((s) => s.id === current || open.visited.includes(s.id))
          .map((s) => (
            <div key={s.id} className="step-flow-body" hidden={s.id !== current}>
              <HiddenContext value={hidden || s.id !== current}>
                <OpenedContext value={open.moved && s.id === current}>{s.content}</OpenedContext>
              </HiddenContext>
            </div>
          ))}
      </div>
    </div>
  );
}

function ListedStep({ step, isCurrent }: { step: FlowStep; isCurrent: boolean }) {
  return (
    <li aria-current={isCurrent ? "step" : undefined}>
      <span className="step-flow-name">{step.name}</span>{" "}
      {step.state === "done" && <StatusBadge tone="success">Done</StatusBadge>}
      {step.state === "skipped" && <StatusBadge>Skipped</StatusBadge>}
      {step.state === undefined && isCurrent && <StatusBadge tone="active">Now</StatusBadge>}
      {step.state === undefined && !isCurrent && <span className="visually-hidden">Not started</span>}{" "}
      {step.note && <span className="step-flow-note">{step.note}</span>}
    </li>
  );
}

export interface StepProps {
  title: string;
  children?: ReactNode;
  // What the step's check found: null while there is nothing to say.
  result?: Check | null;
  // Left out on the first step, and after one that cannot be undone.
  onBack?: () => void;
  // The step's one main button. It reads Next unless the step says otherwise,
  // as the step that saves does. Leave it out while the step has not done what
  // the next one needs. A step whose button first does something and then reads
  // Next keeps the focus on it, since it is the same button. `form` is the id of
  // the form in the step that it submits, so that Enter in a field does too.
  next?: { label?: string; busy?: boolean } & ({ onPress(): void; form?: never } | { form: string; onPress?: never });
  // The way past the step, or out of the flow.
  skip?: Action;
}

export function Step({ title, children, result = null, onBack, next, skip }: StepProps) {
  const opened = useContext(OpenedContext);
  return (
    <Page title={title} announce={opened} className="step">
      {children}
      <CheckResult check={result} />
      {(onBack || next || skip) && (
        <div className="step-actions">
          {onBack && <ActionButton key="back" label="Back" onPress={onBack} />}
          {next && <ActionButton key="next" {...next} label={next.label ?? "Next"} primary />}
          {skip && (
            <div key="skip" className="step-skip">
              <ActionButton {...skip} />
            </div>
          )}
        </div>
      )}
    </Page>
  );
}
