// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The fields of a plugin's settings, generated from its config_schema (CFG-3),
// each with its error beside it. A secret's field says only whether a value is
// saved, and offers to replace or clear it (CFG-6).

import { useId } from "react";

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
  if (widget.kind === "secret") return <Secret form={form} field={field} isSet={widget.isSet} />;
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

function Secret({ form, field, isSet }: { form: ConfigForm; field: ConfigField; isSet: boolean }) {
  const { name, label, hint, required } = field;
  const cleared = form.cleared(name);
  const state = cleared
    ? "The saved value will be cleared when you save."
    : isSet
      ? "A value is saved, and is never shown. Enter another to replace it, or leave this empty to keep it."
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
        {(control) => (
          <input
            {...control}
            ref={form.control(name)}
            type="password"
            name={name}
            // Not a sign-in: no saved password belongs here.
            autoComplete="new-password"
            value={form.text(name)}
            onChange={(e) => form.set(name, e.currentTarget.value)}
            aria-required={(required && !isSet) || undefined}
            disabled={cleared}
          />
        )}
      </Field>
      {isSet && <Check label={`Clear the saved ${label}`} checked={cleared} onChange={(on) => form.clear(name, on)} />}
    </div>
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
