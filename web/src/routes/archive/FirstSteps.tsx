// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the Archive shows while it is empty (ARC-2): the steps that fill it, in
// the reader's own state (a library, a recording, Music Assistant), and how to
// import recordings that exist already. The steps are links and hold nothing
// back: every screen opens at every step (HA-3, ADR-0023 decision 17).

import "./first-steps.css";

import { useEffect, useState } from "react";

import { insideHomeAssistant } from "../../lib/home-assistant";
import { Link } from "../../router/router";
import { SETUP_LIBRARY } from "../../router/routes";
import { useFetch } from "../../session/http";
import { NEW_LIBRARY } from "../settings/libraries/addresses";
import { LIST as PLAYERS } from "../settings/players/addresses";
import { listPerformances, NO_FILTERS } from "./calls";

// Whether any performance is in the trash. The list leaves those out, so an
// archive with nothing else in it is empty, and its filters are not shown.
function useHasDeleted(): boolean {
  const fetchFn = useFetch();
  const [has, setHas] = useState(false);
  useEffect(() => {
    let current = true;
    void listPerformances(fetchFn, { ...NO_FILTERS, states: ["deleted"] }).then((result) => {
      if (current && result.ok) setHas(result.data.items.length > 0);
    });
    return () => {
      current = false;
    };
  }, [fetchFn]);
  return has;
}

export function FirstSteps({
  hasLibrary,
  hasPlayer,
  onShowDeleted,
}: {
  // Null when it could not be read.
  hasLibrary: boolean | null;
  hasPlayer: boolean | null;
  onShowDeleted(): void;
}) {
  const inside = insideHomeAssistant();
  const hasDeleted = useHasDeleted();
  return (
    <div className="archive-empty first-steps">
      <p>
        <strong>The archive is empty.</strong> {hasLibrary === false ? "To set Boardtape up:" : "To fill it:"}
      </p>
      <ol className="first-steps-list">
        {hasLibrary === false && (
          <li>
            {/* The setup wizard is never shown inside Home Assistant (ADR-0023 decision 17). */}
            <Link to={inside ? NEW_LIBRARY : SETUP_LIBRARY} className="first-steps-action first-steps-primary">
              Create a library
            </Link>
            <p>A library is a folder that Boardtape publishes your recordings to.</p>
          </li>
        )}
        <li>
          <Link to="ingest" className="first-steps-action">
            Add a recording
          </Link>
          <p>
            {hasLibrary === false ? "Once there is a library, paste" : "Paste"} a link to it on the Ingest screen, and
            Boardtape downloads, tags and publishes it to your library. It appears here as soon as it is added.
          </p>
        </li>
        {hasPlayer !== true && (
          <li>
            <Link to={PLAYERS} className="first-steps-action">
              Connect Music Assistant
            </Link>
            <p>Optional: to listen to your recordings there.</p>
          </li>
        )}
      </ol>
      {hasDeleted && (
        <button type="button" onClick={onShowDeleted}>
          Show deleted performances
        </button>
      )}
      {/* Inside Home Assistant there is no shell to run import-dir in (HA-2):
          the app's import root is Home Assistant's share folder. */}
      {inside ? (
        <p className="archive-empty-import">
          Recordings you already have can be imported: put the <code>.m4a</code> files, named{" "}
          <code>Title [id].m4a</code> as yt-dlp names them, in Home Assistant&apos;s <code>share</code> folder, or a
          folder in it, for example with the Samba share app, and import them on the Ingest screen.
        </p>
      ) : (
        <p className="archive-empty-import">
          Recordings you already have can be imported: put the <code>.m4a</code> files, named{" "}
          <code>Title [id].m4a</code> as yt-dlp names them, in an import root, and run <code>boardtape import-dir</code>{" "}
          with the folder and the library, or import them on the Ingest screen.
        </p>
      )}
    </div>
  );
}

// The same third step, for an archive that has a set and no player.
export function ConnectPlayerHint() {
  return (
    <p className="first-steps-player">
      To listen in Music Assistant, <Link to={PLAYERS}>connect it under Settings, Players</Link>.
    </p>
  );
}
