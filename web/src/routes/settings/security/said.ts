// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The security section's status line: what its forms say back.

import { useCallback, useState } from "react";

// A screen reader skips a message that repeats the last one.
export function useSaid(): [string, (text: string) => void] {
  const [said, setSaid] = useState("");
  const say = useCallback((text: string) => setSaid((last) => (last === text ? `${text}\u00a0` : text)), []);
  return [said, say];
}
