// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A library's layout, with the paths it gives a sample performance as it is
// typed, before it is saved (PUB-6). The server works the paths out, and says
// why a layout cannot be used, beside the field.

import { useEffect, useState, type Ref } from "react";

import type { ErrorResponse, LayoutPreview } from "../../../api/schema";
import { FormField } from "../../../components/FormField";
import { fieldError, useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import { previewLayout } from "./calls";

// How long the layout must settle before the server is asked about it.
export const PREVIEW_DELAY_MS = 250;

type Answer = { layout: string } & ({ preview: LayoutPreview } | { error: ErrorResponse });

export function LayoutField({
  value,
  error,
  onChange,
  ref,
}: {
  value: string;
  error?: string;
  onChange: (value: string) => void;
  ref?: Ref<HTMLInputElement>;
}) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [answer, setAnswer] = useState<Answer | null>(null);

  useEffect(() => {
    if (value.trim() === "") return;
    let current = true;
    const timer = window.setTimeout(() => {
      void previewLayout(fetchFn, value).then((result) => {
        if (!current) return;
        if (result.ok) setAnswer({ layout: value, preview: result.data });
        else if (result.denied) onDenied();
        else setAnswer({ layout: value, error: result.error });
      });
    }, PREVIEW_DELAY_MS);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [fetchFn, onDenied, value]);

  // An answer about an earlier layout is not shown for this one.
  const about = answer?.layout === value ? answer : null;
  const refused = about && "error" in about ? (fieldError(about.error, "path_layout") ?? about.error.message) : undefined;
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
      <div aria-live="polite">{about && "preview" in about && <Paths {...about.preview} />}</div>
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
