// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A recording's progress, as named steps with states: on Add and in the guided
// first run while it is added, at the end of the chapters flow, and on its page.
//
// The names and the words for the states are here, so that they are the same
// everywhere (UI-9). A name says what the step does and the word beside it says
// how far it is, so that no step reads as done before it is. A file that is in
// the library is "Saved", and a media server that answered is "Delivered".
//
// A screen reader hears each step as it ends, and not its progress; the focus
// stays where it was (UI-3).

import { useState, type ReactNode } from "react";

import { StatusBadge, type Tone } from "./StatusBadge";
import "./guided.css";

export type RecordingStepState = "waiting" | "working" | "done" | "failed" | "canceled";

export type RecordingStep = {
  state: RecordingStepState;
  // More about the step, under its name: how far it is, when it ended, or why
  // it failed.
  note?: ReactNode;
} & (
  | { kind: "download" | "make" | "write" | "save" }
  // The media server by its name. Music Assistant is asked to rescan; a webhook
  // is notified.
  | { kind: "rescan" | "notify"; server: string }
);

function stepName(step: RecordingStep): string {
  switch (step.kind) {
    case "download":
      return "Download";
    case "make":
      return "Make the file";
    // The file is there already, and is written again with its new chapters.
    case "write":
      return "Write the file";
    case "save":
      return "Save to your library";
    case "rescan":
      return `Ask ${step.server} to rescan`;
    case "notify":
      return `Notify ${step.server}`;
  }
}

const TONES: Record<RecordingStepState, Tone> = {
  waiting: "neutral",
  working: "active",
  done: "success",
  failed: "failure",
  canceled: "warning",
};

const WORDS: Record<RecordingStepState, string> = {
  waiting: "Waiting",
  working: "Working",
  done: "Done",
  failed: "Failed",
  canceled: "Canceled",
};

function stateWord(step: RecordingStep): string {
  if (step.kind === "save" && step.state === "done") return "Saved";
  if (step.kind === "rescan" || step.kind === "notify") {
    if (step.state === "done") return "Delivered";
    if (step.state === "failed") return "Not delivered";
  }
  return WORDS[step.state];
}

const ended = (step: RecordingStep) => step.state !== "waiting" && step.state !== "working";

export function RecordingSteps({ label = "Progress", steps }: { label?: string; steps: readonly RecordingStep[] }) {
  // What has ended, in words, and what was last said of it. What had ended
  // before the list was shown is not said: it can be read.
  const now = steps.filter(ended).map((step) => `${stepName(step)}: ${stateWord(step)}.`);
  const [heard, setHeard] = useState({ ended: now, said: "" });
  if (now.join("\n") !== heard.ended.join("\n")) {
    setHeard({ ended: now, said: now.filter((line) => !heard.ended.includes(line)).join(" ") });
  }

  return (
    <div className="recording-steps">
      {/* list-style: none drops list semantics in WebKit/VoiceOver; role restores them. */}
      <ol role="list" aria-label={label}>
        {steps.map((step) => (
          <li key={stepName(step)} data-state={step.state}>
            <span className="recording-steps-name">{stepName(step)}</span>{" "}
            <StatusBadge tone={TONES[step.state]}>{stateWord(step)}</StatusBadge>
            {step.note && <div className="recording-steps-note">{step.note}</div>}
          </li>
        ))}
      </ol>
      <p className="visually-hidden" role="status">
        {heard.said}
      </p>
    </div>
  );
}
