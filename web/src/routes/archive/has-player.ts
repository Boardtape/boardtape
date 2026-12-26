// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

import { useEffect, useState } from "react";

import { useFetch } from "../../session/http";
import { allInstances } from "../settings/plugins/calls";

// Whether there is a player, of any kind: null until it is known, and when it
// could not be read, for which the Archive needs no message of its own.
export function useHasPlayer(): boolean | null {
  const fetchFn = useFetch();
  const [has, setHas] = useState<boolean | null>(null);
  useEffect(() => {
    let current = true;
    void allInstances(fetchFn).then((result) => {
      if (current && result.ok) setHas(result.data.some((instance) => instance.kind === "player"));
    });
    return () => {
      current = false;
    };
  }, [fetchFn]);
  return has;
}
