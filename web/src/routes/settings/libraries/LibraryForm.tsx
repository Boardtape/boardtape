// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The form that creates a library or changes one (work package 7.13; LIB-1 to
// LIB-5, PUB-6): its name, its genre, its layout with a preview, and the
// players it tells. A new one is also given its storage, in the form made from
// the storage plugin's own settings; the server writes the library's marker
// there, and what it says about a folder it refuses is shown as it is
// (ADR-0027). Where a library is stored does not change afterwards (LIB-5).
// Inside Home Assistant the first library is offered the folder that the app
// makes (HA-3, ADR-0030 decision 4), and the form says so.

import { useEffect, useRef, useState, type FormEvent } from "react";

import type { ErrorResponse, PluginInstanceOut } from "../../../api/schema";
import { ErrorSummary, Field, FormField } from "../../../components/FormField";
import { ComposeLibraryFolder } from "../../../components/ComposeLibraryFolder";
import { insideHomeAssistant } from "../../../lib/home-assistant";
import type { LibraryOut } from "../../../lib/libraries";
import { HOME_ASSISTANT_LIBRARY_FOLDER } from "../../../lib/server-paths";
import { useUnsavedChanges } from "../../../router/context";
import { Link } from "../../../router/router";
import { settingsSectionPath } from "../../../router/routes";
import { fieldError, useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import type { LoadedPlugin } from "../forms/calls";
import { useConfigForm } from "../forms/config-form";
import { Check, ConfigFields } from "../forms/ConfigFields";
import { createLibrary, updateLibrary, type Details, type Storage } from "./calls";
import { DEFAULT_GENRE, DEFAULT_LAYOUT } from "./defaults";
import type { Answer } from "./example";
import { LayoutField } from "./LayoutField";
import { folderOf, LOCAL } from "./storage";

const FIELDS = ["name", "genre", "path_layout"] as const;
type FieldName = (typeof FIELDS)[number];
type Errors = Partial<Record<FieldName, string>>;

interface Refused {
  title: string;
  hint?: string | null;
  rest?: string[];
}

function errorsOf(details: Details): Errors {
  const errors: Errors = {};
  if (!details.name) errors.name = "Name the library.";
  if (!details.genre) errors.genre = "Enter a genre.";
  if (!details.path_layout.trim()) errors.path_layout = "Enter a layout.";
  return errors;
}

// The server's refusal of the library, on the fields it is about.
function refusalOf(error: ErrorResponse): Errors {
  const errors: Errors = {};
  for (const name of FIELDS) {
    const message = fieldError(error, name);
    if (message) errors[name] = message;
  }
  if (error.code === "library.name_taken") errors.name = error.message;
  return errors;
}

const sameIds = (a: readonly number[], b: readonly number[]) => a.length === b.length && a.every((id) => b.includes(id));

// The state both forms share: what is typed, its errors and the refusal.
function useDetails(start: Details) {
  const [details, setDetails] = useState(start);
  const [errors, setErrors] = useState<Errors>({});
  const [refused, setRefused] = useState<Refused | null>(null);
  const controls = useRef<Partial<Record<FieldName, HTMLInputElement | null>>>({});
  const focus = useRef<FieldName | null>(null);
  useEffect(() => {
    if (focus.current) controls.current[focus.current]?.focus();
    focus.current = null;
  });
  return {
    details,
    // As it is sent.
    cleaned: { ...details, name: details.name.trim(), genre: details.genre.trim() },
    errors,
    refused,
    setRefused,
    set: (change: Partial<Details>) => setDetails((d) => ({ ...d, ...change })),
    replace: setDetails,
    // Shows the errors, and focuses the first of them that `among` names.
    fail: (found: Errors, among: readonly FieldName[] = FIELDS) => {
      setErrors(found);
      focus.current = among.find((name) => found[name]) ?? null;
      return Object.keys(found).length > 0;
    },
    control: (name: FieldName) => (element: HTMLInputElement | null) => {
      controls.current[name] = element;
    },
    dirty:
      FIELDS.some((name) => details[name] !== start[name]) ||
      !sameIds(details.player_instance_ids, start.player_instance_ids),
  };
}

type DetailsForm = ReturnType<typeof useDetails>;

function Refusal({ refused }: { refused: Refused | null }) {
  if (!refused) return null;
  return (
    <ErrorSummary title={refused.title}>
      {refused.rest?.map((text) => <p key={text}>{text}</p>)}
      {refused.hint && <p>{refused.hint}</p>}
    </ErrorSummary>
  );
}

const CORRECT = { title: "Nothing was saved. Correct the fields marked below." };

// Said when the folder that the Home Assistant app makes is not there. The app
// makes it each time it starts, before the server runs (ADR-0030 decision 4).
export const APP_FOLDER_MISSING =
  "The Boardtape app makes this folder each time it starts. Restart the app in Home Assistant, then create the library again.";

function NameField({ form }: { form: DetailsForm }) {
  return (
    <FormField
      ref={form.control("name")}
      label="Name"
      name="name"
      autoComplete="off"
      value={form.details.name}
      error={form.errors.name}
      onChange={(e) => form.set({ name: e.currentTarget.value })}
      aria-required
    />
  );
}

// Everything but the name, which stands before the storage.
function OtherFields({ form, players, example }: { form: DetailsForm; players: PluginInstanceOut[]; example?: Answer }) {
  const { details, errors, set } = form;
  const chosen = details.player_instance_ids;
  return (
    <>
      <LayoutField
        ref={form.control("path_layout")}
        value={details.path_layout}
        first={example}
        error={errors.path_layout}
        onChange={(path_layout) => set({ path_layout })}
      />
      <FormField
        ref={form.control("genre")}
        label="Genre"
        hint="Written to the tags and the CUE sheet of what is published from now on."
        name="genre"
        autoComplete="off"
        value={details.genre}
        error={errors.genre}
        onChange={(e) => set({ genre: e.currentTarget.value })}
        aria-required
      />
      <fieldset className="settings-choices">
        <legend>Players it tells</legend>
        <p className="field-hint">Each is told when files in this library change.</p>
        {players.length === 0 && (
          <p>
            There is no player yet. Add one under <Link to={settingsSectionPath("players")}>Players</Link>.
          </p>
        )}
        {players.map((p) => (
          <Check
            key={p.id}
            label={p.name}
            checked={chosen.includes(p.id)}
            onChange={(on) => set({ player_instance_ids: on ? [...chosen, p.id] : chosen.filter((id) => id !== p.id) })}
          />
        ))}
      </fieldset>
    </>
  );
}

export function EditLibrary({
  library,
  players,
  example,
  onLayout,
  onSaved,
  onCancel,
}: {
  library: LibraryOut;
  players: PluginInstanceOut[];
  // The server's answer about the library's layout, read before the form shows.
  example?: Answer;
  // The layout in the form, whenever it changes: saved or not.
  onLayout: (layout: string) => void;
  onSaved: (saved: LibraryOut) => void;
  onCancel: () => void;
}) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const form = useDetails(library);
  const [said, setSaid] = useState("");
  const [busy, setBusy] = useState(false);
  useUnsavedChanges(form.dirty);
  const layout = form.details.path_layout;
  useEffect(() => onLayout(layout), [layout, onLayout]);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setSaid("");
    if (form.fail(errorsOf(form.cleaned))) {
      form.setRefused(CORRECT);
      return;
    }
    form.setRefused(null);
    setBusy(true);
    const { name, genre, path_layout, player_instance_ids } = form.cleaned;
    const result = await updateLibrary(fetchFn, library.id, {
      name,
      genre,
      path_layout,
      // Sent only when changed here: a player may have been added elsewhere.
      ...(sameIds(player_instance_ids, library.player_instance_ids) ? {} : { player_instance_ids }),
    });
    setBusy(false);
    if (result.ok) {
      const moved = result.data.path_layout !== library.path_layout;
      form.replace(result.data);
      setSaid(
        `Saved ${result.data.name}.${moved ? " Files that are already published have not moved: press Move files to new layout, below, to move them." : ""}`,
      );
      onSaved(result.data);
    } else if (result.denied) {
      onDenied();
    } else {
      form.fail(refusalOf(result.error));
      form.setRefused({ title: result.error.message, hint: result.error.hint });
    }
  };

  return (
    <form className="form settings-form" onSubmit={(e) => void submit(e)} noValidate>
      <Refusal refused={form.refused} />
      <NameField form={form} />
      <OtherFields form={form} players={players} example={example} />
      <Buttons label="Save" busy={busy} onCancel={onCancel} />
      <p className="settings-said" role="status">
        {said}
      </p>
    </form>
  );
}

