// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A labelled input with its hint and its error (UI-3: form errors are tied to
// their fields and announced). The hint and the error are the input's
// description, so a screen reader reads them with the field; a form that
// refuses a submission focuses its first invalid field, and shows an
// ErrorSummary, which is announced.

import { useId, type InputHTMLAttributes, type ReactNode, type Ref } from "react";

// What ties a control to its label, its hint and its error.
export interface ControlProps {
  id: string;
  "aria-invalid": true | undefined;
  "aria-describedby": string | undefined;
}

export interface FieldProps {
  // The control's id, for a caller that needs to know it; one is made otherwise.
  id?: string;
  className?: string;
  label: string;
  hint?: ReactNode;
  error?: string;
  children: (control: ControlProps) => ReactNode;
}

export interface FormFieldProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "id"> {
  label: string;
  hint?: ReactNode;
  error?: string;
  ref?: Ref<HTMLInputElement>;
}

// The label, hint and error around any one control: a select, a textarea, or
// FormField's input.
export function Field({ id: given, className, label, hint, error, children }: FieldProps) {
  const made = useId();
  const id = given ?? made;
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  const describedBy = [hint ? hintId : null, error ? errorId : null].filter(Boolean).join(" ") || undefined;
  return (
    <div className={className ? `field ${className}` : "field"} data-invalid={error ? "" : undefined}>
      <label htmlFor={id}>{label}</label>
      {hint && (
        <p id={hintId} className="field-hint">
          {hint}
        </p>
      )}
      {children({ id, "aria-invalid": error ? true : undefined, "aria-describedby": describedBy })}
      {error && (
        <p id={errorId} className="field-error">
          <span className="visually-hidden">Error: </span>
          {error}
        </p>
      )}
    </div>
  );
}

export function FormField({ label, hint, error, ref, ...input }: FormFieldProps) {
  return (
    <Field label={label} hint={hint} error={error}>
      {(control) => <input {...input} {...control} ref={ref} />}
    </Field>
  );
}

// What went wrong with a submission, announced as soon as it appears.
export function ErrorSummary({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="error-summary" role="alert">
      <p className="error-summary-title">{title}</p>
      {children}
    </div>
  );
}
