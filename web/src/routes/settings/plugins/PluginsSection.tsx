// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen's plugins section (work package 7.1; CFG-3 to CFG-5):
// every installed plugin with its state, one that failed to load with why;
// every instance with its last health check, which can be run again here; and
// the generated form that sets up any plugin, or changes an instance, each at
// an address of its own. An instance's page can delete it (CFG-12), after a
// confirmation; the server refuses while something uses it, and says what. The
// frame (../SettingsScreen.tsx) gives it its heading.

import { useCallback, useEffect, useState, type ReactNode } from "react";

import type { ErrorResponse, PluginInfo, PluginInstanceOut } from "../../../api/schema";
import { ConfirmDialog } from "../../../components/ConfirmDialog";
import { DataTable, type Column } from "../../../components/DataTable";
import { ErrorSummary } from "../../../components/FormField";
import { StatusBadge, type Tone } from "../../../components/StatusBadge";
import { useRouter } from "../../../router/context";
import { Link } from "../../../router/router";
import { useFetch } from "../../../session/http";
import { Time } from "../../../components/Time";
import { useOnDenied } from "../../archive/performances";
import { deleteInstance, type LoadedPlugin } from "../forms/calls";
import { InstanceForm } from "../forms/InstanceForm";
import { instancePath, LISTS, newInstancePath, placeOf } from "./addresses";
import { checkHealth, readInstalled, type Installed } from "./calls";

type State = { kind: "loading" } | ({ kind: "loaded" } & Installed) | { kind: "failed"; error: ErrorResponse };

type Words = Record<string, { tone: Tone; text: string }>;

// CFG-4's states.
const PLUGIN_STATES: Words = {
  ready: { tone: "success", text: "Ready" },
  not_configured: { tone: "neutral", text: "Not configured" },
  invalid_configuration: { tone: "failure", text: "Invalid configuration" },
  failed_to_load: { tone: "failure", text: "Failed to load" },
};

const INSTANCE_STATES: Words = {
  ready: { tone: "success", text: "Ready" },
  disabled: { tone: "neutral", text: "Disabled" },
  invalid_configuration: { tone: "failure", text: "Invalid configuration" },
  plugin_unavailable: { tone: "failure", text: "Plugin unavailable" },
};

const HEALTH: Words = {
  ok: { tone: "success", text: "OK" },
  warn: { tone: "warning", text: "Warning" },
  fail: { tone: "failure", text: "Failure" },
};

const KINDS: Record<string, string> = { source: "Source", setlist: "Setlist", storage: "Storage", player: "Player" };

// The API may add values: one that is not known here is shown as it is.
function Badge({ of, value }: { of: Words; value: string }) {
  const { tone, text } = of[value] ?? { tone: "neutral", text: value };
  return <StatusBadge tone={tone}>{text}</StatusBadge>;
}

const kindOf = (kind: string | null) => (kind === null ? "Not known" : (KINDS[kind] ?? kind));

