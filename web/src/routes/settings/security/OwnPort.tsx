// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Boardtape's own port, inside Home Assistant (HA-10, ADR-0023 decision 26,
// work package 7.18): what it exposes, whether it is on, and the username and
// password that sign in there. A user Home Assistant's sign-in made has
// neither, and sets them here without a current password (AUTH-2's rule
// applies); once set, the password is changed with the current one (the
// form SecuritySection.tsx passes as `change`), or reset without it when it is
// lost (ResetPassword.tsx, ADR-0032).

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import type { ErrorResponse } from "../../../api/schema";
import { ErrorSummary, FormField } from "../../../components/FormField";
import { useUnsavedChanges } from "../../../router/context";
import { fieldError, useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import { MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, PASSWORD_RULE } from "../../setup/SetupPage";
import { account, firstPassword, ownPort, type SessionInfo } from "./calls";
import { Refusal, Said } from "./feedback";
import { ResetPassword } from "./ResetPassword";
import { useSaid } from "./said";

type Loaded<T> = { kind: "loading" } | { kind: "loaded"; value: T } | { kind: "failed"; error: ErrorResponse };

export function OwnPort({ onChanged, change }: { onChanged(): void; change: ReactNode }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [port, setPort] = useState<Loaded<number | null>>({ kind: "loading" });
  const [user, setUser] = useState<Loaded<SessionInfo>>({ kind: "loading" });
  // Said here, not in the form, which is gone once the password is set.
  const [said, say] = useSaid();

  // Read again once a first password is set.
  const [reads, setReads] = useState(0);

  useEffect(() => {
    let current = true;
    void ownPort(fetchFn).then((result) => {
      if (!current) return;
      if (result.ok) setPort({ kind: "loaded", value: result.data });
      else if (result.denied) onDenied();
      else setPort({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied]);

  useEffect(() => {
    let current = true;
    void account(fetchFn).then((result) => {
      if (!current) return;
      if (result.ok) setUser({ kind: "loaded", value: result.data });
      else if (result.denied) onDenied();
      else setUser({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied, reads]);

  const set = () => {
    say("Your username and password are set. Sign in with them on Boardtape's own port.");
    setReads((n) => n + 1);
    onChanged();
  };

  const reset = () => {
    say("Your password is reset. Every browser signed in as you on Boardtape's own port is signed out. Your API keys still work.");
    onChanged();
  };

  return (
    <>
      <h3>Boardtape&rsquo;s own port</h3>
      <p>
        Home Assistant signs you in here. Boardtape can also have a port of its own, for the bookmarklet in a browser
        that is not signed in to Home Assistant, and for API clients. It serves every screen and the API under{" "}
        <code>/boardtape/</code>, and asks for a Boardtape username and password, or an API key: Home Assistant&rsquo;s
        sign-in does not count there.
      </p>
      <PortState port={port} />
      {user.kind === "loading" && <p className="empty">Reading your Boardtape sign-in.</p>}
      {user.kind === "failed" && (
        <ErrorSummary title="Your Boardtape sign-in could not be read.">
          <p>{user.error.message}</p>
        </ErrorSummary>
      )}
      {user.kind === "loaded" &&
        (user.value.has_password ? (
          <>
            <p>
              You sign in there as <strong>{user.value.username}</strong>. To change your password, give the current one.
            </p>
            {change}
            <ResetPassword onReset={reset} />
          </>
        ) : (
          <FirstPassword onSet={set} />
        ))}
      <Said>{said}</Said>
    </>
  );
}

function PortState({ port }: { port: Loaded<number | null> }) {
  if (port.kind === "loading") return <p className="empty">Reading whether it is on.</p>;
  if (port.kind === "failed") {
    return (
      <ErrorSummary title="Whether the own port is on could not be read.">
        <p>{port.error.message}</p>
      </ErrorSummary>
    );
  }
  if (port.value === null) {
    return (
      <p>
        It is <strong>off</strong>. It is turned on in the Boardtape app&rsquo;s configuration in Home Assistant. You can
        set your username and password first.
      </p>
    );
  }
  return (
    <p>
      It is <strong>on</strong>, at the app&rsquo;s port {port.value}. Open Boardtape at the port of this computer that
      the app&rsquo;s network settings in Home Assistant give for it, followed by <code>/boardtape/</code>, using the
      computer&rsquo;s IP address or a name listed under <strong>Host names for the own port</strong>, on the Boardtape
      app&rsquo;s <strong>Configuration</strong> tab in Home Assistant: any other name is refused.
    </p>
  );
}

type FirstField = "username" | "next" | "confirm";
type FirstErrors = Partial<Record<FirstField, string>>;
const FIRST_ORDER: FirstField[] = ["username", "next", "confirm"];
const EMPTY: Record<FirstField, string> = { username: "", next: "", confirm: "" };

function check(values: Record<FirstField, string>): FirstErrors {
  const errors: FirstErrors = {};
  if (values.username.trim() === "") errors.username = "Enter a username to sign in with.";
  if (values.next.length < MIN_PASSWORD_LENGTH) {
    errors.next = `Use at least ${MIN_PASSWORD_LENGTH} characters.`;
  } else if (values.next.length > MAX_PASSWORD_LENGTH) {
    errors.next = `Use at most ${MAX_PASSWORD_LENGTH.toLocaleString("en-GB")} characters.`;
  }
  if (!errors.next && values.confirm !== values.next) errors.confirm = "The two passwords are not the same.";
  return errors;
}

function FirstPassword({ onSet }: { onSet(): void }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [values, setValues] = useState(EMPTY);
  const [errors, setErrors] = useState<FirstErrors>({});
  const [refused, setRefused] = useState<ErrorResponse | null>(null);
  const [busy, setBusy] = useState(false);
  useUnsavedChanges(values.username !== "" || values.next !== "" || values.confirm !== "");

  const usernameInput = useRef<HTMLInputElement>(null);
  const nextInput = useRef<HTMLInputElement>(null);
  const confirmInput = useRef<HTMLInputElement>(null);
  // The first field with an error, focused once its error has rendered.
  const pendingFocus = useRef<FirstField | null>(null);
  useEffect(() => {
    const inputs = { username: usernameInput, next: nextInput, confirm: confirmInput };
    if (pendingFocus.current) inputs[pendingFocus.current].current?.focus();
    pendingFocus.current = null;
  });
  const showErrors = (found: FirstErrors) => {
    setErrors(found);
    pendingFocus.current = FIRST_ORDER.find((f) => found[f]) ?? null;
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setRefused(null);
    const found = check(values);
    showErrors(found);
    if (Object.keys(found).length) return;
    setBusy(true);
    const result = await firstPassword(fetchFn, values.username.trim(), values.next);
    setBusy(false);
    if (result.ok) {
      setValues(EMPTY);
      onSet();
      return;
    }
    if (result.denied) {
      onDenied();
      return;
    }
    const fromServer: FirstErrors = {};
    const username = fieldError(result.error, "username");
    const next = fieldError(result.error, "new_password");
    if (username) fromServer.username = username;
    if (next) fromServer.next = next;
    showErrors(fromServer);
    if (!username && !next) setRefused(result.error);
  };

  const set = (field: FirstField) => (e: { currentTarget: { value: string } }) => {
    const value = e.currentTarget.value;
    setValues((v) => ({ ...v, [field]: value }));
  };
  const count = Object.keys(errors).length;

  return (
    <>
      <p>You have no Boardtape password yet. Choose a username and a password to sign in with there.</p>
      <form
        className="form settings-form"
        onSubmit={(e) => void submit(e)}
        noValidate
        aria-label="Set a username and password"
      >
        {refused && <Refusal error={refused} />}
        {!refused && count > 0 && (
          <ErrorSummary title={count === 1 ? "One field needs attention." : `${count} fields need attention.`} />
        )}
        <FormField
          ref={usernameInput}
          label="Username"
          name="username"
          autoComplete="username"
          value={values.username}
          onChange={set("username")}
          readOnly={busy}
          error={errors.username}
        />
        <FormField
          ref={nextInput}
          label="Password"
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
          label="Confirm the password"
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
            Set username and password
          </button>
        </div>
      </form>
    </>
  );
}
