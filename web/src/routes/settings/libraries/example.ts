// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the server says of a library's layout: the paths it gives a sample
// performance, or why it cannot be used (PUB-6). LayoutField shows it.

import { useEffect, useState } from "react";

import type { ErrorResponse, LayoutPreview } from "../../../api/schema";
import { useFetch, type Fetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import { previewLayout } from "./calls";

export type Answer = { layout: string } & ({ preview: LayoutPreview } | { error: ErrorResponse });

// What the server says of ``layout``; null once the session has ended.
export async function exampleOf(fetchFn: Fetch, layout: string, onDenied: () => void): Promise<Answer | null> {
  const result = await previewLayout(fetchFn, layout);
  if (result.ok) return { layout, preview: result.data };
  if (result.denied) {
    onDenied();
    return null;
  }
  return { layout, error: result.error };
}

// The example of the layout that the form called ``form`` starts with, read
// each time it opens, and not again after a save while it stays open.
// ``waiting`` until it is there.
export function useStartingExample(
  form: string | null,
  layout: string | null,
): { waiting: boolean; example: Answer | undefined } {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [read, setRead] = useState<{ form: string; answer: Answer } | null>(null);
  // Another form, or none: what was read for the last one is forgotten, so a
  // form opened again starts from the layout it has then.
  const [shown, setShown] = useState(form);
  if (form !== shown) {
    setShown(form);
    setRead(null);
  }
  const wanted = form !== null && layout !== null && layout.trim() !== "";
  const have = read !== null && read.form === form;
  useEffect(() => {
    if (!wanted || have || form === null || layout === null) return;
    let current = true;
    void exampleOf(fetchFn, layout, onDenied).then((answer) => {
      if (current && answer) setRead({ form, answer });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied, form, layout, wanted, have]);
  return { waiting: wanted && !have, example: have ? read.answer : undefined };
}
