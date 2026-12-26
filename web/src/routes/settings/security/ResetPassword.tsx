// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Resetting a lost password for Boardtape's own port, inside Home Assistant
// (HA-10, ADR-0032): a new password without the current one, since Home
// Assistant's sign-in is the authority there. It stands below the change form,
// and says before anything is sent that the reset ends the sessions and leaves
// the API keys working. The form opens on request, so that the page does not
// show two sets of password fields to someone who only wants to change theirs.

import { useEffect, useRef, useState, type FormEvent } from "react";

import type { ErrorResponse } from "../../../api/schema";
import { ErrorSummary, FormField } from "../../../components/FormField";
import { useUnsavedChanges } from "../../../router/context";
import { fieldError, useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import { MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, PASSWORD_RULE } from "../../setup/SetupPage";
import { resetPassword } from "./calls";
import { Refusal } from "./feedback";

export function ResetPassword({ onReset }: { onReset(): void }) {
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  // Closing the form takes the focused button away: the focus goes back to the
  // one that opened it.
  const closed = useRef(false);
  useEffect(() => {
    if (!open && closed.current) opener.current?.focus();
    closed.current = false;
  }, [open]);
  const close = () => {
    closed.current = true;
    setOpen(false);
  };

  return (
    <section className="security-reset" aria-labelledby="security-reset-password">
      <h4 id="security-reset-password">If you have lost the password</h4>
      <p>
        You can set a new one here without the current one, because you came through Home Assistant. Resetting it signs
        out every browser signed in as you on Boardtape&rsquo;s own port. Your API keys keep working: revoke any you no
        longer trust, under <strong>API keys</strong> below.
      </p>
      {open ? (
        <ResetForm
          onCancel={close}
          onReset={() => {
            close();
            onReset();
          }}
        />
      ) : (
        <button ref={opener} type="button" onClick={() => setOpen(true)}>
          Reset a lost password
        </button>
      )}
    </section>
  );
}

type ResetField = "next" | "confirm";
type ResetErrors = Partial<Record<ResetField, string>>;
const EMPTY: Record<ResetField, string> = { next: "", confirm: "" };

function check(values: Record<ResetField, string>): ResetErrors {
  if (values.next.length < MIN_PASSWORD_LENGTH) return { next: `Use at least ${MIN_PASSWORD_LENGTH} characters.` };
  if (values.next.length > MAX_PASSWORD_LENGTH) {
    return { next: `Use at most ${MAX_PASSWORD_LENGTH.toLocaleString("en-GB")} characters.` };
  }
  return values.confirm === values.next ? {} : { confirm: "The two new passwords are not the same." };
}

function ResetForm({ onReset, onCancel }: { onReset(): void; onCancel(): void }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [values, setValues] = useState(EMPTY);
  const [errors, setErrors] = useState<ResetErrors>({});
  const [refused, setRefused] = useState<ErrorResponse | null>(null);
  const [busy, setBusy] = useState(false);
  useUnsavedChanges(values.next !== "" || values.confirm !== "");

  const nextInput = useRef<HTMLInputElement>(null);
  const confirmInput = useRef<HTMLInputElement>(null);
  // The field to focus once it has rendered: the first one when the form opens,
  // then the one with an error, so a screen reader reads the field with it.
  const pendingFocus = useRef<ResetField | null>("next");
  useEffect(() => {
    const inputs = { next: nextInput, confirm: confirmInput };
    if (pendingFocus.current) inputs[pendingFocus.current].current?.focus();
    pendingFocus.current = null;
  });
  const showErrors = (found: ResetErrors) => {
    setErrors(found);
    pendingFocus.current = found.next ? "next" : found.confirm ? "confirm" : null;
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setRefused(null);
    const found = check(values);
    showErrors(found);
    if (Object.keys(found).length) return;
    setBusy(true);
    const result = await resetPassword(fetchFn, values.next);
    setBusy(false);
    if (result.ok) {
      onReset();
      return;
    }
    if (result.denied) {
      onDenied();
      return;
    }
    const next = fieldError(result.error, "new_password");
    if (next) showErrors({ next });
    else setRefused(result.error);
  };

  const set = (field: ResetField) => (e: { currentTarget: { value: string } }) => {
    const value = e.currentTarget.value;
    setValues((v) => ({ ...v, [field]: value }));
  };

  return (
    <form
      className="form settings-form"
      onSubmit={(e) => void submit(e)}
      noValidate
      aria-label="Reset the password without the current one"
    >
      {refused && <Refusal error={refused} />}
      {!refused && Object.keys(errors).length > 0 && <ErrorSummary title="One field needs attention." />}
      <FormField
        ref={nextInput}
        label="New password"
        name="new-password"
        type="password"
        autoComplete="new-password"
        hint={PASSWORD_RULE}
        value={values.next}
        onChange={set("next")}
        readOnly={busy}
        error={errors.next}
      />
      <FormField
        ref={confirmInput}
        label="Confirm the new password"
        name="confirm-password"
        type="password"
        autoComplete="new-password"
        value={values.confirm}
        onChange={set("confirm")}
        readOnly={busy}
        error={errors.confirm}
      />
      <div className="form-actions">
        <button type="submit" className="primary" disabled={busy} aria-busy={busy || undefined}>
          Reset password
        </button>
        <button type="button" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
      </div>
    </form>
  );
}
