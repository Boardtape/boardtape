// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The sections of the Settings screen that are built. SETTINGS_SECTIONS in
// router/routes.ts names all of CFG-1's, with their titles, addresses and
// order; a section is built when the folder of its id has a section.ts that
// exports `section`, which is found here. So a new section adds its own folder
// and changes no file that another section changes:
//
//   routes/settings/players/section.ts
//     export const section: SettingsSection = { Component: PlayersSection };
//
// Until then it is not in the Settings navigation, and its address is not
// found: nothing offers a section that does nothing.

import type { ComponentType } from "react";

import { SETTINGS_SECTIONS, type SettingsSectionId } from "../../router/routes";

export interface SettingsSection {
  // What the section shows below its heading, which the frame renders.
  Component: ComponentType;
  // Whether a path below the section's own (settings/<id>/...) names something
  // in it. Without this, every such path is not found.
  hasAddress?: (path: string) => boolean;
}

export type SettingsSections = Partial<Record<SettingsSectionId, SettingsSection>>;

const found = import.meta.glob<SettingsSection>("./*/section.ts", { eager: true, import: "section" });

// The id of each folder that has a section.ts, whether or not
// SETTINGS_SECTIONS names it (the tests check that it does).
export const SECTION_FOLDERS = Object.keys(found).map((file) => file.replace(/^\.\/|\/section\.ts$/g, ""));

export const BUILT_SECTIONS: SettingsSections = Object.fromEntries(
  SETTINGS_SECTIONS.flatMap(({ id }) => {
    const section = found[`./${id}/section.ts`];
    return section ? [[id, section]] : [];
  }),
);
