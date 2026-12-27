// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen's players section (work package 7.14; PLY-6, PLY-7):
// each player with its state and the libraries it serves, a test notification
// with its result in place, and the form that adds a player or changes one,
// each at an address of its own, where it can also be deleted (CFG-12). The
// Music Assistant found inside Home Assistant is offered when one is added, so
// that no one types its address.
// The frame (../SettingsScreen.tsx) gives it its heading.

import { useEffect, useState } from "react";

import type { ErrorResponse, FoundMusicAssistantList, PluginInfo, PluginInstanceOut } from "../../../api/schema";
import { DataTable, type Column } from "../../../components/DataTable";
import { ErrorSummary } from "../../../components/FormField";
import { StatusBadge } from "../../../components/StatusBadge";
import type { LibraryOut } from "../../../lib/libraries";
import { useRouter } from "../../../router/context";
import { Link } from "../../../router/router";
import { settingsSectionPath } from "../../../router/routes";
import { useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import type { LoadedPlugin } from "../forms/calls";
import { DeleteInstance } from "../forms/DeleteInstance";
import type { Refused } from "../forms/InstanceForm";
import { InstanceState } from "../plugins/PluginsSection";
import { LIST, newPlayerPath, placeOf, playerPath } from "./addresses";
import { findMusicAssistant, readPlayers, type Players } from "./calls";
import { MusicAssistantSteps } from "./MusicAssistantSteps";
import { isMusicAssistant, lacksLibrarySource, playerKind, whatItDoes } from "./names";
import { PlayerForm } from "./PlayerForm";
import { TestNotification } from "./TestNotification";

import "./players.css";

type State = { kind: "loading" } | ({ kind: "loaded" } & Players) | { kind: "failed"; error: ErrorResponse };

export function PlayersSection() {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const { path, navigate } = useRouter();
  const [state, setState] = useState<State>({ kind: "loading" });
  // What adding a player did, shown on the page it opens.
  const [added, setAdded] = useState<{ id: number; said: string; refused?: Refused } | null>(null);
  // What deleting a player did, shown on the list it returns to.
  const [deleted, setDeleted] = useState("");

  useEffect(() => {
    let current = true;
    void readPlayers(fetchFn).then((result) => {
      if (!current) return;
      if (result.ok) setState({ kind: "loaded", ...result.data });
      else if (result.denied) onDenied();
      else setState({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied]);

  if (state.kind === "loading") return <p className="empty">Reading the players.</p>;
  if (state.kind === "failed") {
    return (
      <ErrorSummary title="The players could not be read.">
        <p>{state.error.message}</p>
        {state.error.hint && <p>{state.error.hint}</p>}
      </ErrorSummary>
    );
  }

  const { players, libraries } = state;
  const plugins = state.plugins.filter(loaded);
  const place = placeOf(path);
  const leave = () => navigate(LIST);

  // A deleted player was used by no library: the server refuses otherwise.
  const forget = (id: number, name: string) => {
    setAdded(null);
    setDeleted(`Deleted ${name}.`);
    setState((s) => (s.kind === "loaded" ? { ...s, players: s.players.filter((p) => p.id !== id) } : s));
    // Its form may hold edits, which are gone with it.
    navigate(LIST, { saved: true });
  };

  // The player and the libraries as they are now, in place of what was read.
  const keep = (saved: PluginInstanceOut, changed: LibraryOut[]) =>
    setState((s) =>
      s.kind === "loaded"
        ? {
            ...s,
            players: s.players.some((p) => p.id === saved.id)
              ? s.players.map((p) => (p.id === saved.id ? saved : p))
              : [...s.players, saved],
            libraries: s.libraries.map((l) => changed.find((c) => c.id === l.id) ?? l),
          }
        : s,
    );

  if (place?.at === "new") {
    const plugin = plugins.find((p) => p.id === place.plugin);
    return (
      <>
        <Back />
        {plugin ? (
          <>
            <h3>Add {playerKind(plugin.id)}</h3>
            <NewPlayer
              key={plugin.id}
              plugin={plugin}
              players={players}
              libraries={libraries}
              onCancel={leave}
              onSaved={(saved, changed, refused) => {
                keep(saved, changed);
                const next = isMusicAssistant(plugin) ? " Now choose its library source, then save it at the end of this form." : "";
                setAdded({ id: saved.id, said: `Added ${saved.name}.${next}`, refused });
                navigate(playerPath(saved.id), { saved: true });
              }}
            />
          </>
        ) : (
          <p>
            No player plugin named {place.plugin} is loaded. <Link to={settingsSectionPath("plugins")}>Plugins</Link> lists which are
            installed, and why one failed to load.
          </p>
        )}
      </>
    );
  }

  if (place?.at === "player") {
    const player = players.find((p) => p.id === place.id);
    const plugin = plugins.find((p) => p.id === player?.plugin);
    const news = added?.id === place.id ? added : null;
    const test = player && (
      <>
        <TestNotification key={player.updated_at} player={player} />
        <p className="settings-muted">A test notification is sent with the settings as they were last saved.</p>
      </>
    );
    // While Music Assistant's library source is to be chosen, its list comes
    // first, and a test, which needs one, after the form.
    const chooseFirst = player !== undefined && lacksLibrarySource(player);
    return (
      <>
        <Back />
        {player ? (
          <>
            <h3>{player.name}</h3>
            <p className="settings-muted">{playerKind(player.plugin)}</p>
            <p role="status">{news?.said}</p>
            {news?.refused && (
              <ErrorSummary title={news.refused.title}>
                {news.refused.rest?.map((text) => <p key={text}>{text}</p>)}
              </ErrorSummary>
            )}
            {!(chooseFirst && player.state === "ready") && <InstanceState instance={player} />}
            {!chooseFirst && test}
            {plugin && (
              <PlayerForm
                key={player.id}
                plugin={plugin}
                player={player}
                libraries={libraries}
                onSaved={(saved, changed) => {
                  setAdded(null);
                  keep(saved, changed);
                }}
                onCancel={leave}
              />
            )}
            {chooseFirst && test}
            <DeleteInstance
              key={`delete-${player.id}`}
              instance={player}
              refuses="Boardtape refuses while a library is told of its sets through this player, and says which. To delete it, first untick those libraries under Libraries it serves, and save."
              onDeleted={(name) => forget(player.id, name)}
            />
          </>
        ) : (
          <p>There is no player {place.id}. It may have been deleted.</p>
        )}
      </>
    );
  }

  return (
    <>
      <p className="settings-muted">
        A player tells your media server when Boardtape has published something, so that it picks up the new files. It is
        told about the libraries it serves.
      </p>
      <p className="settings-said" role="status">
        {deleted}
      </p>
      <DataTable
        caption="Players"
        columns={columns(libraries)}
        rows={players}
        rowKey={(p) => p.id}
        empty="No players yet. Add one below."
      />
      <h3>Add a player</h3>
      {plugins.length === 0 && <p>No player plugin is loaded.</p>}
      <ul className="players-kinds" role="list">
        {plugins.map((p) => (
          <li key={p.id}>
            <Link to={newPlayerPath(p.id)}>
              <span className="visually-hidden">Add </span>
              {playerKind(p.id)}
            </Link>
            {whatItDoes(p.id) && <span className="settings-muted"> {whatItDoes(p.id)}</span>}
          </li>
        ))}
      </ul>
    </>
  );
}

function loaded(plugin: PluginInfo): plugin is LoadedPlugin {
  return plugin.kind !== null && plugin.state !== "failed_to_load";
}

function Back() {
  return (
    <p>
      <Link to={LIST}>All players</Link>
    </p>
  );
}

// Its state in the list. Music Assistant without a library source is not said
// to be ready: the setting that is still missing is a link to where it is
// chosen (CFG-11).
function PlayerState({ player }: { player: PluginInstanceOut }) {
  if (player.state !== "ready" || !lacksLibrarySource(player)) return <InstanceState instance={player} />;
  return (
    <div className="settings-cell players-to-do">
      <span>
        <StatusBadge tone="warning">
          <Link to={playerPath(player.id)}>
            Choose a library source<span className="visually-hidden"> for {player.name}</span>
          </Link>
        </StatusBadge>
      </span>
      <span className="settings-muted">Nothing is rescanned until one is chosen.</span>
    </div>
  );
}

function columns(libraries: LibraryOut[]): Column<PluginInstanceOut>[] {
  return [
    {
      key: "name",
      header: "Player",
      cell: (p) => (
        <div className="settings-cell">
          <span className="settings-name">{p.name}</span>
          <span className="settings-muted">{playerKind(p.plugin)}</span>
        </div>
      ),
    },
    { key: "state", header: "State", cell: (p) => <PlayerState player={p} /> },
    {
      key: "libraries",
      header: "Libraries",
      cell: (p) => {
        const served = libraries.filter((l) => l.player_instance_ids.includes(p.id));
        if (served.length === 0) return <span className="settings-muted">None, so it is told of nothing</span>;
        return <span className="data-table-name">{served.map((l) => l.name).join(", ")}</span>;
      },
    },
    { key: "test", header: "Test", cell: (p) => <TestNotification key={p.updated_at} player={p} /> },
    {
      key: "edit",
      header: "Actions",
      cell: (p) => (
        <Link to={playerPath(p.id)}>
          Edit<span className="visually-hidden"> {p.name}</span>
        </Link>
      ),
    },
  ];
}

type Search = { kind: "looking" } | { kind: "done"; answer: FoundMusicAssistantList } | { kind: "failed"; error: ErrorResponse };

// The form that adds a player. Music Assistant is looked for first, inside
// Home Assistant, and the one found is offered: its address is in the form.
function NewPlayer({
  plugin,
  players,
  ...form
}: Omit<Parameters<typeof PlayerForm>[0], "player" | "offered"> & { players: PluginInstanceOut[] }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const looks = isMusicAssistant(plugin);
  const [search, setSearch] = useState<Search>({ kind: "looking" });

  useEffect(() => {
    if (!looks) return;
    let current = true;
    void findMusicAssistant(fetchFn).then((result) => {
      if (!current) return;
      if (result.ok) setSearch({ kind: "done", answer: result.data });
      else if (result.denied) onDenied();
      else setSearch({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied, looks]);

  if (!looks) return <PlayerForm plugin={plugin} {...form} />;
  if (search.kind === "looking") return <p className="empty">Looking for Music Assistant.</p>;

  const found = search.kind === "done" ? search.answer.items[0] : undefined;
  const kind = playerKind(plugin.id);
  const name = players.some((p) => p.name === kind) ? undefined : kind;
  return (
    <>
      <MusicAssistantSteps />
      {search.kind === "failed" && (
        <p>
          Boardtape could not look for Music Assistant in Home Assistant: {search.error.message} Enter its address below.
        </p>
      )}
      {search.kind === "done" && search.answer.searched && !found && (
        <p>
          No Music Assistant app was found in this Home Assistant. If it is installed, start it and open this page again,
          or enter its address below.
        </p>
      )}
      {found && (
        <div className="settings-cell">
          <p>
            Found {found.name && found.name !== kind ? `${kind}, ${found.name},` : kind} in this Home Assistant
            {found.version && `, version ${found.version}`}. Its address, as Boardtape reaches it, is filled in below.
            {found.base_url && ` You open it at ${found.base_url}, where you create the token.`}
          </p>
          {found.hint && (
            <p>
              <StatusBadge tone="warning">Not usable yet</StatusBadge> {found.hint}
            </p>
          )}
        </div>
      )}
      <PlayerForm plugin={plugin} offered={{ name, found }} {...form} />
    </>
  );
}
