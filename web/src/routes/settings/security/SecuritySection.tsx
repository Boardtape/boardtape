// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen's security section (work package 7.6): the password and
// the sessions (AUTH-5), the API keys (AUTH-7) and the audit log, newest first,
// with paging (AUTH-9). The routes are work package 2.4's.
//
// Inside Home Assistant, Home Assistant signs the person in: Boardtape has no
// session and no password of its own there (ADR-0023 decisions 16 and 17), so
// the section shows the API keys and the audit log only. Setting a password
// from inside Home Assistant is work package 7.18's.
//
// A new key is shown once, in the answer that made it, and is kept nowhere but
// in this component's state until it is put away: never in the list, the
// address or storage, and never asked for again (the server cannot give it).

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import type { ErrorResponse } from "../../../api/schema";
import { ConfirmDialog } from "../../../components/ConfirmDialog";
import { DataTable, type Column } from "../../../components/DataTable";
import { ErrorSummary, Field, FormField } from "../../../components/FormField";
import { insideHomeAssistant } from "../../../lib/home-assistant";
import { useRouter, useUnsavedChanges } from "../../../router/context";
import { useSession } from "../../../session/context";
import { fieldError, useFetch } from "../../../session/http";
import { Time } from "../../../components/Time";
import { useOnDenied } from "../../archive/performances";
import { MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, PASSWORD_RULE } from "../../setup/SetupPage";
import { actionText, actorText, detailsOf, targetText } from "./audit";
import {
  changePassword,
  createKey,
  endOtherSessions,
  listAudit,
  listKeys,
  revokeKey,
  type ApiKeyInfo,
  type AuditEntryInfo,
  type CreatedApiKey,
} from "./calls";

import "./security.css";

export function SecuritySection() {
  // Each change made here is in the audit log: it is read again after one.
  const [changes, setChanges] = useState(0);
  const changed = useCallback(() => setChanges((n) => n + 1), []);
  return (
    <>
      {insideHomeAssistant() ? (
        <p>
          Home Assistant signs you in here, so Boardtape has no password or session of its own to change or end. API keys
          and the audit log are below.
        </p>
      ) : (
        <>
          <Password onChanged={changed} />
          <Sessions onChanged={changed} />
        </>
      )}
      <ApiKeys onChanged={changed} />
      <AuditLog changes={changes} />
    </>
  );
}

// A screen reader skips a message that repeats the last one.
function useSaid(): [string, (text: string) => void] {
  const [said, setSaid] = useState("");
  const say = useCallback((text: string) => setSaid((last) => (last === text ? `${text}\u00a0` : text)), []);
  return [said, say];
}

function Said({ children }: { children: string }) {
  return (
    <p className="settings-said" role="status">
      {children}
    </p>
  );
}

function Refusal({ error }: { error: ErrorResponse }) {
  return <ErrorSummary title={error.message}>{error.hint && <p>{error.hint}</p>}</ErrorSummary>;
}

// ---- The password (AUTH-2, AUTH-5) --------------------------------------------------

type PasswordField = "current" | "next" | "confirm";
type PasswordErrors = Partial<Record<PasswordField, string>>;
const PASSWORD_ORDER: PasswordField[] = ["current", "next", "confirm"];
const EMPTY_PASSWORDS: Record<PasswordField, string> = { current: "", next: "", confirm: "" };

function checkPasswords(values: Record<PasswordField, string>): PasswordErrors {
  const errors: PasswordErrors = {};
  if (values.current === "") errors.current = "Enter the password you sign in with now.";
  if (values.next.length < MIN_PASSWORD_LENGTH) {
    errors.next = `Use at least ${MIN_PASSWORD_LENGTH} characters.`;
  } else if (values.next.length > MAX_PASSWORD_LENGTH) {
    errors.next = `Use at most ${MAX_PASSWORD_LENGTH.toLocaleString("en-GB")} characters.`;
  }
  if (!errors.next && values.confirm !== values.next) errors.confirm = "The two new passwords are not the same.";
  return errors;
}

