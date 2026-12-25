// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The picker of a Music Assistant player's library source (PLY-6): the sources
// Music Assistant lists, each with what tells it from the others, so that no
// one types an identifier. Music Assistant is asked with the saved address and
// token, so the player is saved first. While it cannot be asked, the source
// that was chosen is kept. Give it a `key` that changes when the player is
// saved.

import { useCallback, useEffect, useId, useState } from "react";

import type { ErrorResponse, LibrarySource, PluginInstanceOut } from "../../../api/schema";
import { ErrorSummary } from "../../../components/FormField";
import { useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import type { ConfigForm } from "../forms/config-form";
import { listLibrarySources } from "./calls";

// The player's setting that holds the chosen source's id.
export const LIBRARY_SOURCE = "library_source";

type State =
  | { kind: "loading" }
  | { kind: "loaded"; sources: LibrarySource[] }
  | { kind: "failed"; error: ErrorResponse };

export function LibrarySourcePicker({ player, form }: { player: PluginInstanceOut; form: ConfigForm }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [state, setState] = useState<State>({ kind: "loading" });
  const [reads, setReads] = useState(0);
  const id = useId();

  useEffect(() => {
    let current = true;
    void listLibrarySources(fetchFn, player.id).then((result) => {
      if (!current) return;
      if (result.ok) setState({ kind: "loaded", sources: result.data });
      else if (result.denied) onDenied();
      else setState({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied, player.id, reads]);

  const again = useCallback(() => {
    setState({ kind: "loading" });
    setReads((n) => n + 1);
  }, []);

  const chosen = form.text(LIBRARY_SOURCE);
  const error = form.errors[LIBRARY_SOURCE];
  const sources = state.kind === "loaded" ? state.sources : [];
  // The address or the token was edited since: the list is not of those.
  const edited = ["url", "token"].some((name) => form.text(name) !== (form.fields.find((f) => f.name === name)?.initial ?? ""));
  const option = (value: string, label: string, hint?: string) => (
    <Option
      key={value}
      name={`${id}-source`}
      label={label}
      hint={hint}
      checked={chosen === value}
      onChoose={() => form.set(LIBRARY_SOURCE, value)}
    />
  );

  return (
    <fieldset
      className="settings-choices"
      aria-describedby={error ? `${id}-hint ${id}-error` : `${id}-hint`}
      ref={form.control(LIBRARY_SOURCE)}
      tabIndex={-1}
    >
      <legend>Library source</legend>
      <p id={`${id}-hint`} className="field-hint">
        The Music Assistant library source that reads the folder Boardtape publishes to. Music Assistant does not say
        which folder a source reads, so its content type and some of the folders in it are listed.
      </p>
      {error && (
        <p id={`${id}-error`} className="field-error">
          <span className="visually-hidden">Error: </span>
          {error}
        </p>
      )}
      <p role="status" className="settings-muted">
        {state.kind === "loading" && "Asking Music Assistant for its library sources."}
        {state.kind === "loaded" && edited && "These are the sources at the saved address. Save to list them again."}
      </p>
      {state.kind === "failed" && (
        <ErrorSummary title="Music Assistant's library sources could not be listed.">
          <p>{state.error.message}</p>
          {state.error.hint && <p>{state.error.hint}</p>}
          {chosen !== "" && <p>The source that is chosen, {chosen}, is kept.</p>}
        </ErrorSummary>
      )}
      {state.kind === "loaded" && (
        <>
          {sources.length === 0 && (
            <p>
              Music Assistant has no library source that reads files. In Music Assistant&apos;s settings, add a Local files
              source for the folder Boardtape publishes to (a Filesystem provider in Music Assistant 2.10), then list the
              sources again.
            </p>
          )}
          {sources.map((s) => option(s.id, s.name, describe(s)))}
          {chosen !== "" && !sources.some((s) => s.id === chosen) &&
            option(chosen, chosen, "Music Assistant no longer has this source, so nothing is rescanned. Choose another.")}
          {option("", "None", "Until one is chosen, nothing is rescanned.")}
        </>
      )}
      {state.kind !== "loading" && (
        <span>
          <button type="button" onClick={again}>
            List the sources again
          </button>
        </span>
      )}
    </fieldset>
  );
}

function describe({ available, content_type: type, folders }: LibrarySource): string {
  return [
    available ? "" : "Not available in Music Assistant now.",
    type ? `Content type: ${type.replace(/_/g, " ")}.` : "",
    folders.length ? `Folders in it: ${folders.join(", ")}.` : "No folders in it yet.",
  ]
    .filter(Boolean)
    .join(" ");
}

function Option({
  name,
  label,
  hint,
  checked,
  onChoose,
}: {
  name: string;
  label: string;
  hint?: string;
  checked: boolean;
  onChoose: () => void;
}) {
  const id = useId();
  return (
    <div className="settings-check">
      <input id={id} type="radio" name={name} checked={checked} onChange={onChoose} aria-describedby={hint && `${id}-hint`} />
      <label htmlFor={id}>{label}</label>
      {hint && (
        <p id={`${id}-hint`} className="field-hint">
          {hint}
        </p>
      )}
    </div>
  );
}
