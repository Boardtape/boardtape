// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useState } from "react";

import { url } from "./lib/prefix";
import { formatTimecode, markerOffset } from "./lib/timecode";

type Health = { status: "ok"; version: string };

function isHealth(value: unknown): value is Health {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return v.status === "ok" && typeof v.version === "string";
}

const SCREENS = [
  { name: "Ingest", note: "URLs, tracklists, drag and drop" },
  { name: "Activity", note: "Live jobs, logs, retries" },
  { name: "Archive", note: "Performances and chapter editor" },
  { name: "Settings", note: "Plugins, schedules, layouts" },
];

// Synthetic demo markers for the placeholder ruler.
const DURATION = 2 * 3600;
const MARKERS = [0, 1110, 2460, 3753, 5022, 6300];

export function App() {
  const [health, setHealth] = useState<Health | "down" | null>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    fetch(url("/api/v1/system/health"), { signal: ctrl.signal })
      .then((r) => (r.ok ? (r.json() as Promise<unknown>) : Promise.reject(new Error(r.statusText))))
      .then((body) => setHealth(isHealth(body) ? body : "down"))
      .catch((e: unknown) => {
        if (!(e instanceof DOMException && e.name === "AbortError")) setHealth("down");
      });
    return () => ctrl.abort();
  }, []);

  return (
    <main className="shell">
      <header className="masthead">
        <span className="tape">Phase 0</span>
        <h1 className="wordmark">Boardtape</h1>
        <p className="tagline">An open-source archive for DJ sets, concerts, festival streams and radio sessions.</p>
      </header>

      <section aria-label="Timeline preview">
        <div className="ruler" role="img" aria-label="Chapter markers on a two-hour timeline">
          {MARKERS.map((t) => (
            <div className="tick" key={t} style={{ left: `${markerOffset(t, DURATION)}%` }}>
              <span className="tc">{formatTimecode(t)}</span>
            </div>
          ))}
        </div>
      </section>

      <section className="screens" aria-label="Screens coming in Phase 1">
        {/* list-style: none drops list semantics in WebKit/VoiceOver; role restores them. */}
        <ol role="list">
          {SCREENS.map((s, i) => (
            <li key={s.name}>
              <span className="num tc">{String(i + 1).padStart(2, "0")}</span>
              <span className="name">{s.name}</span>
              <span className="soon">{s.note} · Phase 1</span>
            </li>
          ))}
        </ol>
      </section>

      <footer className="status" aria-live="polite">
        <span>API</span>
        {health === null && <strong>checking…</strong>}
        {health === "down" && <strong>unreachable</strong>}
        {health && health !== "down" && (
          <>
            <strong>{health.status}</strong>
            <span className="tc">v{health.version}</span>
          </>
        )}
      </footer>
    </main>
  );
}
