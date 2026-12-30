// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The setup wizard's second step: the first library (SETUP-5, LIB-1, LIB-3).
// Setup has signed the new administrator in; this step offers to create a
// library in a folder on the server, and can be skipped. Either way it ends on
// the screen first asked for, or the Archive. Once a library exists, its
// address leads there too. Never shown inside Home Assistant, which has no
// setup (ADR-0023 decision 17).
//
// The folder is the path as the server sees it, which in a container is the
// path inside the container (LIB-3). The server writes the library marker
// there, and refuses a folder that does not exist, cannot be written, or holds
// another library already; its message and hint are shown with the field.
// There is no adopt step in v0.1. A retry points the same storage instance at
// the new folder, so a refusal leaves nothing extra behind.

import { useEffect, useRef, useState, type FormEvent } from "react";

import type { ErrorResponse } from "../../api";
import { ErrorSummary, FormField } from "../../components/FormField";
import { ComposeLibraryFolder } from "../../components/ComposeLibraryFolder";
import { CONTAINER_LIBRARY_FOLDER } from "../../lib/server-paths";
import { useRouter } from "../../router/context";
import { Redirect } from "../../router/router";
import { HOME } from "../../router/routes";
import { fieldError, useFetch } from "../../session/http";
import { Gate, Loading, Unavailable } from "../../shell/Gate";
import { Page } from "../../shell/Page";
import { anyLibrary, createFirstLibrary } from "./calls";

// What the form starts with: the folder where the Docker image and the
// Compose file mount the library volume.
export const DEFAULT_NAME = "Library";
export const DEFAULT_ROOT = CONTAINER_LIBRARY_FOLDER;
export const MARKER_NAME = ".boardtape-library";

type Field = "name" | "root";
type Errors = Partial<Record<Field, string>>;
const ORDER: Field[] = ["name", "root"];

function check(values: Record<Field, string>): Errors {
  const errors: Errors = {};
  if (!values.name.trim()) errors.name = "Name the library.";
  // The server checks that the path is a full one, by its own system's rules.
  if (!values.root.trim()) errors.root = "Enter the folder's full path.";
  return errors;
}

// Why the storage driver refused the folder, said briefly by the field;
// the summary above the form has the server's own message and hint.
const FOLDER_REFUSALS: Record<string, string> = {
  "storage.other_library": "This folder holds another Boardtape library.",
  "storage.not_a_library": "This folder does not exist on the server.",
};

// The server's refusal, on the field it is about: a field it names, a name
// another library or storage instance has, or the folder the storage driver
// refused (storage.not_a_library, storage.other_library, local.io_error, ...).
function errorsOf(error: ErrorResponse): Errors {
  const found: Errors = {};
  const name = fieldError(error, "name");
  const root = fieldError(error, "config.root") ?? fieldError(error, "config");
  if (name) found.name = name;
  if (root) found.root = root;
  if (error.code === "library.name_taken" || error.code === "plugin_instance.name_taken") {
    found.name = "Another library or storage instance has this name.";
  }
  if (error.code in FOLDER_REFUSALS || error.code.startsWith("local.")) {
    found.root = FOLDER_REFUSALS[error.code] ?? "Boardtape cannot use this folder.";
  }
  return found;
}

type Loaded = { kind: "loading" } | { kind: "failed"; error: ErrorResponse } | { kind: "ready"; any: boolean };

export function FirstLibraryPage() {
  const fetchFn = useFetch();
  const { navigate, note } = useRouter();
  const done = note.from ?? HOME;
  const [loaded, setLoaded] = useState<Loaded>({ kind: "loading" });
  const [values, setValues] = useState<Record<Field, string>>({ name: DEFAULT_NAME, root: DEFAULT_ROOT });
  const [errors, setErrors] = useState<Errors>({});
  const [refused, setRefused] = useState<ErrorResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const instanceId = useRef<number | null>(null);
  const nameInput = useRef<HTMLInputElement>(null);
  const rootInput = useRef<HTMLInputElement>(null);
  const pendingFocus = useRef<Field | null>(null);

  // Whether a library exists, asked when the step opens and on each retry.
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    void anyLibrary(fetchFn).then((result) => {
      if (live) setLoaded(result.ok ? { kind: "ready", any: result.any } : { kind: "failed", error: result.error });
    });
    return () => {
      live = false;
    };
  }, [fetchFn, attempt]);
  const retry = () => {
    setLoaded({ kind: "loading" });
    setAttempt((n) => n + 1);
  };

  useEffect(() => {
    const inputs = { name: nameInput, root: rootInput };
    if (pendingFocus.current) inputs[pendingFocus.current].current?.focus();
    pendingFocus.current = null;
  });

  if (loaded.kind === "loading") return <Loading />;
  if (loaded.kind === "failed") return <Unavailable error={loaded.error} onRetry={retry} />;
  if (loaded.any) return <Redirect to={done} />;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setRefused(null);
    const found = check(values);
    setErrors(found);
    if (Object.keys(found).length) {
      pendingFocus.current = ORDER.find((f) => found[f]) ?? null;
      return;
    }
    setBusy(true);
    const result = await createFirstLibrary(fetchFn, { name: values.name.trim(), root: values.root.trim() }, instanceId.current);
    if (result.ok) {
      navigate(done, { replace: true });
      return;
    }
    instanceId.current = result.instanceId;
    setBusy(false);
    setRefused(result.error);
    const fromServer = errorsOf(result.error);
    setErrors(fromServer);
    pendingFocus.current = ORDER.find((f) => fromServer[f]) ?? null;
  };

  const set = (field: Field) => (e: { target: { value: string } }) =>
    setValues((v) => ({ ...v, [field]: e.target.value }));
  const count = Object.keys(errors).length;

  return (
    <Gate>
      <Page title="Create the first library">
        <p>
          Boardtape publishes each performance to a library: a folder on the server. Create one now, or skip this
          step.
        </p>
        {refused && (
          <ErrorSummary title={refused.message}>{refused.hint && <p>{refused.hint}</p>}</ErrorSummary>
        )}
        {!refused && count > 0 && (
          <ErrorSummary title={count === 1 ? "One field needs attention." : `${count} fields need attention.`} />
        )}
        <form className="form" onSubmit={(e) => void submit(e)} noValidate>
          <FormField
            ref={nameInput}
            label="Name"
            name="name"
            autoComplete="off"
            value={values.name}
            onChange={set("name")}
            error={errors.name}
          />
          <FormField
            ref={rootInput}
            label="Folder"
            name="root"
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            className="tc"
            hint={
              <>
                The full path of a folder that already exists, as the server sees it. If Boardtape runs in a container,
                this is the path inside the container: the Docker image mounts the library at {DEFAULT_ROOT}.{" "}
                <ComposeLibraryFolder /> Boardtape must be able to write there, and keeps a <code>{MARKER_NAME}</code> file in it.
              </>
            }
            value={values.root}
            onChange={set("root")}
            error={errors.root}
          />
          <div className="form-actions">
            <button type="submit" className="primary" disabled={busy} aria-busy={busy || undefined}>
              Create the library
            </button>
            <button type="button" disabled={busy} onClick={() => navigate(done, { replace: true })}>
              Skip for now
            </button>
          </div>
        </form>
      </Page>
    </Gate>
  );
}
