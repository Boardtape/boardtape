// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The frame around the four screens: the navigation, the account and the theme
// choice. Standalone it has the masthead; inside Home Assistant, whose own
// toolbar names the app, a compact screen switcher instead (HA-7), and in place
// of Sign out it says Signed in through Home Assistant, since Boardtape keeps no
// session of its own there (ADR-0023 decisions 16 and 17).

import { useState, type ReactNode } from "react";

import type { ErrorResponse } from "../api";
import { ErrorSummary } from "../components/FormField";
import { insideHomeAssistant } from "../lib/home-assistant";
import { useRouter } from "../router/context";
import { Link } from "../router/router";
import { HOME, SCREENS } from "../router/routes";
import { useSession } from "../session/context";
import { ThemeSelect } from "../theme/theme";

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
  return (
    <div className={homeAssistant ? "app app-home-assistant" : "app"}>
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
      <main id="main" tabIndex={-1}>
        {children}
      </main>
    </div>
  );
}
