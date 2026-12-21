// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { SettingsSection } from "../sections";
import { placeOf } from "./addresses";
import { LibrariesSection } from "./LibrariesSection";

export const section: SettingsSection = {
  Component: LibrariesSection,
  hasAddress: (path) => placeOf(path) !== null,
};
