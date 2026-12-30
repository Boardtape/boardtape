// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The form that adds a player or changes one (work package 7.14): the
// generated form of its plugin's settings, with the libraries it serves, and,
// for Music Assistant, the picker of its library source in place of that
// setting's field (PLY-6): first in the form while no source is saved, since
// choosing one is then what is left to do. Which players a library tells is the library's own
// setting, so those are saved after the player.

import { useState } from "react";

import type { FoundMusicAssistant, PluginInstanceOut } from "../../../api/schema";
import type { LibraryOut } from "../../../lib/libraries";
import { soleLibrary } from "../../../lib/libraries";
import { Link } from "../../../router/router";
import { settingsSectionPath } from "../../../router/routes";
import { useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import type { LoadedPlugin } from "../forms/calls";
import type { ConfigForm } from "../forms/config-form";
import { Check } from "../forms/ConfigFields";
import { InstanceForm, type Refused } from "../forms/InstanceForm";
import { serveLibraries } from "./calls";
import { LibrarySourcePicker } from "./LibrarySourcePicker";
import { guideOf } from "./MediaServerGuide";
import { isMusicAssistant, lacksLibrarySource, LIBRARY_SOURCE } from "./names";

export function PlayerForm({
  plugin,
  player,
  libraries,
  offered,
  onSaved,
  onCancel,
}: {
  plugin: LoadedPlugin;
  // The player to change; without one, the form adds one.
  player?: PluginInstanceOut;
  libraries: LibraryOut[];
  // What a new one starts with.
  offered?: { name?: string; found?: FoundMusicAssistant };
  // The player as saved, the libraries that were changed for it, and why
  // others were not.
  onSaved: (saved: PluginInstanceOut, changed: LibraryOut[], refused: Refused | undefined) => void;
  onCancel: () => void;
}) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  // The libraries ticked or cleared here, until they are saved.
  const [edits, setEdits] = useState<ReadonlyMap<number, boolean>>(new Map());
  // A new player serves the only library without asking (LIB-4).
  const sole = player ? null : soleLibrary(libraries);
  const atFirst = (l: LibraryOut) => (player ? l.player_instance_ids.includes(player.id) : l === sole);
  const serves = (l: LibraryOut) => edits.get(l.id) ?? atFirst(l);
  const picker = isMusicAssistant(plugin);
  const sources = (form: ConfigForm) =>
    player && <LibrarySourcePicker key={player.updated_at} player={player} form={form} />;
  const sourcesFirst = player !== undefined && lacksLibrarySource(player);

  const saveLibraries = async (saved: PluginInstanceOut): Promise<Refused | undefined> => {
    const chosen = new Set(libraries.filter(serves).map((l) => l.id));
    const { changed, failed, denied } = await serveLibraries(fetchFn, saved.id, libraries, chosen);
    if (denied) onDenied();
    const refused = failed.length
      ? {
          title: `${saved.name} was saved, but not every library it serves.`,
          rest: failed.map(({ library, error }) => `${library.name}: ${error.message}`),
        }
      : undefined;
    // What was not saved stays in the form, to be saved again.
    const left = new Set(failed.map(({ library }) => library.id));
    setEdits((all) => new Map([...all].filter(([id]) => left.has(id))));
    onSaved(saved, changed, refused);
    return refused;
  };

  return (
    <InstanceForm
      plugin={plugin}
      instance={player}
      offered={{ name: offered?.name, config: offered?.found && { url: offered.found.url } }}
      omit={picker ? [LIBRARY_SOURCE] : undefined}
      first={sourcesFirst ? sources : guideOf(plugin)}
      unsaved={libraries.some((l) => serves(l) !== atFirst(l))}
      onSaved={saveLibraries}
      onCancel={onCancel}
    >
      {(form) => (
        <>
          {picker && !sourcesFirst && sources(form)}
          <fieldset className="settings-choices">
            <legend>Libraries it serves</legend>
            <p className="field-hint">The player is told when the files in these libraries change.</p>
            {libraries.length === 0 && (
              <p>
                There is no library yet. Create one under <Link to={settingsSectionPath("libraries")}>Libraries</Link>.
              </p>
            )}
            {libraries.map((l) => (
              <Check
                key={l.id}
                label={l.name}
                checked={serves(l)}
                onChange={(on) => setEdits((all) => new Map(all).set(l.id, on))}
              />
            ))}
          </fieldset>
        </>
      )}
    </InstanceForm>
  );
}
