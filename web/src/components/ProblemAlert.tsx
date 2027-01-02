// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A problem with its repair: what is wrong, what it affects, and the button
// that starts putting it right.
//
// It is a region with a heading, not a live one: it stands on the page when the
// page opens, and a screen reader would otherwise hear it on each visit. What
// goes wrong while the page is open is said where it happens, by a CheckResult
// or by RecordingSteps.

import { useId, type ReactNode } from "react";

import { ActionButton, type Action } from "./ActionButton";
import { StatusBadge } from "./StatusBadge";
import "./guided.css";

export interface ProblemAlertProps {
  // "failure" when the recording or the task did not come about; "warning" when
  // it did, and something around it needs attention.
  tone: "failure" | "warning";
  title: string;
  // What it affects, and what it does not.
  affects: ReactNode;
  // What else there is to read, such as the files it is about.
  children?: ReactNode;
  // The button that starts the repair.
  repair: Action;
}

export function ProblemAlert({ tone, title, affects, children, repair }: ProblemAlertProps) {
  const id = useId();
  return (
    <section className="problem-alert" data-tone={tone} aria-labelledby={id}>
      <StatusBadge tone={tone}>Needs attention</StatusBadge>
      <h2 id={id}>{title}</h2>
      <p>{affects}</p>
      {children}
      {/* Several problems may each have a "Try again": the title says which. */}
      <ActionButton {...repair} describedBy={id} />
    </section>
  );
}
