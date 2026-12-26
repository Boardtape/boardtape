// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What connecting Music Assistant takes, in its order (PLY-6): two steps in
// Music Assistant, then this form. The first is said again under the list of
// library sources, since a user who has other sources sees a list without
// Boardtape's folder in it. The names are Music Assistant 2.11's.

import { insideHomeAssistant } from "../../../lib/home-assistant";
import { HOME_ASSISTANT_LIBRARY_FOLDER } from "../../../lib/server-paths";

export function MusicAssistantSteps() {
  return (
    <ol className="players-steps">
      <li>
        <AddLocalFiles />
      </li>
      <li>In Music Assistant, create a token, as Token says below, and paste it there.</li>
      <li>Create the player here. Boardtape then lists Music Assistant&apos;s library sources: choose the one from step 1.</li>
    </ol>
  );
}

// How to add the folder to Music Assistant, as one or two sentences.
export function AddLocalFiles() {
  return (
    <>
      In Music Assistant&apos;s settings, under Music, add a Local files source for the folder Boardtape publishes to
      {insideHomeAssistant() && (
        <>
          , which is <code>{HOME_ASSISTANT_LIBRARY_FOLDER}</code> unless you chose another
        </>
      )}
      . Music Assistant 2.10 calls it a Filesystem provider.
    </>
  );
}