export function PluginsSection() {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const { path, navigate } = useRouter();
  const [state, setState] = useState<State>({ kind: "loading" });
  const [reads, setReads] = useState(0);
  const [checking, setChecking] = useState<ReadonlySet<number>>(new Set());
  const [said, setSaid] = useState("");
  const [failure, setFailure] = useState<{ title: string; error: ErrorResponse } | null>(null);
  const [deleting, setDeleting] = useState<PluginInstanceOut | null>(null);
  const [removing, setRemoving] = useState(false);

  const reload = useCallback(() => setReads((n) => n + 1), []);

  useEffect(() => {
    let current = true;
    void readInstalled(fetchFn).then((result) => {
      if (!current) return;
      if (result.ok) setState({ kind: "loaded", ...result.data });
      else if (result.denied) onDenied();
      else setState({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied, reads]);

  const check = async (instance: PluginInstanceOut) => {
    setFailure(null);
    setSaid(`Checking ${instance.name}.`);
    setChecking((ids) => new Set(ids).add(instance.id));
    const result = await checkHealth(fetchFn, instance.id);
    setChecking((ids) => new Set([...ids].filter((id) => id !== instance.id)));
    if (result.ok) {
      const { health } = result.data;
      setSaid(`Checked ${instance.name}: ${health ? (HEALTH[health.status]?.text ?? health.status) : "no result"}.`);
      setState((s) =>
        s.kind === "loaded" ? { ...s, instances: s.instances.map((i) => (i.id === instance.id ? result.data : i)) } : s,
      );
    } else if (result.denied) {
      onDenied();
    } else {
      setSaid("");
      setFailure({ title: `${instance.name} could not be checked.`, error: result.error });
      reload();
    }
  };

  const remove = async () => {
    if (!deleting) return;
    const { id, name } = deleting;
    setFailure(null);
    setRemoving(true);
    const result = await deleteInstance(fetchFn, id);
    setRemoving(false);
    setDeleting(null);
    if (result.ok || result.status === 404) {
      setSaid(`Deleted ${name}.`);
      reload();
      // Its form may hold edits, which are gone with it.
      navigate(LISTS, { saved: true });
    } else if (result.denied) {
      onDenied();
    } else {
      setSaid("");
      setFailure({ title: `${name} could not be deleted.`, error: result.error });
    }
  };

  if (state.kind === "loading") return <p className="empty">Reading the plugins.</p>;
  if (state.kind === "failed") return <Failure title="The plugins could not be read." error={state.error} />;

  const status = (
    <>
      <p className="settings-said" role="status">
        {said}
      </p>
      {failure && <Failure {...failure} />}
    </>
  );
  const health = (instance: PluginInstanceOut) => (
    <Health instance={instance} checking={checking.has(instance.id)} onCheck={() => void check(instance)} />
  );
  const leave = () => navigate(LISTS);
  const place = placeOf(path);

  if (place?.at === "new") {
    const plugin = state.plugins.filter(loaded).find((p) => p.kind === place.kind && p.id === place.plugin);
    return (
      <>
        <Back />
        {plugin ? (
          <>
            <h3>Set up {plugin.id}</h3>
            <InstanceForm
              key={`${plugin.kind}/${plugin.id}`}
              plugin={plugin}
              onSaved={(saved) => {
                setFailure(null);
                setSaid(`Added ${saved.name}.`);
                reload();
                navigate(LISTS, { saved: true });
              }}
              onCancel={leave}
            />
          </>
        ) : (
          <p>
            No {place.kind} plugin named {place.plugin} is loaded. The list of plugins shows which are installed, and why
            one failed to load.
          </p>
        )}
      </>
    );
  }

  if (place?.at === "instance") {
    const instance = state.instances.find((i) => i.id === place.id);
    const plugin = state.plugins.filter(loaded).find((p) => p.kind === instance?.kind && p.id === instance.plugin);
    return (
      <>
        <Back />
        {instance ? (
          <>
            <h3>{instance.name}</h3>
            <p className="settings-muted">
              {kindOf(instance.kind)}, {instance.plugin}
            </p>
            {status}
            {health(instance)}
            {plugin ? (
              <InstanceForm key={instance.id} plugin={plugin} instance={instance} onSaved={reload} onCancel={leave} />
            ) : (
              <InstanceState instance={instance} />
            )}
            <section aria-labelledby="plugin-instance-delete">
              <h4 id="plugin-instance-delete">Delete</h4>
              <p className="settings-muted">
                Boardtape refuses while a library or a subscription uses this instance, and says which.
              </p>
              <button type="button" disabled={removing} onClick={() => setDeleting(instance)}>
                Delete<span className="visually-hidden"> {instance.name}</span>
              </button>
            </section>
            <ConfirmDialog
              open={deleting !== null}
              title={`Delete ${deleting?.name ?? instance.name}?`}
              confirmLabel="Delete instance"
              busy={removing}
              files="Untouched: Boardtape deletes no file. A storage folder, and everything in it, stays where it is."
              onConfirm={() => void remove()}
              onCancel={() => setDeleting(null)}
            >
              <p>Its settings and its saved secrets are deleted. This cannot be undone.</p>
              {instance.kind === "player" && (
                <p>What it was told about each performance stays in that performance's history, under its name.</p>
              )}
            </ConfirmDialog>
          </>
        ) : (
          <p>There is no plugin instance {place.id}. It may have been deleted.</p>
        )}
      </>
    );
  }

  return (
    <>
      <p className="settings-muted">
        Plugins do the work that reaches outside Boardtape: sources find and download recordings, setlist importers read
        tracklists, storage holds the published files, and players are told about them. A plugin is set up by adding an
        instance of it.
      </p>
      {status}
      <DataTable
        caption="Plugin instances"
        columns={instanceColumns(health)}
        rows={state.instances}
        rowKey={(i) => i.id}
        empty="Nothing is set up yet. Choose a plugin below."
      />
      <DataTable
        caption="Installed plugins"
        columns={pluginColumns(state.instances)}
        // Two that failed may have the same id.
        rows={state.plugins.map((plugin, index) => ({ plugin, index }))}
        rowKey={(row) => row.index}
        empty="No plugins are installed."
      />
    </>
  );
}

function loaded(plugin: PluginInfo): plugin is LoadedPlugin {
  return plugin.kind !== null && plugin.state !== "failed_to_load";
}

function Back() {
  return (
    <p>
      <Link to={LISTS}>All plugins</Link>
    </p>
  );
}

function Failure({ title, error }: { title: string; error: ErrorResponse }) {
  return (
    <ErrorSummary title={title}>
      <p>{error.message}</p>
      {error.hint && <p>{error.hint}</p>}
    </ErrorSummary>
  );
}

export function InstanceState({ instance }: { instance: PluginInstanceOut }) {
  return (
    <div className="settings-cell">
      <span>
        <Badge of={INSTANCE_STATES} value={instance.state} />
      </span>
      {instance.message && <span className="settings-name">{instance.message}</span>}
      {instance.hint && <span className="settings-muted">{instance.hint}</span>}
    </div>
  );
}

// CFG-5: the last check's result, message, hint and time, and a way to run it.
function Health({
  instance,
  checking,
  onCheck,
}: {
  instance: PluginInstanceOut;
  checking: boolean;
  onCheck: () => void;
}) {
  const { health, name } = instance;
  return (
    <div className="settings-cell">
      {health ? (
        <>
          <span>
            <Badge of={HEALTH} value={health.status} /> <Time value={health.checked_at} />
          </span>
          {health.message && <span className="settings-url">{health.message}</span>}
          {health.hint && <span className="settings-muted">{health.hint}</span>}
        </>
      ) : (
        <span className="settings-muted">Not checked yet</span>
      )}
      <span>
        <button type="button" onClick={onCheck} disabled={checking} aria-label={`Check ${name} now`}>
          {checking ? "Checking" : "Check now"}
        </button>
      </span>
    </div>
  );
}

function instanceColumns(health: (instance: PluginInstanceOut) => ReactNode): Column<PluginInstanceOut>[] {
  return [
    {
      key: "name",
      header: "Name",
      cell: (i) => (
        <div className="settings-cell">
          <span className="settings-name">{i.name}</span>
          <span className="settings-muted">
            {kindOf(i.kind)}, {i.plugin}
          </span>
        </div>
      ),
    },
    { key: "state", header: "State", cell: (i) => <InstanceState instance={i} /> },
    { key: "health", header: "Health", cell: health },
    {
      key: "edit",
      header: "Actions",
      cell: (i) => (
        <Link to={instancePath(i.id)}>
          Edit<span className="visually-hidden"> {i.name}</span>
        </Link>
      ),
    },
  ];
}

function pluginColumns(instances: PluginInstanceOut[]): Column<{ plugin: PluginInfo; index: number }>[] {
  const used = (p: PluginInfo) => instances.some((i) => i.kind === p.kind && i.plugin === p.id);
  // A built-in setlist importer runs without an instance.
  const runsAlone = (p: PluginInfo) => p.state === "ready" && !used(p);
  return [
    {
      key: "plugin",
      header: "Plugin",
      cell: ({ plugin: p }) => (
        <div className="settings-cell">
          <span className="settings-name">{p.id}</span>
          {loaded(p) && <span className="settings-muted">{p.first_party ? "Comes with Boardtape" : "Third party"}</span>}
        </div>
      ),
    },
    { key: "kind", header: "Kind", cell: ({ plugin: p }) => kindOf(p.kind) },
    { key: "version", header: "Version", cell: ({ plugin: p }) => <span className="tc">{p.version ?? "Not known"}</span> },
    {
      key: "state",
      header: "State",
      cell: ({ plugin: p }) => (
        <div className="settings-cell">
          <span>
            <Badge of={PLUGIN_STATES} value={p.state} />
          </span>
          {p.error && <span className="settings-url">{p.error}</span>}
          {p.state === "failed_to_load" && (
            <span className="settings-muted">Fix or reinstall the plugin, then restart Boardtape.</span>
          )}
          {runsAlone(p) && <span className="settings-muted">Works without being set up.</span>}
        </div>
      ),
    },
    {
      key: "add",
      header: "Actions",
      cell: ({ plugin: p }) => {
        if (!loaded(p) || (runsAlone(p) && !hasSettings(p))) return <span className="settings-muted">Nothing to set up</span>;
        return (
          <Link to={newInstancePath(p.kind, p.id)}>
            {used(p) ? "Add another" : "Set up"}
            <span className="visually-hidden"> {p.id}</span>
          </Link>
        );
      },
    },
  ];
}

function hasSettings(plugin: PluginInfo): boolean {
  return Object.keys((plugin.config_schema?.properties as object | undefined) ?? {}).length > 0;
}
