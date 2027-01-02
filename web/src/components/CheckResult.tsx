// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What a check found, in place: one line that says it is working, that it
// passed and on what evidence, or that it failed, why, and the way on.
//
// A screen reader hears each of the three when it comes, with the focus where
// it was (UI-3). For that the element has to be on the page before the result
// is: show it from the start, with `check` null until there is something to say.

import type { ReactNode } from "react";

import { ActionButton, type Action } from "./ActionButton";
import { StatusBadge, type Tone } from "./StatusBadge";
import "./guided.css";

export type Check =
  // What is being done: "Connecting to Music Assistant…"
  | { state: "working"; text: string }
  // What is now true, and what shows it.
  | { state: "passed"; text: string; evidence?: ReactNode }
  // The reason, and the way on in words. The action is for a way on that has no
  // control of its own on the step already.
  | { state: "failed"; text: string; wayOn: ReactNode; action?: Action };

const STATES: Record<Check["state"], { word: string; tone: Tone }> = {
  working: { word: "Working", tone: "active" },
  passed: { word: "Done", tone: "success" },
  failed: { word: "Failed", tone: "failure" },
};

export function CheckResult({ check }: { check: Check | null }) {
  const more = check?.state === "passed" ? check.evidence : check?.state === "failed" ? check.wayOn : undefined;
  return (
    <div className="check-result" data-state={check?.state}>
      <div className="check-result-said" role="status">
        {check && (
          <>
            <StatusBadge tone={STATES[check.state].tone}>{STATES[check.state].word}</StatusBadge>{" "}
            <div className="check-result-words">
              <p className="check-result-text">{check.text}</p>
              {more && <p>{more}</p>}
            </div>
          </>
        )}
      </div>
      {/* Outside what is announced: a button is found with Tab, not read out. */}
      {check?.state === "failed" && check.action && <ActionButton {...check.action} />}
    </div>
  );
}
