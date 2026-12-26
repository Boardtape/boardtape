// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A choice of library, for any screen that needs one (LIB-4). Where only one
// library exists, nothing asks: a filter is not shown at all, and a required
// choice is made without asking and said in words. The libraries come from
// useLibraries() (libraries.ts).

import { useEffect, type Ref } from "react";

import { Field } from "../components/FormField";
import { soleLibrary, type LibraryOut } from "./libraries";

export interface LibraryPickerProps {
  id: string;
  label: string;
  libraries: readonly LibraryOut[];
  // The chosen library's id, or null for none.
  value: number | null;
  onChange(id: number | null): void;
  // A filter: the option that chooses no library, such as "All libraries".
  // Without it, a library must be chosen, and the only one is chosen for the
  // user.
  any?: string;
  // Why the form cannot go on, tied to the select as FormField ties one (UI-3).
  error?: string;
  // The select, for a form that gives it the focus; null while nothing asks.
  ref?: Ref<HTMLSelectElement>;
}

// A choice of library. As a filter (`any`), it is not shown while there is
// only one library. As a required choice, the only library is chosen without
// asking and named; with none, nothing is shown, and the screen says why.
export function LibraryPicker({ id, label, libraries, value, onChange, any, error, ref }: LibraryPickerProps) {
  const sole = soleLibrary(libraries);
  const choose = any === undefined && sole !== null && value !== sole.id;
  useEffect(() => {
    if (choose && sole) onChange(sole.id);
  }, [choose, sole, onChange]);

  if (libraries.length === 0) return null;
  if (sole) {
    if (any !== undefined) return null;
    return (
      <p className="library-picker-sole">
        {label}: <strong>{sole.name}</strong>
      </p>
    );
  }
  return (
    <Field id={id} className="library-picker" label={label} error={error}>
      {(control) => (
        <select
          {...control}
          ref={ref}
          value={value === null ? "" : String(value)}
          onChange={(event) => {
            const chosen = event.currentTarget.value;
            onChange(chosen === "" ? null : Number(chosen));
          }}
        >
          {any !== undefined ? (
            <option value="">{any}</option>
          ) : (
            value === null && <option value="">Choose a library</option>
          )}
          {libraries.map((library) => (
            <option key={library.id} value={String(library.id)}>
              {library.name}
            </option>
          ))}
        </select>
      )}
    </Field>
  );
}
