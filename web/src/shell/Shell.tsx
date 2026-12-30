// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The frame around the four screens: the navigation, the account and the theme
// choice. Standalone it has the masthead; inside Home Assistant, whose own
// toolbar names the app, a compact screen switcher instead (HA-7), and in place
// of Sign out it says Signed in through Home Assistant, since Boardtape keeps no
// session of its own there (ADR-0023 decisions 16 and 17). When Home
// Assistant's session ends under a screen, the frame says so above the screen,
// which stays as it is with whatever was typed in it (HA-8, #506). While
// something on the screen is unsaved, it says to save before leaving through
// Home Assistant's sidebar, which Boardtape cannot ask about (#564).

import { useContext, useEffect, useRef, useState, type ReactNode } from "react";

import type { ErrorResponse } from "../api";
import { ErrorSummary } from "../components/FormField";
import { insideHomeAssistant } from "../lib/home-assistant";
import { useRouter } from "../router/context";
import { Link } from "../router/router";
import { HOME, SCREENS } from "../router/routes";
import { useSession } from "../session/context";
import { ThemeSelect } from "../theme/theme";
import { keepFocus } from "./focus";
import { HiddenContext } from "./hidden";

function ScreenNav() {
  const { page } = useRouter();
  return (
    <nav className="screen-nav" aria-label="Screens">
      {/* list-style: none drops list semantics in WebKit/VoiceOver; role restores them. */}
      <ul role="list">
        {SCREENS.map((s) => (
          <li key={s.id}>
            <Link to={s.id} aria-current={page === s.id ? "page" : undefined}>
              {s.title}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}

function Account() {
  const session = useSession();
  const { leave } = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorResponse | null>(null);
  const username = session.state.kind === "signed-in" ? session.state.name : null;

  const signOut = async () => {
    setBusy(true);
    setError(null);
    const failed = await session.signOut();
    setBusy(false);
    setError(failed);
  };

  return (
    <div className="account">
      {username && (
        <p className="account-user">
          Signed in as <strong>{username}</strong>
        </p>
      )}
      <ThemeSelect />
      <button type="button" onClick={() => leave(() => void signOut())} disabled={busy} aria-busy={busy || undefined}>
        Sign out
      </button>
      {error && <ErrorSummary title={`Could not sign out. ${error.message}`}>{error.hint && <p>{error.hint}</p>}</ErrorSummary>}
    </div>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const homeAssistant = insideHomeAssistant();
  // Kept out of sight while the user signs in again (App.tsx).
  const hidden = useContext(HiddenContext);
  // A control that goes away while it has the focus hands it to its section's heading (focus.ts).
  const main = useRef<HTMLElement>(null);
  useEffect(() => (main.current ? keepFocus(main.current) : undefined), []);
  return (
    <div className={homeAssistant ? "app app-home-assistant" : "app"} hidden={hidden}>
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      {homeAssistant ? (
        <header className="switcher">
          <ScreenNav />
          <p className="account-note">Signed in through Home Assistant</p>
        </header>
      ) : (
        <header className="masthead">
          <Link to={HOME} className="wordmark">
            <span className="brand-mark" aria-hidden="true" />
            Boardtape
          </Link>
          <ScreenNav />
          <Account />
        </header>
      )}
      <main id="main" ref={main} tabIndex={-1}>
        {homeAssistant && <SessionEnded />}
        {children}
        {homeAssistant && <SaveBeforeLeaving />}
      </main>
    </div>
  );
}

// Inside Home Assistant, a request was refused because Home Assistant's
// session has ended. Nothing more can be loaded or saved until the page is
// loaded again, which signs in through Home Assistant; the screen stays, so
// that what was typed can still be read and copied.
function SessionEnded() {
  const { ended } = useSession();
  if (!ended) return null;
  return (
    <div className="session-ended" role="alert">
      <p>
        <strong>Your Home Assistant session has ended.</strong> Boardtape cannot load or save anything until you reload
        the page. Reloading loses what you have not saved, so copy it first.
      </p>
      <button type="button" onClick={() => window.location.reload()}>
        Reload the page
      </button>
    </div>
  );
}

// Home Assistant's sidebar, and its Back to another panel, take this frame away
// with what was typed in it, and a page in a frame can neither stop that nor
// ask. So it is said while there is something to lose. It stands at the foot of
// the window, where its coming and going moves nothing the user is typing in or
// about to press. The element is always there, so that a screen reader hears
// the sentence when it comes, once, with the focus where it was (UI-3).
function SaveBeforeLeaving() {
  const { unsaved } = useRouter();
  // Nothing can be saved then, and SessionEnded says what to do instead.
  const { ended } = useSession();
  const shown = unsaved && !ended;
  // A field at the foot of the window is brought above the sentence that has
  // just covered it; one that is in view stays where it is.
  useEffect(() => {
    const focused = document.activeElement;
    if (shown && focused?.closest("#main .page")) focused.scrollIntoView?.({ block: "nearest" });
  }, [shown]);
  return (
    <div className="save-before-leaving" role="status">
      {shown && (
        <p>
          Save your changes before you leave through Home Assistant&apos;s sidebar: Home Assistant does not ask first, and
          they would be lost.
        </p>
      )}
    </div>
  );
}
