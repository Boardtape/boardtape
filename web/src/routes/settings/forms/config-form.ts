// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The state of a form over a plugin's settings, for any section of Settings:
// what is typed, each field's error, and what to send. ConfigFields shows it.
// A section that needs its own control for one setting (a picker of what the
// player's server offers) leaves that field out of ConfigFields, and reads and
// writes it with `text` and `set`.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import type { ErrorResponse, PluginInfo, PluginInstanceOut } from "../../../api/schema";
import {
  fieldsOf,
  NO_DRAFTS,
  placeProblems,
  submissionOf,
  type ConfigField,
  type Drafts,
  type Errors,
  type Submission,
} from "./fields";

export interface ConfigForm {
  fields: ConfigField[];
  errors: Errors;
  // Whether anything here would be changed by saving.
  dirty: boolean;
  text(name: string): string;
  set(name: string, text: string): void;
  // A secret that is set, to be cleared by saving.
  cleared(name: string): boolean;
  clear(name: string, clear: boolean): void;
  // What to send, or null when a field cannot be sent: its error is then
  // shown, and the first such field focused.
  submit(): Submission | null;
  // Shows a refusal by the server beside its fields, and focuses the first.
  // Returns what it says about none of them.
  refuse(error: ErrorResponse): string[];
  // Forgets what was typed, secrets included: after a save, whose answer says
  // what is still not valid.
  reset(problems: PluginInstanceOut["problems"]): void;
  // The ref of a field's control, for the focus.
  control(name: string): (element: HTMLElement | null) => void;
}

// What a new instance's fields start with, by setting: a suggestion, which is
// not an unsaved change until it is edited.
export type Offered = Readonly<Record<string, string>>;
const NOTHING_OFFERED: Offered = {};

export function useConfigForm(plugin: PluginInfo, instance?: PluginInstanceOut, offered = NOTHING_OFFERED): ConfigForm {
  const fields = useMemo(() => fieldsOf(plugin, instance), [plugin, instance]);
  const [drafts, setDrafts] = useState<Drafts>(() => (instance ? NO_DRAFTS : { text: offered, clear: {} }));
  // An instance whose saved settings are no longer valid opens with why.
  const [errors, setErrors] = useState<Errors>(() => placeProblems(fields, instance?.problems ?? []).errors);
  const controls = useRef(new Map<string, HTMLElement>());
  const focus = useRef<string | null>(null);

  useEffect(() => {
    if (focus.current !== null) controls.current.get(focus.current)?.focus();
    focus.current = null;
  });

  const refs = useRef(new Map<string, (element: HTMLElement | null) => void>());
  const control = useCallback((name: string) => {
    let ref = refs.current.get(name);
    if (!ref) {
      ref = (element) => {
        if (element) controls.current.set(name, element);
        else controls.current.delete(name);
      };
      refs.current.set(name, ref);
    }
    return ref;
  }, []);

  const { submission } = submissionOf(plugin, fields, drafts, instance);
  const start = (f: ConfigField) => (instance ? undefined : offered[f.name]) ?? f.initial;
  const typed = fields.some((f) => drafts.text[f.name] !== undefined && drafts.text[f.name] !== start(f));

  const fail = (found: Errors) => {
    setErrors(found);
    focus.current = fields.find((f) => found[f.name])?.name ?? null;
  };

  return {
    fields,
    errors,
    dirty: typed || Object.keys(submission.secrets).length > 0,
    text: (name) => drafts.text[name] ?? fields.find((f) => f.name === name)?.initial ?? "",
    set: (name, text) => setDrafts((d) => ({ ...d, text: { ...d.text, [name]: text } })),
    cleared: (name) => drafts.clear[name] ?? false,
    clear: (name, clear) =>
      setDrafts((d) => ({ text: { ...d.text, [name]: "" }, clear: { ...d.clear, [name]: clear } })),
    submit: () => {
      const { submission: found, errors: refused } = submissionOf(plugin, fields, drafts, instance);
      fail(refused);
      return Object.keys(refused).length > 0 ? null : found;
    },
    refuse: (error) => {
      const { errors: refused, rest } = placeProblems(fields, error.fields);
      fail(refused);
      return rest;
    },
    reset: (problems) => {
      setDrafts(NO_DRAFTS);
      setErrors(placeProblems(fields, problems).errors);
    },
    control,
  };
}