function Password({ onChanged }: { onChanged(): void }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [values, setValues] = useState(EMPTY_PASSWORDS);
  const [errors, setErrors] = useState<PasswordErrors>({});
  const [refused, setRefused] = useState<ErrorResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [said, say] = useSaid();
  useUnsavedChanges(values.current !== "" || values.next !== "" || values.confirm !== "");

  const currentInput = useRef<HTMLInputElement>(null);
  const nextInput = useRef<HTMLInputElement>(null);
  const confirmInput = useRef<HTMLInputElement>(null);
  // The first field with an error, focused once its error has rendered, so a
  // screen reader reads the field with it.
  const pendingFocus = useRef<PasswordField | null>(null);
  useEffect(() => {
    const inputs = { current: currentInput, next: nextInput, confirm: confirmInput };
    if (pendingFocus.current) inputs[pendingFocus.current].current?.focus();
    pendingFocus.current = null;
  });
  const showErrors = (found: PasswordErrors) => {
    setErrors(found);
    pendingFocus.current = PASSWORD_ORDER.find((f) => found[f]) ?? null;
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setRefused(null);
    const found = checkPasswords(values);
    showErrors(found);
    if (Object.keys(found).length) return;
    setBusy(true);
    const result = await changePassword(fetchFn, values.current, values.next);
    setBusy(false);
    if (result.ok) {
      setValues(EMPTY_PASSWORDS);
      say("Your password is changed. Every other browser signed in as you is signed out.");
      onChanged();
      return;
    }
    if (result.denied) {
      onDenied();
      return;
    }
    const fromServer: PasswordErrors = {};
    const current = fieldError(result.error, "current_password");
    const next = fieldError(result.error, "new_password");
    if (current) fromServer.current = current;
    if (next) fromServer.next = next;
    showErrors(fromServer);
    if (!current && !next) setRefused(result.error);
  };

  const set = (field: PasswordField) => (e: { currentTarget: { value: string } }) => {
    const value = e.currentTarget.value;
    setValues((v) => ({ ...v, [field]: value }));
  };
  const count = Object.keys(errors).length;

  return (
    <>
      <h3>Password</h3>
      <form className="form settings-form" onSubmit={(e) => void submit(e)} noValidate aria-label="Change the password">
        {refused && <Refusal error={refused} />}
        {!refused && count > 0 && (
          <ErrorSummary title={count === 1 ? "One field needs attention." : `${count} fields need attention.`} />
        )}
        <FormField
          ref={currentInput}
          label="Current password"
          name="current-password"
          type="password"
          autoComplete="current-password"
          value={values.current}
          onChange={set("current")}
          readOnly={busy}
          error={errors.current}
        />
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
        <p className="settings-muted">Changing it signs out every other browser signed in as you.</p>
        <div className="form-actions">
          <button type="submit" className="primary" disabled={busy} aria-busy={busy || undefined}>
            Change password
          </button>
        </div>
      </form>
      <Said>{said}</Said>
    </>
  );
}

// ---- Sessions (AUTH-4, AUTH-5) ------------------------------------------------------

function Sessions({ onChanged }: { onChanged(): void }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const session = useSession();
  const { leave } = useRouter();
  const [busy, setBusy] = useState<"others" | "this" | null>(null);
  const [error, setError] = useState<ErrorResponse | null>(null);
  const [said, say] = useSaid();

  const endOthers = async () => {
    setBusy("others");
    setError(null);
    const result = await endOtherSessions(fetchFn);
    setBusy(null);
    if (result.ok) {
      const { ended } = result.data;
      say(
        ended === 0
          ? "No other browser was signed in."
          : `Signed out ${ended === 1 ? "one other browser" : `${ended.toLocaleString("en-GB")} other browsers`}.`,
      );
      onChanged();
    } else if (result.denied) {
      onDenied();
    } else {
      setError(result.error);
    }
  };

  const signOut = async () => {
    setBusy("this");
    setError(null);
    const failed = await session.signOut();
    setBusy(null);
    setError(failed);
  };

  return (
    <>
      <h3>Sessions</h3>
      <p>
        Each browser you sign in with has a session of its own. A session ends after 30 days, or after 7 days without use.
      </p>
      {error && <Refusal error={error} />}
      <div className="settings-actions">
        <button
          type="button"
          onClick={() => void endOthers()}
          disabled={busy !== null}
          aria-busy={busy === "others" || undefined}
        >
          Sign out every other browser
        </button>
        <button
          type="button"
          onClick={() => leave(() => void signOut())}
          disabled={busy !== null}
          aria-busy={busy === "this" || undefined}
        >
          Sign out of this browser
        </button>
      </div>
      <Said>{said}</Said>
    </>
  );
}

