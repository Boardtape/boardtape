// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The theme, for every page (theme.tsx provides it).

import { createContext, useContext } from "react";

export type ThemeChoice = "system" | "light" | "dark";

export interface Theme {
  // The user's choice; "system" inside Home Assistant.
  choice: ThemeChoice;
  setChoice(choice: ThemeChoice): void;
  // What is applied: "system" leaves it to prefers-color-scheme.
  applied: ThemeChoice;
  followsHomeAssistant: boolean;
}

export const ThemeContext = createContext<Theme | null>(null);

export function useTheme(): Theme {
  const theme = useContext(ThemeContext);
  if (!theme) throw new Error("useTheme outside <ThemeProvider>");
  return theme;
}
