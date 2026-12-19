// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The UI: the theme, the router and the session around the page the address
// names. Until someone is signed in it shows the setup page (no administrator
// yet) or the sign-in page, and remembers the screen asked for; then the shell
// and the screen. Setup signs the new administrator in and goes on to its
// second step, the first library, which ends on the screen asked for. Inside Home Assistant, Home Assistant's sign-in is the only
// one: there is no setup or sign-in page, and those addresses are not found.

import type { ComponentType } from "react";

import { insideHomeAssistant } from "./lib/home-assistant";
import { ActivityScreen } from "./routes/activity/ActivityScreen";
import { ArchiveScreen } from "./routes/archive/ArchiveScreen";
import { IngestScreen } from "./routes/ingest/IngestScreen";
import { SettingsScreen } from "./routes/settings/SettingsScreen";
import { FirstLibraryPage } from "./routes/setup/FirstLibraryPage";
import { SetupPage } from "./routes/setup/SetupPage";
import { SignInPage } from "./routes/sign-in/SignInPage";
import { useRouter } from "./router/context";
import { Redirect, RouterProvider } from "./router/router";
import { HOME, isScreen, SETUP_LIBRARY, type ScreenId } from "./router/routes";
import { FetchContext, type Fetch } from "./session/http";
import { useSession } from "./session/context";
import { SessionProvider } from "./session/session";
import { ErrorBoundary } from "./shell/ErrorBoundary";
import { HomeAssistantSignedOut, Loading, Unavailable } from "./shell/Gate";
import { NotFound } from "./shell/NotFound";
import { Shell } from "./shell/Shell";
import { ThemeProvider } from "./theme/theme";

// Each screen's component. A new screen goes in router/routes.ts's SCREENS and
// here, in its own folder under routes/.
const SCREEN_COMPONENTS: Record<ScreenId, ComponentType> = {
  ingest: IngestScreen,
  activity: ActivityScreen,
  archive: ArchiveScreen,
  settings: SettingsScreen,
};

function Pages() {
  const { page, path, note, changes } = useRouter();
  const session = useSession();
  const { state } = session;
  const homeAssistant = insideHomeAssistant();
  // On the first page, a redirect the user did not ask for moves no focus.
  const quiet = changes === 0;
  const from = isScreen(page) ? path : undefined;

  if (state.kind === "loading") return <Loading />;
  if (state.kind === "failed") return <Unavailable error={state.error} onRetry={() => void session.refresh()} />;

  if (!homeAssistant && state.kind === "setup") {
    if (page !== "setup") return <Redirect to="setup" quiet={quiet} note={{ from: from ?? note.from }} />;
    return <SetupPage />;
  }

  if (state.kind !== "signed-in") {
    if (homeAssistant) return <HomeAssistantSignedOut />;
    if (page !== "sign-in") return <Redirect to="sign-in" quiet={quiet} note={{ from: from ?? note.from }} />;
    return <SignInPage />;
  }

  if (page === "home") return <Redirect to={HOME} quiet />;
  if (!homeAssistant) {
    // Signed in at setup's address: setup has just signed the administrator
    // in. Its second step offers the first library, unless one exists.
    if (page === "setup") return <Redirect to={SETUP_LIBRARY} note={{ from: note.from }} />;
    if (page === "setup-library") return <FirstLibraryPage />;
    if (page === "sign-in") return <Redirect to={note.from ?? HOME} />;
  }

  const Screen = isScreen(page) ? SCREEN_COMPONENTS[page] : NotFound;
  return (
    <Shell>
      {/* Reset on a change of screen, not of address within one: the Activity
          screen keeps its live stream open between its list and a job. */}
      <ErrorBoundary key={page}>
        <Screen />
      </ErrorBoundary>
    </Shell>
  );
}

export function App({ fetch }: { fetch?: Fetch }) {
  const pages = (
    <ThemeProvider>
      <RouterProvider>
        <SessionProvider>
          <Pages />
        </SessionProvider>
      </RouterProvider>
    </ThemeProvider>
  );
  return (
    <ErrorBoundary landmark>
      {fetch ? <FetchContext.Provider value={fetch}>{pages}</FetchContext.Provider> : pages}
    </ErrorBoundary>
  );
}