export function NewLibrary({
  plugins,
  unused,
  instances,
  players,
  offered,
  example,
  onMade,
  onCreated,
  onCancel,
}: {
  // The storage plugins that loaded, the one to start with first.
  plugins: [LoadedPlugin, ...LoadedPlugin[]];
  // The storage instances that hold no library.
  unused: PluginInstanceOut[];
  instances: PluginInstanceOut[];
  players: PluginInstanceOut[];
  // What the form starts with: a name, and settings of the storage.
  offered: { name: string; config: Readonly<Record<string, string>> };
  // The server's answer about the default layout, read before the form shows.
  example?: Answer;
  // A storage instance was made, whatever came of the library.
  onMade: (storage: PluginInstanceOut) => void;
  onCreated: (library: LibraryOut, storage: PluginInstanceOut) => void;
  onCancel: () => void;
}) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [start] = useState<Details>(() => ({
    name: offered.name,
    genre: DEFAULT_GENRE,
    path_layout: DEFAULT_LAYOUT,
    player_instance_ids: [],
  }));
  const form = useDetails(start);
  const [held, setHeld] = useState<PluginInstanceOut | null>(null);
  // The one this form made is changed with the form, not chosen again.
  const ready = unused.filter((i) => i.id !== held?.id);
  const [place, setPlace] = useState(`new:${plugins[0].id}`);
  const instance = ready.find((i) => place === `instance:${i.id}`);
  const plugin = plugins.find((p) => place === `new:${p.id}`) ?? plugins[0];
  const storage = useConfigForm(plugin, undefined, offered.config);
  // The folder the Home Assistant app makes, when this form offers it.
  const appFolder =
    plugin.id === LOCAL && insideHomeAssistant() && offered.config.root === HOME_ASSISTANT_LIBRARY_FOLDER
      ? HOME_ASSISTANT_LIBRARY_FOLDER
      : null;
  const [busy, setBusy] = useState(false);
  useUnsavedChanges(form.dirty || storage.dirty);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const settings = instance ? null : storage.submit();
    const found = errorsOf(form.cleaned);
    // The storage's own fields come after the name and before the others.
    const missing = form.fail(found, instance || settings ? FIELDS : ["name"]);
    if (missing || (!instance && !settings)) {
      form.setRefused(CORRECT);
      return;
    }
    form.setRefused(null);
    setBusy(true);
    const where: Storage = instance ? { instance } : { plugin, settings: settings! };
    const result = await createLibrary(fetchFn, form.cleaned, where, held, instances);
    setBusy(false);
    if (result.ok) {
      onCreated(result.library, result.storage);
      return;
    }
    setHeld(result.held);
    if (result.held) onMade(result.held);
    if (result.denied) {
      onDenied();
      return;
    }
    const { error, about } = result;
    const onFields = about === "library" ? refusalOf(error) : {};
    let rest: string[] = [];
    if (about === "storage") {
      rest = storage.refuse(error);
    } else if (!instance && error.fields.length === 0 && Object.keys(onFields).length === 0) {
      // The storage was refused as the library's place: said beside its folder,
      // where it has one, and with the server's reason and hint above the form.
      const [field] = storage.fields.filter((f) => f.name === "root");
      if (field && error.code !== "client.unreachable") {
        const message = "Boardtape cannot use this.";
        storage.refuse({ ...error, fields: [{ location: "body", field: "config.root", message, code: error.code }] });
      }
    }
    // The server's words stay as they are; inside Home Assistant this says what
    // makes the folder that was offered.
    if (appFolder && error.code === "storage.not_a_library" && settings?.config.root === appFolder) {
      rest = [...rest, APP_FOLDER_MISSING];
    }
    form.fail(onFields);
    form.setRefused({ title: error.message, hint: error.hint, rest });
  };

  const choices = plugins.length + ready.length;
  return (
    <form className="form settings-form" onSubmit={(e) => void submit(e)} noValidate>
      <Refusal refused={form.refused} />
      <NameField form={form} />
      {choices > 1 && (
        <Field label="Storage" hint="Where the library's files are kept. It cannot be changed later.">
          {(control) => (
            <select {...control} value={place} onChange={(e) => setPlace(e.currentTarget.value)}>
              {plugins.map((p) => (
                <option key={p.id} value={`new:${p.id}`}>
                  {p.id === LOCAL ? "A folder on the server" : `New: ${p.id}`}
                </option>
              ))}
              {ready.map((i) => (
                <option key={i.id} value={`instance:${i.id}`}>
                  Already set up: {i.name}
                </option>
              ))}
            </select>
          )}
        </Field>
      )}
      {instance ? (
        folderOf(instance) && (
          <p>
            Folder: <span className="tc library-path">{folderOf(instance)}</span>
          </p>
        )
      ) : (
        <>
          <ConfigFields form={storage} />
          {appFolder && (
            <p>
              The Boardtape app makes <code>{appFolder}</code> each time it starts. It is in Home Assistant&apos;s
              media folder, where Music Assistant and Home Assistant&apos;s media browser can read it.
            </p>
          )}
          {plugin.id === LOCAL && (
            <p>
              The folder has to exist, and Boardtape has to be able to write in it. Boardtape keeps a{" "}
              <code>.boardtape-library</code> file there, which marks it as this library.
            </p>
          )}
          {plugin.id === LOCAL && !insideHomeAssistant() && (
            <p>
              <ComposeLibraryFolder />
            </p>
          )}
        </>
      )}
      <OtherFields form={form} players={players} example={example} />
      <Buttons label="Create the library" busy={busy} onCancel={onCancel} />
    </form>
  );
}

function Buttons({ label, busy, onCancel }: { label: string; busy: boolean; onCancel: () => void }) {
  return (
    <div className="form-actions">
      <button type="submit" className="primary" disabled={busy} aria-busy={busy || undefined}>
        {label}
      </button>
      <button type="button" disabled={busy} onClick={onCancel}>
        Cancel
      </button>
    </div>
  );
}
