// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// First-run setup: the one-time setup token from the server's log, and the
// first administrator's username and password, with confirmation (SETUP-4).
// The password rule is shown before submission (AUTH-2). Never shown inside
// Home Assistant, which has no setup (ADR-0023 decision 17). Setup signs the
// new administrator in (#121), and the shell then opens the wizard's second
// step, the first library (FirstLibraryPage.tsx), which ends on the screen
// first asked for, or the Archive. A refusal shows the server's message and hint: for a
// host the wizard is not served to, they say what to do instead (SETUP-3).

import { useEffect, useRef, useState, type FormEvent } from "react";

import type { ErrorResponse } from "../../api";
import { ErrorSummary, FormField } from "../../components/FormField";
import { fieldError, useFetch } from "../../session/http";
import { useSession } from "../../session/context";
import { Gate } from "../../shell/Gate";
import { Page } from "../../shell/Page";
import { createAdministrator } from "./calls";

// AUTH-2. The server checks the same rule, and its answer is shown when it
// refuses; the check here only saves a round trip.
export const MIN_PASSWORD_LENGTH = 12;
export const MAX_PASSWORD_LENGTH = 1024;
export const PASSWORD_RULE = `At least ${MIN_PASSWORD_LENGTH} characters, and at most ${MAX_PASSWORD_LENGTH.toLocaleString("en-GB")}. Any characters will do.`;

type Field = "token" | "username" | "password" | "confirm";
type Errors = Partial<Record<Field, string>>;
const ORDER: Field[] = ["token", "username", "password", "confirm"];

function check(values: Record<Field, string>): Errors {
  const errors: Errors = {};
  if (!values.token.trim()) errors.token = "Enter the setup token from the server's log.";
  if (!values.username.trim()) errors.username = "Choose a username.";
  if (values.password.length < MIN_PASSWORD_LENGTH) {
    errors.password = `Use at least ${MIN_PASSWORD_LENGTH} characters.`;
  } else if (values.password.length > MAX_PASSWORD_LENGTH) {
    errors.password = `Use at most ${MAX_PASSWORD_LENGTH.toLocaleString("en-GB")} characters.`;
  }
  if (!errors.password && values.confirm !== values.password) errors.confirm = "The two passwords are not the same.";
  return errors;
}

export function SetupPage() {
  const fetchFn = useFetch();
  const session = useSession();
  const [values, setValues] = useState<Record<Field, string>>({ token: "", username: "", password: "", confirm: "" });
  const [errors, setErrors] = useState<Errors>({});
  const [refused, setRefused] = useState<ErrorResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const tokenInput = useRef<HTMLInputElement>(null);
  const usernameInput = useRef<HTMLInputElement>(null);
  const passwordInput = useRef<HTMLInputElement>(null);
  const confirmInput = useRef<HTMLInputElement>(null);
  // The first field with an error, focused once its error has rendered, so a
  // screen reader reads the field with it.
  const pendingFocus = useRef<Field | null>(null);
  useEffect(() => {
    const inputs = { token: tokenInput, username: usernameInput, password: passwordInput, confirm: confirmInput };
    if (pendingFocus.current) inputs[pendingFocus.current].current?.focus();
    pendingFocus.current = null;
  });
  const focusFirst = (found: Errors) => {
    pendingFocus.current = ORDER.find((f) => found[f]) ?? null;
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setRefused(null);
    const found = check(values);
    setErrors(found);
    if (Object.keys(found).length) {
      focusFirst(found);
      return;
    }
    setBusy(true);
    const error = await createAdministrator(fetchFn, {
      token: values.token.trim(),
      username: values.username,
      password: values.password,
    });
    if (error) {
      setBusy(false);
      setRefused(error);
      const fromServer: Errors = {};
      for (const f of ["token", "username", "password"] as const) {
        const message = fieldError(error, f);
        if (message) fromServer[f] = message;
      }
      setErrors(fromServer);
      focusFirst(fromServer);
      return;
    }
    await session.refresh();
  };

  const set = (field: Field) => (e: { target: { value: string } }) =>
    setValues((v) => ({ ...v, [field]: e.target.value }));
  const count = Object.keys(errors).length;

  return (
    <Gate>
      <Page title="Set up Boardtape">
        <p>
          Create the administrator. The setup token is in the server's log, printed when it started; it works once.
        </p>
        {refused && (
          <ErrorSummary title={refused.message}>{refused.hint && <p>{refused.hint}</p>}</ErrorSummary>
        )}
        {!refused && count > 0 && (
          <ErrorSummary title={count === 1 ? "One field needs attention." : `${count} fields need attention.`} />
        )}
        <form className="form" onSubmit={(e) => void submit(e)} noValidate>
          <FormField
            ref={tokenInput}
            label="Setup token"
            name="token"
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            className="tc"
            value={values.token}
            onChange={set("token")}
            error={errors.token}
          />
          <FormField
            ref={usernameInput}
            label="Username"
            name="username"
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            value={values.username}
            onChange={set("username")}
            error={errors.username}
          />
          <FormField
            ref={passwordInput}
            label="Password"
            name="password"
            type="password"
            autoComplete="new-password"
            hint={PASSWORD_RULE}
            value={values.password}
            onChange={set("password")}
            error={errors.password}
          />
          <FormField
            ref={confirmInput}
            label="Confirm the password"
            name="confirm"
            type="password"
            autoComplete="new-password"
            value={values.confirm}
            onChange={set("confirm")}
            error={errors.confirm}
          />
          <button type="submit" className="primary" disabled={busy} aria-busy={busy || undefined}>
            Create the administrator
          </button>
        </form>
      </Page>
    </Gate>
  );
}
