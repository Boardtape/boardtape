// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Delete section of a plugin instance's page (CFG-12), wherever that page
// is: under Plugins, and a player's under Players (#454). It asks first; the
// server refuses while something uses the instance and says what, which is
// shown here, and the instance stays.

import { useState } from "react";

import type { ErrorResponse, PluginInstanceOut } from "../../../api/schema";
import { ConfirmDialog } from "../../../components/ConfirmDialog";
import { ErrorSummary } from "../../../components/FormField";
import { useFetch } from "../../../session/http";
import { useOnDenied } from "../../archive/performances";
import { deleteInstance } from "./calls";

export function DeleteInstance({
  instance,
  refuses,
  onDeleted,
}: {
  instance: PluginInstanceOut;
  // What the server refuses for, said before anyone asks.
  refuses: string;
  // Called with the name of the instance once it is gone.
  onDeleted: (name: string) => void;
}) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [asking, setAsking] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [failure, setFailure] = useState<ErrorResponse | null>(null);
  const { id, name } = instance;

  const remove = async () => {
    setFailure(null);
    setRemoving(true);
    const result = await deleteInstance(fetchFn, id);
    setRemoving(false);
    setAsking(false);
    // One that is already gone is as good as deleted.
    if (result.ok || result.status === 404) onDeleted(name);
    else if (result.denied) onDenied();
    else setFailure(result.error);
  };

  return (
    <section aria-labelledby="plugin-instance-delete">
      <h4 id="plugin-instance-delete">Delete</h4>
      <p className="settings-muted">{refuses}</p>
      {failure && (
        <ErrorSummary title={`${name} could not be deleted.`}>
          <p>{failure.message}</p>
          {failure.hint && <p>{failure.hint}</p>}
        </ErrorSummary>
      )}
      <button type="button" disabled={removing} onClick={() => setAsking(true)}>
        Delete<span className="visually-hidden"> {name}</span>
      </button>
      <ConfirmDialog
        open={asking}
        title={`Delete ${name}?`}
        confirmLabel="Delete instance"
        busy={removing}
        files="Untouched: Boardtape deletes no file. A storage folder, and everything in it, stays where it is."
        onConfirm={() => void remove()}
        onCancel={() => setAsking(false)}
      >
        <p>Its settings and its saved secrets are deleted. This cannot be undone.</p>
        {instance.kind === "player" && (
          <p>What it was told about each performance stays in that performance's history, under its name.</p>
        )}
      </ConfirmDialog>
    </section>
  );
}
