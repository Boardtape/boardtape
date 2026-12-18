// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the Activity screen's stream runs on: the browser's EventSource, timers
// and visibility, or a test's (stream.ts).

import { createContext, useContext } from "react";

import { browserEnvironment, type StreamEnvironment } from "./stream";

export const StreamEnvironmentContext = createContext<(() => StreamEnvironment) | null>(null);

export function useStreamEnvironment(): () => StreamEnvironment {
  return useContext(StreamEnvironmentContext) ?? browserEnvironment;
}