// ---- API keys (AUTH-7) --------------------------------------------------------------

type Keys =
  | { kind: "loading" }
  | { kind: "loaded"; rows: ApiKeyInfo[]; nextCursor: string | null }
  | { kind: "failed"; error: ErrorResponse };

function ApiKeys({ onChanged }: { onChanged(): void }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [keys, setKeys] = useState<Keys>({ kind: "loading" });
  const [more, setMore] = useState<{ busy: boolean; error: ErrorResponse | null }>({ busy: false, error: null });
  const [created, setCreated] = useState<CreatedApiKey | null>(null);
  const [revoking, setRevoking] = useState<ApiKeyInfo | null>(null);
  const [revokeBusy, setRevokeBusy] = useState(false);
  const [revokeError, setRevokeError] = useState<ErrorResponse | null>(null);
  const [said, say] = useSaid();

  useEffect(() => {
    let current = true;
    void listKeys(fetchFn).then((result) => {
      if (!current) return;
      if (result.ok) setKeys({ kind: "loaded", rows: result.data.items, nextCursor: result.data.next_cursor });
      else if (result.denied) onDenied();
      else setKeys({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied]);

  const loadMore = async () => {
    if (keys.kind !== "loaded" || keys.nextCursor === null) return;
    setMore({ busy: true, error: null });
    const result = await listKeys(fetchFn, keys.nextCursor);
    if (result.ok) {
      setMore({ busy: false, error: null });
      setKeys((k) => (k.kind === "loaded" ? { kind: "loaded", ...appended(k.rows, result.data) } : k));
    } else {
      setMore({ busy: false, error: result.error });
      if (result.denied) onDenied();
    }
  };

  const madeKey = (key: CreatedApiKey) => {
    const { key: secret, ...shown } = key;
    void secret; // only the panel below holds it
    setKeys((k) => (k.kind === "loaded" ? { ...k, rows: [shown, ...k.rows] } : k));
    setCreated(key);
    onChanged();
  };

  const revoke = async () => {
    if (!revoking) return;
    setRevokeBusy(true);
    setRevokeError(null);
    const result = await revokeKey(fetchFn, revoking.id);
    setRevokeBusy(false);
    // A key that is not found was revoked already, perhaps in another tab.
    if (result.ok || result.status === 404) {
      const gone = revoking;
      setKeys((k) => (k.kind === "loaded" ? { ...k, rows: k.rows.filter((r) => r.id !== gone.id) } : k));
      if (created?.id === gone.id) setCreated(null);
      setRevoking(null);
      say(`Revoked ${gone.name}.`);
      onChanged();
    } else if (result.denied) {
      setRevoking(null);
      onDenied();
    } else {
      setRevoking(null);
      setRevokeError(result.error);
    }
  };

  const columns: Column<ApiKeyInfo>[] = [
    { key: "name", header: "Name", cell: (row) => <span className="settings-name">{row.name}</span> },
    { key: "created", header: "Created", cell: (row) => <Time value={row.created_at} /> },
    {
      key: "used",
      header: "Last used",
      cell: (row) => (row.last_used_at ? <Time value={row.last_used_at} /> : <span className="settings-muted">Never</span>),
    },
    {
      key: "revoke",
      header: "Revoke",
      cell: (row) => (
        <button type="button" className="danger" onClick={() => setRevoking(row)}>
          Revoke<span className="visually-hidden"> {row.name}</span>
        </button>
      ),
    },
  ];

  return (
    <>
      <h3>API keys</h3>
      <p>
        An API key lets a script or another program use Boardtape&rsquo;s API as you, without your password: it sends the
        key in its requests as <code>Authorization: Bearer</code> and the key. A key cannot sign in, change the password,
        or make or revoke keys.
      </p>
      {created && <NewKey key={created.id} made={created} onDone={() => setCreated(null)} />}
      <NewKeyForm onCreated={madeKey} />
      {revokeError && <ErrorSummary title={`The key could not be revoked. ${revokeError.message}`} />}
      {keys.kind === "loading" && <p className="empty">Reading the API keys.</p>}
      {keys.kind === "failed" && (
        <ErrorSummary title="The API keys could not be read.">
          <p>{keys.error.message}</p>
          {keys.error.hint && <p>{keys.error.hint}</p>}
        </ErrorSummary>
      )}
      {keys.kind === "loaded" && (
        <>
          <DataTable caption="API keys, newest first" columns={columns} rows={keys.rows} rowKey={(r) => r.id} empty="No API keys." />
          {more.error && <ErrorSummary title={`Could not read more keys. ${more.error.message}`} />}
          {keys.nextCursor !== null && (
            <button type="button" onClick={() => void loadMore()} disabled={more.busy} aria-busy={more.busy || undefined}>
              Show more keys
            </button>
          )}
        </>
      )}
      <Said>{said}</Said>
      <ConfirmDialog
        open={revoking !== null}
        title={`Revoke ${revoking?.name ?? "the key"}?`}
        files="Untouched."
        confirmLabel="Revoke key"
        busy={revokeBusy}
        onConfirm={() => void revoke()}
        onCancel={() => setRevoking(null)}
      >
        <p>Anything that uses it is refused from now on. A revoked key cannot be used again.</p>
      </ConfirmDialog>
    </>
  );
}

function appended<T extends { id: number }>(rows: T[], page: { items: T[]; next_cursor: string | null }) {
  const known = new Set(rows.map((r) => r.id));
  return { rows: [...rows, ...page.items.filter((r) => !known.has(r.id))], nextCursor: page.next_cursor };
}

function NewKeyForm({ onCreated }: { onCreated(key: CreatedApiKey): void }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [name, setName] = useState("");
  const [error, setError] = useState<ErrorResponse | null>(null);
  const [empty, setEmpty] = useState(false);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  useUnsavedChanges(name.trim() !== "");

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setError(null);
    if (name.trim() === "") {
      setEmpty(true);
      input.current?.focus();
      return;
    }
    setEmpty(false);
    setBusy(true);
    const result = await createKey(fetchFn, name.trim());
    setBusy(false);
    if (result.ok) {
      setName("");
      onCreated(result.data);
    } else if (result.denied) {
      onDenied();
    } else {
      setError(result.error);
      if (fieldError(result.error, "name")) input.current?.focus();
    }
  };

  const wrong = empty ? "Name the key: say what will use it." : fieldError(error, "name");
  return (
    <form className="form settings-form" onSubmit={(e) => void submit(e)} noValidate aria-label="Create an API key">
      {error && !fieldError(error, "name") && <Refusal error={error} />}
      <FormField
        ref={input}
        label="Name of a new key"
        hint="What will use it, so that you know which key to revoke."
        name="key-name"
        autoComplete="off"
        maxLength={255}
        value={name}
        readOnly={busy}
        onChange={(e) => {
          setName(e.currentTarget.value);
          setEmpty(false);
        }}
        error={wrong}
        aria-required
      />
      <div className="form-actions">
        <button type="submit" className="primary" disabled={busy} aria-busy={busy || undefined}>
          Create key
        </button>
      </div>
    </form>
  );
}

// The new key, the only time it is shown.
function NewKey({ made, onDone }: { made: CreatedApiKey; onDone(): void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const [said, say] = useSaid();
  useEffect(() => heading.current?.focus(), []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(made.key);
      say("Copied.");
    } catch {
      // Over plain HTTP there is no clipboard API: copy what the field shows.
      field.current?.select();
      say(document.execCommand?.("copy") ? "Copied." : "It could not be copied. The key is selected: copy it from there.");
    }
  };

  return (
    <div className="security-new-key" role="region" aria-labelledby="security-new-key-heading">
      <h4 id="security-new-key-heading" ref={heading} tabIndex={-1}>
        Copy the new key {made.name} now
      </h4>
      <p>
        <strong>This is the only time it is shown.</strong> Boardtape keeps only a hash of it, and cannot show it again. If it
        is lost, revoke it and create another.
      </p>
      <div className="form settings-form">
        <Field label="The new key">
          {(control) => (
            <textarea
              {...control}
              ref={field}
              className="security-key"
              readOnly
              rows={2}
              value={made.key}
              spellCheck={false}
              autoComplete="off"
            />
          )}
        </Field>
        <div className="form-actions">
          <button type="button" onClick={() => void copy()}>
            Copy key
          </button>
          <button type="button" onClick={onDone}>
            I have copied it
          </button>
        </div>
      </div>
      <Said>{said}</Said>
    </div>
  );
}

// ---- The audit log (AUTH-8, AUTH-9) -------------------------------------------------

type Audit =
  | { kind: "loading" }
  | { kind: "loaded"; rows: AuditEntryInfo[]; nextCursor: string | null }
  | { kind: "failed"; error: ErrorResponse };

const AUDIT_COLUMNS: Column<AuditEntryInfo>[] = [
  { key: "when", header: "When", cell: (row) => <Time value={row.occurred_at} /> },
  { key: "who", header: "Who", cell: (row) => actorText(row) },
  { key: "action", header: "Action", cell: (row) => actionText(row.action) },
  { key: "target", header: "Done to", cell: (row) => targetText(row) ?? <span className="settings-muted">Nothing named</span> },
  {
    key: "details",
    header: "Details",
    cell: (row) => {
      const details = detailsOf(row);
      if (details.length === 0) return <span className="settings-muted">None</span>;
      return (
        <ul className="security-details" role="list">
          {details.map(([name, value]) => (
            <li key={name}>
              {name}: {value}
            </li>
          ))}
        </ul>
      );
    },
  },
];

function AuditLog({ changes }: { changes: number }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [audit, setAudit] = useState<Audit>({ kind: "loading" });
  const [more, setMore] = useState<{ busy: boolean; error: ErrorResponse | null }>({ busy: false, error: null });
  // Only the latest request's answer is shown.
  const latest = useRef(0);

  // The first page, and again after a change made in this section: the rows
  // already shown stay until the answer comes.
  useEffect(() => {
    const request = ++latest.current;
    void listAudit(fetchFn).then((result) => {
      if (request !== latest.current) return;
      if (result.ok) {
        setAudit({ kind: "loaded", rows: result.data.items, nextCursor: result.data.next_cursor });
        setMore({ busy: false, error: null });
      } else if (result.denied) {
        onDenied();
      } else {
        setAudit({ kind: "failed", error: result.error });
      }
    });
  }, [fetchFn, onDenied, changes]);

  const loadMore = async () => {
    if (audit.kind !== "loaded" || audit.nextCursor === null) return;
    const request = latest.current;
    setMore({ busy: true, error: null });
    const result = await listAudit(fetchFn, audit.nextCursor);
    if (request !== latest.current) return;
    if (result.ok) {
      setMore({ busy: false, error: null });
      setAudit((a) => (a.kind === "loaded" ? { kind: "loaded", ...appended(a.rows, result.data) } : a));
    } else {
      setMore({ busy: false, error: result.error });
      if (result.denied) onDenied();
    }
  };

  return (
    <>
      <h3>Audit log</h3>
      <p>
        What was done to the account, its keys, the libraries, the plugins and the settings, and by whom. No entry holds a
        password or a key.
      </p>
      {audit.kind === "loading" && <p className="empty">Reading the audit log.</p>}
      {audit.kind === "failed" && (
        <ErrorSummary title="The audit log could not be read.">
          <p>{audit.error.message}</p>
          {audit.error.hint && <p>{audit.error.hint}</p>}
        </ErrorSummary>
      )}
      {audit.kind === "loaded" && (
        <>
          <DataTable
            caption="Audit log, newest first"
            columns={AUDIT_COLUMNS}
            rows={audit.rows}
            rowKey={(r) => r.id}
            empty="Nothing has been recorded yet."
          />
          {more.error && <ErrorSummary title={`Could not read older entries. ${more.error.message}`} />}
          {audit.nextCursor !== null && (
            <button type="button" onClick={() => void loadMore()} disabled={more.busy} aria-busy={more.busy || undefined}>
              Show older entries
            </button>
          )}
        </>
      )}
    </>
  );
}
