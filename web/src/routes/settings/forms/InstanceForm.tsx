// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The form that creates an instance of any plugin, or changes one (CFG-3): its
// name, the plugin's own settings, and whether it is enabled. The server
// checks everything before it saves anything, so a refusal leaves the saved
// values as they were; what was typed stays in the form, with each error
// beside its field. After a save the form holds what was saved, and no secret.
//
// A section shows it for the plugins it is about. Give it a `key` that names
// the plugin and the instance: what is in the form belongs to one of them.
// A section with a control of its own for one setting, or with more to save
// than the instance, passes `omit`, `first`, `children`, `unsaved` and `onSaved`.

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import type { ErrorResponse, PluginInstanceOut } from "../../../api/schema";
import { ErrorSummary, FormField } from "../../../components/FormField";
import { useUnsavedChanges } from "../../../router/context";
import { fieldError, useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import { createInstance, updateInstance, type LoadedPlugin } from "./calls";
import { useConfigForm, type ConfigForm, type Offered } from "./config-form";
import { Check, ConfigFields } from "./ConfigFields";
import { outdated, placeProblems, type ConfigField } from "./fields";

export interface Refused {
  title: string;
  hint?: string | null;
  rest?: string[];
}

// Why the saved settings are not valid now: the plugin has changed since, or a
// secret cannot be read.
function invalid(fields: ConfigField[], instance?: PluginInstanceOut): Refused | null {
  if (!instance?.problems.length) return null;
  return {
    title: instance.message ?? "The saved settings are not valid.",
    hint: instance.hint,
    rest: placeProblems(fields, instance.problems).rest,
  };
}

export function InstanceForm({
  plugin,
  instance,
  offered,
  omit,
  first,
  children,
  unsaved = false,
  onSaved,
  onCancel,
}: {
  plugin: LoadedPlugin;
  // The instance to change; without one, the form creates one.
  instance?: PluginInstanceOut;
  // What the form starts with when it creates one.
  offered?: { name?: string; config?: Offered };
  // The settings that `first` or `children` has the controls of.
  omit?: readonly string[];
  // Fields before the name and the plugin's own, for what is left to be done.
  first?: (form: ConfigForm) => ReactNode;
  // More fields, after the plugin's own.
  children?: (form: ConfigForm) => ReactNode;
  // Whether one of those holds an unsaved change that is not in `form`.
  unsaved?: boolean;
  // Runs once the instance is saved, while the form is still busy. What it
  // returns is shown: why something else it had to save was not.
  onSaved?: (saved: PluginInstanceOut) => void | Promise<Refused | void>;
  onCancel?: () => void;
}) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [saved, setSaved] = useState(instance);
  const form = useConfigForm(plugin, saved, offered?.config);
  const [name, setName] = useState(instance?.name ?? offered?.name ?? "");
  const [enabled, setEnabled] = useState(instance?.enabled ?? true);
  const startName = saved?.name ?? offered?.name ?? "";
  useUnsavedChanges(form.dirty || unsaved || name !== startName || enabled !== (saved?.enabled ?? true));
  const [nameError, setNameError] = useState<string>();
  const [refused, setRefused] = useState(() => invalid(form.fields, instance));
  const [said, setSaid] = useState("");
  const [busy, setBusy] = useState(false);
  const nameInput = useRef<HTMLInputElement>(null);
  const focusName = useRef(false);
  useEffect(() => {
    if (focusName.current) nameInput.current?.focus();
    focusName.current = false;
  });

  const failName = (error: string | undefined) => {
    setNameError(error);
    focusName.current = error !== undefined;
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setSaid("");
    const typed = name.trim();
    const submission = form.submit();
    failName(typed ? undefined : "Name it.");
    if (!submission || !typed) {
      setRefused({ title: "Nothing was saved. Correct the fields marked below." });
      return;
    }
    setRefused(null);
    setBusy(true);
    const { config, configChanged, secrets } = submission;
    const result = saved
      ? await updateInstance(fetchFn, saved.id, {
          name: typed,
          enabled,
          ...(configChanged ? { config } : {}),
          secrets,
        })
      : await createInstance(fetchFn, { kind: plugin.kind, plugin: plugin.id, name: typed, enabled, config, secrets });
    if (result.ok) {
      form.reset(result.data.problems);
      setRefused(invalid(form.fields, result.data));
      setSaved(result.data);
      setName(result.data.name);
      setEnabled(result.data.enabled);
      const more = await onSaved?.(result.data);
      if (more) setRefused(more);
      setSaid(`Saved ${result.data.name}.`);
      setBusy(false);
      return;
    }
    setBusy(false);
    if (result.denied) {
      onDenied();
    } else {
      show(result.error);
    }
  };

  const show = (error: ErrorResponse) => {
    const about = error.code === "plugin_instance.name_taken" ? error.message : fieldError(error, "name");
    const rest = form.refuse({ ...error, fields: error.fields.filter((f) => f.field !== "name") });
    failName(about);
    setRefused({ title: error.message, hint: error.hint, rest });
  };

  const dropped = outdated(plugin, saved);
  return (
    <form className="form settings-form" onSubmit={(e) => void submit(e)} noValidate>
      {refused && (
        <ErrorSummary title={refused.title}>
          {refused.rest?.map((text) => <p key={text}>{text}</p>)}
          {refused.hint && <p>{refused.hint}</p>}
        </ErrorSummary>
      )}
      {first?.(form)}
      <FormField
        ref={nameInput}
        label="Name"
        hint="What Boardtape calls it. Each of its kind has a name of its own."
        name="name"
        autoComplete="off"
        value={name}
        onChange={(e) => setName(e.currentTarget.value)}
        error={nameError}
        aria-required
      />
      {plugin.config_schema === null && <p>This plugin does not describe its settings, so they cannot be edited here.</p>}
      <ConfigFields form={form} omit={omit} />
      {children?.(form)}
      {dropped.length > 0 && (
        <p>
          Saved settings that this plugin no longer has, which saving removes: {dropped.join(", ")}.
        </p>
      )}
      <Check label="Enabled" hint="While this is off, Boardtape does not use it." checked={enabled} onChange={setEnabled} />
      <div className="form-actions">
        <button type="submit" className="primary" disabled={busy} aria-busy={busy || undefined}>
          {saved ? "Save" : "Create"}
        </button>
        {onCancel && (
          <button type="button" disabled={busy} onClick={onCancel}>
            Cancel
          </button>
        )}
      </div>
      <p className="settings-said" role="status">
        {said}
      </p>
    </form>
  );
}
