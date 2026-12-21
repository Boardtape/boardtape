// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The fields of a plugin's settings, generated from its config_schema (CFG-3),
// each with its error beside it. A secret's field says only whether a value is
// saved, and offers to replace or clear it (CFG-6). One of several lines, such
// as a cookies.txt, is chosen as a file: a password's field would drop its line
// breaks, and a text area would show it.

import { useEffect, useId, useRef, useState } from "react";

import { Field, type ControlProps } from "../../../components/FormField";
import type { ConfigForm } from "./config-form";
import type { ConfigField } from "./fields";

import "./forms.css";

export function ConfigFields({ form, omit = [] }: { form: ConfigForm; omit?: readonly string[] }) {
  return form.fields
    .filter((f) => !omit.includes(f.name))
    .map((field) => <OneField key={field.name} form={form} field={field} />);
}

function OneField({ form, field }: { form: ConfigForm; field: ConfigField }) {
  const { name, label, hint, required, widget } = field;
  const error = form.errors[name];
  if (widget.kind === "switch") {
    return (
      <Check
        ref={form.control(name)}
        label={label}
        hint={hint}
        error={error}
        checked={form.text(name) === "true"}
        onChange={(checked) => form.set(name, String(checked))}
      />
    );
  }
  if (widget.kind === "secret") return <Secret form={form} field={field} />;
  const shared = {
    ref: form.control(name),
    name,
    value: form.text(name),
    onChange: (e: { currentTarget: { value: string } }) => form.set(name, e.currentTarget.value),
    "aria-required": required || undefined,
  };
  // Settings are addresses, names and options, not prose.
  const verbatim = { autoComplete: "off", autoCapitalize: "none", spellCheck: false };
  const render = (control: ControlProps) => {
    if (widget.kind === "choice") {
      return (
        <select {...shared} {...control}>
          {/* While it is not set; also how to unset it. */}
          {(!required || field.initial === "") && <option value="">{widget.unset ?? (required ? "Choose one" : "Not set")}</option>}
          {widget.options.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      );
    }
    if (widget.kind === "number") {
      return <input {...shared} {...control} {...verbatim} type="text" inputMode={widget.integer ? "numeric" : "decimal"} />;
    }
    if (widget.kind === "text" && !widget.multiline) {
      return <input {...shared} {...control} {...verbatim} type="text" className={widget.mono ? "tc" : undefined} />;
    }
    return <textarea {...shared} {...control} {...verbatim} className="tc" rows={4} />;
  };
  return (
    <Field label={label} hint={hint || undefined} error={error}>
      {render}
    </Field>
  );
}

// `locked` while something else in the form has to be done first.
export function Secret({ form, field, locked = false }: { form: ConfigForm; field: ConfigField; locked?: boolean }) {
  const { name, label, hint, required, widget } = field;
  const { isSet, file } = widget.kind === "secret" ? widget : { isSet: false, file: false };
  const cleared = form.cleared(name);
  const state = cleared
    ? "The saved value will be cleared when you save."
    : isSet
      ? `A value is saved, and is never shown. ${file ? "Choose another file" : "Enter another"} to replace it, or leave this empty to keep it.`
      : "No value is saved.";
  return (
    <div className="settings-secret">
      <Field
        label={label}
        hint={
          <>
            {hint} <strong>{state}</strong>
          </>
        }
        error={form.errors[name]}
      >
        {(control) => {
          const shared = {
            ...control,
            ref: form.control(name),
            name,
            "aria-required": (required && !isSet) || undefined,
            disabled: cleared || locked,
          };
          if (file) return <SecretFile {...shared} chosen={form.text(name) !== ""} onText={(text) => form.set(name, text)} />;
          return (
            <input
              {...shared}
              type="password"
              // Not a sign-in: no saved password belongs here.
              autoComplete="new-password"
              value={form.text(name)}
              onChange={(e) => form.set(name, e.currentTarget.value)}
            />
          );
        }}
      </Field>
      {isSet && <Check label={`Clear the saved ${label}`} checked={cleared} onChange={(on) => form.clear(name, on)} />}
    </div>
  );
}

// Well over any such file, and what the API takes in one request.
const MAX_FILE_BYTES = 512 * 1024;

// Reads the file that is chosen. Only its name is shown, and only until the
// form is saved.
function SecretFile({
  ref,
  chosen,
  onText,
  ...control
}: ControlProps & {
  ref: (element: HTMLElement | null) => void;
  name: string;
  disabled: boolean;
  "aria-required": true | undefined;
  chosen: boolean;
  onText: (text: string) => void;
}) {
  // What came of the last file, and whether its text is in the form: once that
  // is saved, or not wanted any more, there is nothing to say of it.
  const [last, setLast] = useState({ said: "", taken: false });
  const input = useRef<HTMLInputElement>(null);
  // The browser goes on naming a file that the form has let go of.
  useEffect(() => {
    if (!chosen && input.current) input.current.value = "";
  }, [chosen]);
  const choose = async (file: File) => {
    const refuse = (said: string) => {
      onText("");
      setLast({ said, taken: false });
      if (input.current) input.current.value = "";
    };
    if (file.size > MAX_FILE_BYTES) {
      refuse(`${file.name} was not read: it is larger than 512 KiB.`);
      return;
    }
    let text: string;
    try {
      text = new TextDecoder().decode(await file.arrayBuffer());
    } catch {
      refuse(`The browser could not read ${file.name}.`);
      return;
    }
    if (text === "") {
      refuse(`${file.name} is empty.`);
      return;
    }
    onText(text);
    setLast({ said: `${file.name} is chosen, and not saved yet.`, taken: true });
  };
  return (
    <>
      <input
        {...control}
        ref={(element) => {
          input.current = element;
          ref(element);
        }}
        type="file"
        // Choosing starts afresh: the same file, corrected since, is read
        // again, and choosing none leaves none.
        onClick={(e) => {
          e.currentTarget.value = "";
          onText("");
        }}
        onChange={(e) => {
          const file = e.currentTarget.files?.[0];
          if (file) void choose(file);
        }}
      />
      <p role="status">{last.taken === chosen ? last.said : ""}</p>
    </>
  );
}

// A box to tick, its label beside it, with its hint and its error.
export function Check({
  ref,
  label,
  hint,
  error,
  checked,
  onChange,
}: {
  ref?: (element: HTMLElement | null) => void;
  label: string;
  hint?: string;
  error?: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  const id = useId();
  const describedBy = [hint ? `${id}-hint` : null, error ? `${id}-error` : null].filter(Boolean).join(" ") || undefined;
  return (
    <div className="settings-check">
      <input
        ref={ref}
        id={id}
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.currentTarget.checked)}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy}
      />
      <label htmlFor={id}>{label}</label>
      {hint && (
        <p id={`${id}-hint`} className="field-hint">
          {hint}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} className="field-error">
          <span className="visually-hidden">Error: </span>
          {error}
        </p>
      )}
    </div>
  );
}
