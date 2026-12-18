// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A labelled input with its hint and its error (UI-3: form errors are tied to
// their fields and announced). The hint and the error are the input's
// description, so a screen reader reads them with the field; a form that
// refuses a submission focuses its first invalid field, and shows an
// ErrorSummary, which is announced.

import { useId, type InputHTMLAttributes, type ReactNode, type Ref } from "react";

export interface FormFieldProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "id"> {
  label: string;
  hint?: ReactNode;
  error?: string;
  ref?: Ref<HTMLInputElement>;
}

export function FormField({ label, hint, error, ref, ...input }: FormFieldProps) {
  const id = useId();
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  const describedBy = [hint ? hintId : null, error ? errorId : null].filter(Boolean).join(" ") || undefined;
  return (
    <div className="field" data-invalid={error ? "" : undefined}>
      <label htmlFor={id}>{label}</label>
      {hint && (
        <p id={hintId} className="field-hint">
          {hint}
        </p>
      )}
      <input
        {...input}
        ref={ref}
        id={id}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy}
      />
      {error && (
        <p id={errorId} className="field-error">
          <span className="visually-hidden">Error: </span>
          {error}
        </p>
      )}
    </div>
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
