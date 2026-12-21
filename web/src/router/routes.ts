// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The UI's pages and their addresses (UI-5: one URL per screen). A page's path
// is written here without its leading slash ("ingest"), and becomes a URL only
// through href(), which puts it under the page's prefix with url() (ADR-0023
// decision 8). Nothing else in the UI writes a path of its own.

import { url } from "../lib/prefix";

// The four screens, in the shell's order (PD-2).
export const SCREENS = [
  { id: "ingest", title: "Ingest" },
  { id: "activity", title: "Activity" },
  { id: "archive", title: "Archive" },
  { id: "settings", title: "Settings" },
] as const;

export type ScreenId = (typeof SCREENS)[number]["id"];

// Every page the UI can show. "home" is the root, which opens HOME.
// "setup-library" is the setup wizard's second step, the first library, at
// setup/library.
export type Page = ScreenId | "sign-in" | "setup" | "setup-library" | "not-found" | "home";

// The address of the setup wizard's second step (SETUP-5).
export const SETUP_LIBRARY = "setup/library";

// Where the root goes once signed in: the Archive (S1).
export const HOME: ScreenId = "archive";

const SCREEN_IDS = new Set<string>(SCREENS.map((s) => s.id));

export function isScreen(page: string): page is ScreenId {
  return SCREEN_IDS.has(page);
}

// A path below the app's root, with no slash at either end (ingest, or empty
// for the root), from an address's path below the prefix, or from Home
// Assistant's route.path, which has the same shape.
export function pathOf(address: string): string {
  return address.replace(/^\/+|\/+$/g, "");
}

// A job's own address on the Activity screen: activity/<job id>.
const ACTIVITY_JOB = /^activity\/([1-9][0-9]{0,15})$/;

// The job a path names on the Activity screen, or null for the list.
export function activityJobOf(path: string): number | null {
  const match = ACTIVITY_JOB.exec(path);
  return match ? Number(match[1]) : null;
}

// The path of a job's own address on the Activity screen.
export function activityJobPath(id: number): string {
  return `activity/${id}`;
}

// A performance's own address on the Archive screen: archive/<performance id>.
const ARCHIVE_PERFORMANCE = /^archive\/([1-9][0-9]{0,15})$/;

// The performance a path names on the Archive screen, or null for the list.
export function archivePerformanceOf(path: string): number | null {
  const match = ARCHIVE_PERFORMANCE.exec(path);
  return match ? Number(match[1]) : null;
}

// The path of a performance's own address on the Archive screen.
export function archivePerformancePath(id: number): string {
  return `archive/${id}`;
}

// A performance's chapter editor: archive/<performance id>/editor (SET-4).
const ARCHIVE_EDITOR = /^archive\/([1-9][0-9]{0,15})\/editor$/;

// The performance whose chapter editor a path names, or null for none.
export function archiveEditorOf(path: string): number | null {
  const match = ARCHIVE_EDITOR.exec(path);
  return match ? Number(match[1]) : null;
}

// The path of a performance's chapter editor.
export function archiveEditorPath(id: number): string {
  return `archive/${id}/editor`;
}

// The Ingest screen opened to attach a tracklist to a performance (ARC-4):
// ingest/attach/<performance id>. The screen chooses the performance, then
// shows its own address.
const INGEST_ATTACH = /^ingest\/attach\/([1-9][0-9]{0,15})$/;

// The performance a path asks the Ingest screen to attach a tracklist to.
export function ingestAttachOf(path: string): number | null {
  const match = INGEST_ATTACH.exec(path);
  return match ? Number(match[1]) : null;
}

// The path that opens the Ingest screen with a performance chosen for a tracklist.
export function ingestAttachPath(id: number): string {
  return `ingest/attach/${id}`;
}

// The address a bookmarklet made with a path opens, such as one made inside Home
// Assistant (ADR-0023 decision 24). The Ingest screen shows it, then moves to its
// own address.
export const INGEST_BOOKMARKLET = "ingest/bookmarklet";

// The sections of the Settings screen (CFG-1), in its order, each with an
// address of its own: settings/<id>. An id is also the section's folder under
// routes/settings/, whose sections.ts says which of them are built.
export const SETTINGS_SECTIONS = [
  { id: "libraries", title: "Libraries" },
  { id: "sources", title: "Sources" },
  { id: "subscriptions", title: "Subscriptions" },
  { id: "players", title: "Players" },
  { id: "plugins", title: "Plugins" },
  { id: "bookmarklet", title: "Bookmarklet" },
  { id: "security", title: "Security" },
  { id: "diagnostics", title: "Diagnostics" },
] as const;

export type SettingsSectionId = (typeof SETTINGS_SECTIONS)[number]["id"];

const SETTINGS_SECTION = /^settings\/([^/]+)(?:\/|$)/;

// The section a path names, by its own address or one below it, or null for
// none. The section itself says which addresses below it exist.
export function settingsSectionOf(path: string): SettingsSectionId | null {
  const id = SETTINGS_SECTION.exec(path)?.[1];
  return SETTINGS_SECTIONS.find((s) => s.id === id)?.id ?? null;
}

// The path of a section's own address.
export function settingsSectionPath(id: SettingsSectionId): string {
  return `settings/${id}`;
}

// A subscription's own address on the Settings screen: settings/subscriptions/<id>.
const SETTINGS_SUBSCRIPTION = /^settings\/subscriptions\/([1-9][0-9]{0,15})$/;

// The subscription a path names on the Settings screen, or null for none.
export function settingsSubscriptionOf(path: string): number | null {
  const match = SETTINGS_SUBSCRIPTION.exec(path);
  return match ? Number(match[1]) : null;
}

// The path of a subscription's own address on the Settings screen.
export function settingsSubscriptionPath(id: number): string {
  return `settings/subscriptions/${id}`;
}

// The page a path names. A screen has its own path, and some have addresses
// below it: a job on the Activity screen (activity/<id>), a performance on the
// Archive screen (archive/<id>) and its chapter editor (archive/<id>/editor), a
// section of the Settings screen (settings/<section>) and what the section has
// below it (settings/subscriptions/<id>), and the Ingest screen opened to attach a
// tracklist to a performance (ingest/attach/<id>) or by a bookmarklet
// (ingest/bookmarklet).
export function pageOf(path: string): Page {
  if (path === "") return "home";
  if (path === "sign-in" || path === "setup") return path;
  if (path === SETUP_LIBRARY) return "setup-library";
  if (isScreen(path)) return path;
  if (activityJobOf(path) !== null) return "activity";
  if (path === INGEST_BOOKMARKLET || ingestAttachOf(path) !== null) return "ingest";
  if (archivePerformanceOf(path) !== null || archiveEditorOf(path) !== null) return "archive";
  if (settingsSectionOf(path) !== null) return "settings";
  return "not-found";
}

// The URL of a path, under the page's prefix.
export function href(path: string, base?: string): string {
  return url(`/${path}`, base);
}

// The path of this page's own address, below the prefix.
export function currentPath(pathname: string, base: string): string {
  return pathOf(pathname.startsWith(base) ? pathname.slice(base.length) : pathname);
}

export function titleOf(page: ScreenId): string {
  return SCREENS.find((s) => s.id === page)?.title ?? page;
}
