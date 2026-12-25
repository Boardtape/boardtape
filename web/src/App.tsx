// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The UI: the theme, the router and the session around the page the address
// names. Until someone is signed in it shows the setup page (no administrator
// yet) or the sign-in page, and remembers the screen asked for; then the shell
// and the screen. Setup signs the new administrator in and goes on to its
// second step, the first library, which ends on the screen asked for. Inside Home Assistant, Home Assistant's sign-in is the only
// one: there is no setup or sign-in page, and those addresses are not found.
//
// A session that ends under a screen that is open does not take the screen
// away (#505): it stays where it is, out of sight, with whatever was typed in
// it, while sign-in stands in its place at the same address. Once the same
// user has signed in, it is shown again.

import { useEffect, useLayoutEffect, useRef, type ComponentType, type ReactNode } from "react";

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
import { HOME, isScreen, SETUP_LIBRARY, type Page, type ScreenId } from "./router/routes";
import { FetchContext, type Fetch } from "./session/http";
import { useSession } from "./session/context";
import { SessionProvider } from "./session/session";
import { ErrorBoundary } from "./shell/ErrorBoundary";
import { HomeAssistantSignedOut, Loading, Unavailable } from "./shell/Gate";
import { NotFound } from "./shell/NotFound";
import { HiddenContext } from "./shell/hidden";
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

  // The session ended under what a signed-in user had open: it is kept, and
  // what stands in its place for now is the page that says what to do.
  let instead: ReactNode = null;
  if (session.ended && state.kind === "failed") {
    instead = <Unavailable error={state.error} onRetry={() => void session.refresh()} />;
  } else if (session.ended && state.kind === "signed-out") {
    instead = <SignInPage ended />;
  } else {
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
  }

  return (
    <>
      {instead}
      <Kept key={session.turn} hidden={instead !== null}>
        <FetchContext.Provider value={session.guarded}>
          <SignedIn page={page} from={note.from} />
        </FetchContext.Provider>
      </Kept>
    </>
  );
}

// What a signed-in user sees at the address.
function SignedIn({ page, from }: { page: Page; from: string | undefined }) {
  if (page === "home") return <Redirect to={HOME} quiet />;
  if (!insideHomeAssistant()) {
    // Signed in at setup's address: setup has just signed the administrator
    // in. Its second step offers the first library, unless one exists.
    if (page === "setup") return <Redirect to={SETUP_LIBRARY} note={{ from }} />;
    if (page === "setup-library") return <FirstLibraryPage />;
    if (page === "sign-in") return <Redirect to={from ?? HOME} />;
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

// What is kept while another page stands in its place: in the document, so
// that it loses nothing, and out of sight and out of reach (its frame, Shell
// or Gate, hides itself, so the layout has no element more). When it is shown
// again, focus goes back to where it was.
function Kept({ hidden, children }: { hidden: boolean; children: ReactNode }) {
  const focused = useRef<HTMLElement | null>(null);
  const wasHidden = useRef(hidden);
  useEffect(() => {
    if (wasHidden.current && !hidden) {
      const target = focused.current?.isConnected ? focused.current : document.getElementById("main");
      target?.focus();
    }
    wasHidden.current = hidden;
  }, [hidden]);
  // Where the focus was last, while what is kept was shown. Known to be hidden
  // before the page that stands in its place takes the focus, in its effect.
  const isHidden = useRef(hidden);
  useLayoutEffect(() => {
    isHidden.current = hidden;
  }, [hidden]);
  useEffect(() => {
    const remember = (event: FocusEvent) => {
      if (!isHidden.current && event.target instanceof HTMLElement) focused.current = event.target;
    };
    document.addEventListener("focusin", remember);
    return () => document.removeEventListener("focusin", remember);
  }, []);
  return <HiddenContext.Provider value={hidden}>{children}</HiddenContext.Provider>;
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
