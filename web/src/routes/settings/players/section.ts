// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { SettingsSection } from "../sections";
import { placeOf } from "./addresses";
import { PlayersSection } from "./PlayersSection";

export const section: SettingsSection = {
  Component: PlayersSection,
  hasAddress: (path) => placeOf(path) !== null,
};
