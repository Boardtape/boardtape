// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Sign in with a username and password (AUTH-1). Never shown inside Home
// Assistant, where Home Assistant's sign-in is the only one. Once signed in,
// the shell opens the screen the user asked for, or the Archive. When the
// session ended under a screen that was open, the page stands in that screen's
// place and says so (`ended`); the screen is behind it as it was (#505).

import { useEffect, useRef, useState, type FormEvent, type RefObject } from "react";

import type { ErrorResponse } from "../../api";
import { ErrorSummary, FormField } from "../../components/FormField";
import { useSession } from "../../session/context";
import { useFetch } from "../../session/http";
import { Gate } from "../../shell/Gate";
import { Page } from "../../shell/Page";
import { signIn } from "./calls";

interface Missing {
  username?: string;
  password?: string;
}

export function SignInPage({ ended = false }: { ended?: boolean }) {
  const fetchFn = useFetch();
  const session = useSession();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [missing, setMissing] = useState<Missing>({});
  const [refused, setRefused] = useState<ErrorResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const usernameInput = useRef<HTMLInputElement>(null);
  const passwordInput = useRef<HTMLInputElement>(null);
  // Focused once the page has rendered the error, so it is read with the field.
  const pendingFocus = useRef<RefObject<HTMLInputElement | null> | null>(null);
  useEffect(() => {
    pendingFocus.current?.current?.focus();
    pendingFocus.current = null;
  });

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const blank: Missing = {
      username: username.trim() ? undefined : "Enter your username.",
      password: password ? undefined : "Enter your password.",
    };
    setMissing(blank);
    setRefused(null);
    if (blank.username || blank.password) {
      pendingFocus.current = blank.username ? usernameInput : passwordInput;
      return;
    }
    setBusy(true);
    const error = await signIn(fetchFn, { username, password });
    if (error) {
      setBusy(false);
      setRefused(error);
      setPassword("");
      pendingFocus.current = passwordInput;
      return;
    }
    await session.refresh();
  };

  const problems = missing.username || missing.password;
  return (
    <Gate>
      <Page title="Sign in" announce={ended}>
        {ended && (
          <div className="gate-notice" role="alert">
            <p>
              <strong>Your session has ended.</strong> Sign in again to go on where you were. What you typed is still
              there, but anything you had not saved still needs saving.
            </p>
          </div>
        )}
        {refused && (
          <ErrorSummary title={refused.message}>{refused.hint && <p>{refused.hint}</p>}</ErrorSummary>
        )}
        {problems && <ErrorSummary title="Fill in both fields to sign in." />}
        <form className="form" onSubmit={(e) => void submit(e)} noValidate>
          <FormField
            ref={usernameInput}
            label="Username"
            name="username"
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            error={missing.username}
          />
          <FormField
            ref={passwordInput}
            label="Password"
            name="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            error={missing.password}
          />
          <button type="submit" className="primary" disabled={busy} aria-busy={busy || undefined}>
            Sign in
          </button>
        </form>
      </Page>
    </Gate>
  );
}
