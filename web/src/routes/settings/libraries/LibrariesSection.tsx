// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen's libraries section (work package 7.13; LIB-1 to LIB-5):
// each library with its folder, its layout and its players; the form that
// creates one, which inside Home Assistant is also how the first is made (HA-3,
// ADR-0023 decision 17); and, at each library's own address, its settings and
// what is done to its files. The frame (../SettingsScreen.tsx) gives it its
// heading.

import { useEffect, useState } from "react";

import type { ErrorResponse, PluginInfo, PluginInstanceOut } from "../../../api/schema";
import { DataTable, type Column } from "../../../components/DataTable";
import { ErrorSummary } from "../../../components/FormField";
import { insideHomeAssistant } from "../../../lib/home-assistant";
import type { LibraryOut } from "../../../lib/libraries";
import { firstLibraryFolder } from "../../../lib/server-paths";
import { useRouter } from "../../../router/context";
import { Link } from "../../../router/router";
import { useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import type { LoadedPlugin } from "../forms/calls";
import { InstanceState } from "../plugins/PluginsSection";
import { LIST, libraryPath, NEW_LIBRARY, placeOf } from "./addresses";
import { readLibraries, type Libraries } from "./calls";
import { DEFAULT_LAYOUT, FIRST_NAME } from "./defaults";
import { useStartingExample } from "./example";
import { LibraryFiles } from "./LibraryFiles";
import { EditLibrary, NewLibrary } from "./LibraryForm";
import { folderOf, LOCAL } from "./storage";

import "./libraries.css";

type State = { kind: "loading" } | ({ kind: "loaded" } & Libraries) | { kind: "failed"; error: ErrorResponse };

export function LibrariesSection() {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const { path, navigate } = useRouter();
  const [state, setState] = useState<State>({ kind: "loading" });
  // The library that was just created, said on the page it opens.
  const [created, setCreated] = useState<number | null>(null);
  // The layout in a library's form, saved or not: files move to a saved one.
  const [layout, setLayout] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    void readLibraries(fetchFn).then((result) => {
      if (!current) return;
      if (result.ok) setState({ kind: "loaded", ...result.data });
      else if (result.denied) onDenied();
      else setState({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied]);

  // A form shows with the example of the layout it starts with (LayoutField).
  const place = placeOf(path);
  const opened =
    state.kind !== "loaded" || place === null
      ? null
      : place.at === "new"
        ? { form: "new", layout: DEFAULT_LAYOUT }
        : place.at === "library"
          ? { form: `library:${place.id}`, layout: state.libraries.find((l) => l.id === place.id)?.path_layout ?? null }
          : null;
  const { waiting, example } = useStartingExample(opened?.form ?? null, opened?.layout ?? null);

  if (state.kind === "loading" || waiting) return <p className="empty">Reading the libraries.</p>;
  if (state.kind === "failed") {
    return (
      <ErrorSummary title="The libraries could not be read.">
        <p>{state.error.message}</p>
        {state.error.hint && <p>{state.error.hint}</p>}
      </ErrorSummary>
    );
  }

  const { libraries, instances } = state;
  const players = instances.filter((i) => i.kind === "player");
  const leave = () => navigate(LIST);

  if (place?.at === "new") {
    const [first, ...others] = state.plugins.filter(storage).sort((a, b) => Number(b.id === LOCAL) - Number(a.id === LOCAL));
    const used = new Set(libraries.map((l) => l.storage.id));
    // Only the first library is offered a name and a folder: a folder holds one.
    const isFirst = libraries.length === 0;
    return (
      <>
        <Back />
        <h3>{isFirst ? "Create the first library" : "Create a library"}</h3>
        <p>
          A library is where Boardtape publishes performances: a folder with a layout of its own, which your media server
          reads.
        </p>
        {first ? (
          <NewLibrary
            plugins={[first, ...others]}
            unused={instances.filter((i) => i.kind === "storage" && !used.has(i.id))}
            instances={instances}
            players={players}
            example={example}
            offered={
              isFirst
                ? { name: FIRST_NAME, config: { root: firstLibraryFolder(insideHomeAssistant()) } }
                : { name: "", config: {} }
            }
            onMade={(made) => setState({ ...state, instances: withInstance(instances, made) })}
            onCreated={(library, made) => {
              setState({ ...state, libraries: [...libraries, library], instances: withInstance(instances, made) });
              setCreated(library.id);
              navigate(libraryPath(library.id), { saved: true });
            }}
            onCancel={leave}
          />
        ) : (
          <p>No storage plugin is loaded, so there is nowhere to keep a library.</p>
        )}
      </>
    );
  }

  if (place?.at === "library") {
    const library = libraries.find((l) => l.id === place.id);
    const where = instances.find((i) => i.id === library?.storage.id);
    return (
      <>
        <Back />
        {library ? (
          <>
            <h3>{library.name}</h3>
            <p role="status">
              {created === library.id && (
                <>
                  Created {library.name}. Add recordings to it on the <Link to="add">Add screen</Link>.
                </>
              )}
            </p>
            <Stored library={library} storage={where} />
            <EditLibrary
              key={library.id}
              library={library}
              players={players}
              example={example}
              onLayout={setLayout}
              onSaved={(saved) => {
                setCreated(null);
                setState({ ...state, libraries: libraries.map((l) => (l.id === saved.id ? saved : l)) });
              }}
              onCancel={leave}
            />
            <LibraryFiles key={`files-${library.id}`} library={library} layout={layout ?? library.path_layout} />
          </>
        ) : (
          <p>There is no library {place.id}.</p>
        )}
      </>
    );
  }

  return (
    <>
      <p className="settings-muted">
        A library is where Boardtape publishes performances: a folder with a layout of its own, which your media server
        reads.
      </p>
      <DataTable
        caption="Libraries"
        columns={columns(instances)}
        rows={libraries}
        rowKey={(l) => l.id}
        empty="No libraries yet. Recordings can be added once there is one."
      />
      <p>
        <Link to={NEW_LIBRARY}>{libraries.length === 0 ? "Create the first library" : "Create a library"}</Link>
      </p>
    </>
  );
}

function storage(plugin: PluginInfo): plugin is LoadedPlugin {
  return plugin.kind === "storage" && plugin.state !== "failed_to_load";
}

function withInstance(instances: PluginInstanceOut[], made: PluginInstanceOut): PluginInstanceOut[] {
  return [...instances.filter((i) => i.id !== made.id), made];
}

function Back() {
  return (
    <p>
      <Link to={LIST}>All libraries</Link>
    </p>
  );
}

// Where the library is (LIB-3), and what is wrong with it, if anything is.
function Stored({ library, storage: where }: { library: LibraryOut; storage?: PluginInstanceOut }) {
  const folder = folderOf(where);
  return (
    <div className="settings-cell">
      {folder ? (
        <>
          <span>
            Folder: <span className="tc library-path">{folder}</span>
          </span>
          <span className="settings-muted">
            As the server sees it: in a container, this is the path inside the container. It cannot be changed here.
          </span>
        </>
      ) : (
        <span>
          Storage: {library.storage.name}, {library.storage.plugin}
        </span>
      )}
      {where && where.state !== "ready" && <InstanceState instance={where} />}
    </div>
  );
}

function columns(instances: PluginInstanceOut[]): Column<LibraryOut>[] {
  return [
    {
      key: "name",
      header: "Library",
      cell: (l) => {
        const where = instances.find((i) => i.id === l.storage.id);
        return (
          <div className="settings-cell">
            <span className="settings-name">{l.name}</span>
            <span className="settings-muted tc library-path">{folderOf(where) ?? l.storage.name}</span>
            {where && where.state !== "ready" && <InstanceState instance={where} />}
          </div>
        );
      },
    },
    { key: "layout", header: "Layout", cell: (l) => <span className="tc library-path">{l.path_layout}</span> },
    { key: "genre", header: "Genre", cell: (l) => l.genre },
    {
      key: "players",
      header: "Players",
      cell: (l) => {
        const told = instances.filter((i) => l.player_instance_ids.includes(i.id)).map((i) => i.name);
        return told.length ? told.join(", ") : <span className="settings-muted">None</span>;
      },
    },
    {
      key: "edit",
      header: "Actions",
      cell: (l) => (
        <Link to={libraryPath(l.id)}>
          Edit<span className="visually-hidden"> {l.name}</span>
        </Link>
      ),
    },
  ];
}
