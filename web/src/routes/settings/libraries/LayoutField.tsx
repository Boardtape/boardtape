// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A library's layout, with the paths it gives a sample performance as it is
// typed, before it is saved (PUB-6). The server works the paths out, and says
// why a layout cannot be used, beside the field.
//
// The example stands above the form's buttons, so its arrival moves them. The
// example of the layout a form starts with is therefore read before the form
// shows (example.ts), and while the next one is on its way the last
// one stays: a press on a button is not lost to the example coming in under it.

import { useEffect, useState, type Ref } from "react";

import type { LayoutPreview } from "../../../api/schema";
import { FormField } from "../../../components/FormField";
import { fieldError, useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import { exampleOf, type Answer } from "./example";

// How long the layout must settle before the server is asked about it.
export const PREVIEW_DELAY_MS = 250;

export function LayoutField({
  value,
  first,
  error,
  onChange,
  ref,
}: {
  value: string;
  // The server's answer about the layout the form starts with, read before it showed.
  first?: Answer;
  error?: string;
  onChange: (value: string) => void;
  ref?: Ref<HTMLInputElement>;
}) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [answer, setAnswer] = useState<Answer | null>(first ?? null);
  const empty = value.trim() === "";
  const known = answer?.layout === value;

  useEffect(() => {
    if (empty || known) return;
    let current = true;
    const timer = window.setTimeout(() => {
      void exampleOf(fetchFn, value, onDenied).then((got) => {
        if (current && got) setAnswer(got);
      });
    }, PREVIEW_DELAY_MS);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [fetchFn, onDenied, value, empty, known]);

  // A refusal of an earlier layout is not said of this one; the last example
  // stays until the next comes, unless the layout was refused or is empty.
  const about = known ? answer : null;
  const refused = about && "error" in about ? (fieldError(about.error, "path_layout") ?? about.error.message) : undefined;
  const shown = !empty && answer && "preview" in answer ? answer.preview : null;
  return (
    <div className="library-layout">
      <FormField
        ref={ref}
        label="Layout"
        name="path_layout"
        className="tc"
        autoComplete="off"
        autoCapitalize="none"
        spellCheck={false}
        hint={
          <>
            Where each performance's files go in the library: folders and a file name that ends in .m4a. It can use{" "}
            {"{performer}"}, {"{title}"}, {"{date}"} and {"{source_id}"}, the recording's id at its source.
          </>
        }
        value={value}
        error={error ?? refused}
        onChange={(e) => onChange(e.currentTarget.value)}
        aria-required
      />
      <div aria-live="polite" aria-busy={(!empty && !known) || undefined}>
        {shown && <Paths {...shown} />}
      </div>
    </div>
  );
}

function Paths({ sample, audio, cue, cover }: LayoutPreview) {
  const about = [sample.title, sample.performer && `by ${sample.performer}`, sample.date && `on ${sample.date}`];
  return (
    <div className="library-preview">
      <p>For example, {about.filter(Boolean).join(" ")}:</p>
      <ul role="list" className="tc">
        {[audio, cue, cover].map((path) => (
          <li key={path}>{path}</li>
        ))}
      </ul>
    </div>
  );
}
