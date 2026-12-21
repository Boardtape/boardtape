// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen's sources section (work package 7.3; CFG-8, CFG-9): each
// YouTube source, with what it downloads with now (the versions, whether the
// PO-token sidecar answers and fits, whether it has cookies), Update yt-dlp
// now (7.4, SRC-8), and its settings. Another kind of source is set up under
// Plugins. The frame
// (../SettingsScreen.tsx) gives it its heading.

import { useEffect, useState } from "react";

import type {
  Downloader,
  DownloaderComponent,
  ErrorResponse,
  PluginInfo,
  PluginInstanceOut,
  YtDlpUpdate,
} from "../../../api/schema";
import { DataTable, type Column } from "../../../components/DataTable";
import { ErrorSummary } from "../../../components/FormField";
import { StatusBadge, type Tone } from "../../../components/StatusBadge";
import { Link } from "../../../router/router";
import { useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import type { LoadedPlugin } from "../forms/calls";
import { InstanceForm } from "../forms/InstanceForm";
import { instancePath, LISTS, newInstancePath } from "../plugins/addresses";
import { readInstalled, type Installed } from "../plugins/calls";
import { InstanceState } from "../plugins/PluginsSection";
import { readDownloader, updateYtDlp } from "./calls";
import { CookieFields } from "./CookieFields";
import { COOKIE_SETTINGS, COOKIES, YOUTUBE } from "./names";

import "./sources.css";

const SOURCE = "source";

type State = { kind: "loading" } | ({ kind: "loaded" } & Installed) | { kind: "failed"; error: ErrorResponse };

export function SourcesSection() {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [state, setState] = useState<State>({ kind: "loading" });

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
  }, [fetchFn, onDenied]);

  if (state.kind === "loading") return <p className="empty">Reading the sources.</p>;
  if (state.kind === "failed") return <Failure title="The sources could not be read." error={state.error} />;

  const sources = state.instances.filter((i) => i.kind === SOURCE);
  const youtube = sources.filter((i) => i.plugin === YOUTUBE);
  const others = sources.filter((i) => i.plugin !== YOUTUBE);
  const plugin = state.plugins.filter(loaded).find((p) => p.kind === SOURCE && p.id === YOUTUBE);

  const keep = (saved: PluginInstanceOut) =>
    setState((s) =>
      s.kind === "loaded" ? { ...s, instances: s.instances.map((i) => (i.id === saved.id ? saved : i)) } : s,
    );

  return (
    <>
      <p className="settings-muted">A source finds recordings and downloads them.</p>
      {youtube.map((source) => (
        <YouTubeSource key={source.id} plugin={plugin} source={source} onSaved={keep} />
      ))}
      {youtube.length === 0 && plugin && (
        <p>
          There is no YouTube source. <Link to={newInstancePath(SOURCE, YOUTUBE)}>Set up YouTube</Link>
        </p>
      )}
      {youtube.length === 0 && !plugin && (
        <p>
          The YouTube plugin is not loaded. <Link to={LISTS}>Plugins</Link> shows why.
        </p>
      )}
      {others.length > 0 && (
        <div className="sources-source">
          <h3>Other sources</h3>
          <ul>
            {others.map((source) => (
              <li key={source.id}>
                <Link to={instancePath(source.id)}>{source.name}</Link>
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}

function loaded(plugin: PluginInfo): plugin is LoadedPlugin {
  return plugin.kind !== null && plugin.state !== "failed_to_load";
}

function Failure({ title, error }: { title: string; error: ErrorResponse }) {
  return (
    <ErrorSummary title={title}>
      <p>{error.message}</p>
      {error.hint && <p>{error.hint}</p>}
    </ErrorSummary>
  );
}

function YouTubeSource({
  plugin,
  source,
  onSaved,
}: {
  plugin?: LoadedPlugin;
  source: PluginInstanceOut;
  onSaved: (saved: PluginInstanceOut) => void;
}) {
  const heading = `source-${source.id}`;
  return (
    <section className="sources-source" aria-labelledby={heading}>
      <h3 id={heading}>{source.name}</h3>
      {/* The form says why settings are not valid, beside each. */}
      {source.state !== "ready" && <InstanceState instance={source} />}
      <DownloadsWith source={source} />
      {plugin && (
        <InstanceForm key={source.id} plugin={plugin} instance={source} omit={COOKIE_SETTINGS} onSaved={onSaved}>
          {(form) => <CookieFields form={form} />}
        </InstanceForm>
      )}
    </section>
  );
}

// What was read last, and for which settings and which press of the button.
type Read = { of: string } & ({ kind: "read"; downloader: Downloader } | { kind: "failed"; error: ErrorResponse });

// What an update did, or why it did not.
type Update = { kind: "updating" } | { kind: "done"; done: YtDlpUpdate } | { kind: "failed"; error: ErrorResponse };

// What it downloads with, read again after a save, which may have changed the
// sidecar's address, and after an update.
function DownloadsWith({ source }: { source: PluginInstanceOut }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [read, setRead] = useState<Read | null>(null);
  const [again, setAgain] = useState(0);
  const wanted = `${source.updated_at} ${again}`;
  const busy = read?.of !== wanted;
  const said = again === 0 ? "" : busy ? "Checking." : read.kind === "read" ? "Checked." : "";
  const [update, setUpdate] = useState<Update | null>(null);
  const updating = update?.kind === "updating";

  const updateNow = () => {
    setUpdate({ kind: "updating" });
    void updateYtDlp(fetchFn).then((result) => {
      if (result.ok) setUpdate({ kind: "done", done: result.data });
      else if (result.denied) onDenied();
      else setUpdate({ kind: "failed", error: result.error });
      setAgain((n) => n + 1); // the yt-dlp row says which one is used now
    });
  };

  useEffect(() => {
    let current = true;
    void readDownloader(fetchFn, source.id).then((result) => {
      if (!current) return;
      if (result.ok) setRead({ of: wanted, kind: "read", downloader: result.data });
      else if (result.denied) onDenied();
      else setRead({ of: wanted, kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied, source.id, wanted]);

  return (
    <>
      {read === null && <p className="empty">Checking what it downloads with.</p>}
      {read?.kind === "failed" && <Failure title="What it downloads with could not be checked." error={read.error} />}
      {read?.kind === "read" && (
        <DataTable
          caption="What it downloads with"
          columns={COLUMNS}
          rows={[...read.downloader.items.map(part), cookiesOf(source)]}
          rowKey={(p) => p.id}
          empty="Nothing."
        />
      )}
      <div className="settings-actions">
        <button type="button" onClick={() => setAgain((n) => n + 1)} disabled={busy || updating}>
          {busy ? "Checking" : "Check again"}
          <span className="visually-hidden"> what {source.name} downloads with</span>
        </button>
        <button type="button" onClick={updateNow} disabled={updating}>
          {updating ? "Updating yt-dlp" : "Update yt-dlp now"}
        </button>
      </div>
      <p className="settings-said" role="status">
        {said}
      </p>
      <p className="settings-muted">
        Update yt-dlp now downloads the newest yt-dlp from the Python package index, pypi.org, for every YouTube
        source. It is used once it passes a self-test, and only while it is newer than the one installed with
        Boardtape. Boardtape never looks for one by itself.
      </p>
      <p className="settings-said" role="status">
        {updating ? "Downloading and testing the newest yt-dlp." : update?.kind === "done" ? update.done.message : ""}
      </p>
      {update?.kind === "failed" && <Failure title="yt-dlp was not updated." error={update.error} />}
    </>
  );
}

interface Part {
  id: string;
  name: string;
  version: string;
  tone: Tone;
  state: string;
  message: string | null;
  hint: string | null;
}

const STATES: Record<string, { tone: Tone; state: string }> = {
  ok: { tone: "success", state: "OK" },
  warn: { tone: "warning", state: "Warning" },
  fail: { tone: "failure", state: "Failure" },
};

// The API may add states: one that is not known here is shown as it is.
function part({ status, version, ...rest }: DownloaderComponent): Part {
  return { ...rest, version: version ?? "Not known", ...(STATES[status] ?? { tone: "neutral", state: status }) };
}

function cookiesOf(source: PluginInstanceOut): Part {
  const configured = source.secrets.some((s) => s.name === COOKIES && s.is_set);
  return {
    id: "cookies",
    name: "Cookies",
    version: "Not applicable",
    tone: "neutral",
    state: configured ? "Configured" : "Not configured",
    message: configured ? "Every download uses them." : "Downloads work without them.",
    hint: null,
  };
}

const COLUMNS: Column<Part>[] = [
  { key: "part", header: "Part", cell: (p) => <span className="settings-name">{p.name}</span> },
  { key: "version", header: "Version", cell: (p) => <span className="tc">{p.version}</span> },
  {
    key: "state",
    header: "State",
    cell: (p) => (
      <div className="settings-cell">
        <span>
          <StatusBadge tone={p.tone}>{p.state}</StatusBadge>
        </span>
        {p.message && <span className="settings-url">{p.message}</span>}
        {p.hint && <span className="settings-muted">{p.hint}</span>}
      </div>
    ),
  },
];
