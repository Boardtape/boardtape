// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Light or dark (UI-1). Standalone, the UI follows the system's colour scheme
// unless the user picks light or dark, which this browser remembers. Inside
// Home Assistant it follows Home Assistant's own light or dark theme instead,
// and offers no choice (HA-7); when that cannot be read, the system's. The
// choice is applied as data-theme on <html>, which tokens.css reads; with none,
// prefers-color-scheme decides.
//
// Inside Home Assistant the UI also takes Home Assistant's own theme (ADR-0026):
// <html> gets data-host="home-assistant", which home-assistant.css reads, and
// the values of Home Assistant's theme variables, copied onto <html> under
// their own names. They follow Home Assistant as its theme changes.

import {
  useCallback,
  useLayoutEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import {
  applyHomeAssistantTheme,
  homeAssistantDarkMode,
  insideHomeAssistant,
  readHomeAssistantTheme,
  watchHomeAssistantTheme,
} from "../lib/home-assistant";
import { ThemeContext, useTheme, type ThemeChoice } from "./context";

const THEME_CHOICES: readonly { value: ThemeChoice; label: string }[] = [
  { value: "system", label: "System" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
];

// A display preference, not a credential (ADR-0023 decision 16 keeps tokens out
// of storage; this holds one of three words).
export const THEME_KEY = "boardtape.theme";

// How often to look at Home Assistant's theme again, while the page is shown:
// Home Assistant sends no message when it changes, and not every change
// rewrites what watchHomeAssistantTheme() watches.
export const HOME_ASSISTANT_THEME_POLL_MS = 2000;

function isChoice(value: unknown): value is ThemeChoice {
  return value === "system" || value === "light" || value === "dark";
}

function storedChoice(win: Window): ThemeChoice {
  try {
    const value = win.localStorage.getItem(THEME_KEY);
    return isChoice(value) ? value : "system";
  } catch {
    return "system";
  }
}

export function ThemeProvider({ children, win = window }: { children: ReactNode; win?: Window }) {
  const followsHomeAssistant = insideHomeAssistant();
  const [choice, setStoredChoice] = useState<ThemeChoice>(() => (followsHomeAssistant ? "system" : storedChoice(win)));
  const [homeAssistantDark, setHomeAssistantDark] = useState<boolean | null>(() =>
    followsHomeAssistant ? homeAssistantDarkMode(win) : null,
  );

  // Before the first paint, so the page never shows Boardtape's own look first.
  useLayoutEffect(() => {
    if (!followsHomeAssistant) return;
    const root = win.document.documentElement;
    root.setAttribute("data-host", "home-assistant");
    const look = () => {
      setHomeAssistantDark(homeAssistantDarkMode(win));
      applyHomeAssistantTheme(root, readHomeAssistantTheme(win));
    };
    look();
    const unwatch = watchHomeAssistantTheme(look, win);
    const timer = win.setInterval(() => {
      if (win.document.visibilityState !== "hidden") look();
    }, HOME_ASSISTANT_THEME_POLL_MS);
    win.document.addEventListener("visibilitychange", look);
    return () => {
      unwatch();
      win.clearInterval(timer);
      win.document.removeEventListener("visibilitychange", look);
      root.removeAttribute("data-host");
      applyHomeAssistantTheme(root, null);
    };
  }, [followsHomeAssistant, win]);

  const applied: ThemeChoice = followsHomeAssistant
    ? homeAssistantDark === null
      ? "system"
      : homeAssistantDark
        ? "dark"
        : "light"
    : choice;

  useLayoutEffect(() => {
    const root = win.document.documentElement;
    if (applied === "system") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", applied);
  }, [applied, win]);

  const setChoice = useCallback(
    (next: ThemeChoice) => {
      setStoredChoice(next);
      try {
        if (next === "system") win.localStorage.removeItem(THEME_KEY);
        else win.localStorage.setItem(THEME_KEY, next);
      } catch {
        // Storage refused (a private window): the choice lasts for this page.
      }
    },
    [win],
  );

  const theme = useMemo(
    () => ({ choice, setChoice, applied, followsHomeAssistant }),
    [choice, setChoice, applied, followsHomeAssistant],
  );
  return <ThemeContext.Provider value={theme}>{children}</ThemeContext.Provider>;
}

// The theme control in the shell. Not shown inside Home Assistant, whose own
// setting decides.
export function ThemeSelect() {
  const { choice, setChoice, followsHomeAssistant } = useTheme();
  if (followsHomeAssistant) return null;
  return (
    <label className="theme-select">
      <span>Theme</span>
      <select value={choice} onChange={(e) => isChoice(e.target.value) && setChoice(e.target.value)}>
        {THEME_CHOICES.map((c) => (
          <option key={c.value} value={c.value}>
            {c.label}
          </option>
        ))}
      </select>
    </label>
  );
}
