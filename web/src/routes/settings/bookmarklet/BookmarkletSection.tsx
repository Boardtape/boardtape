// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The bookmarklet section (work package 7.5; CFG-7): make the 1001tracklists
// bookmarklet for an address the operator confirms, and say how to install it.
// The server makes the link and checks the address; the link holds nothing but
// that address. Inside Home Assistant the address is Home Assistant's, with the
// path of its panel for Boardtape, which Home Assistant's page reports (work
// package 7.10; HA-11, ADR-0023 decision 23): never this frame's own, which ends
// with the session (HA-12). On the Home Assistant app's own port (HA-10, ADR-0023
// decision 26) the address has the path the UI is served under, /boardtape.

import { useCallback, useEffect, useRef, useState, type FormEvent, type MouseEvent } from "react";

import type { BookmarkletOut, ErrorResponse } from "../../../api/schema";
import { ErrorSummary, Field, FormField } from "../../../components/FormField";
import { insideHomeAssistant } from "../../../lib/home-assistant";
import { prefix } from "../../../lib/prefix";
import { useRouter } from "../../../router/context";
import { clientFor, fieldError, useFetch } from "../../../session/http";
import { attempt } from "../../archive/calls";
import { useOnDenied } from "../../archive/performances";
import { defaultAddress, onlyThisComputer, opens } from "./address";

import "./bookmarklet.css";

export function BookmarkletSection() {
  return (
    <>
      <p>
        The bookmarklet is a bookmark that reads the 1001tracklists page you have open and hands its tracklist to
        Boardtape&rsquo;s Ingest screen. It is made for one address, and holds that address and no password.
      </p>
      {insideHomeAssistant() ? <HomeAssistantGenerator /> : <Generator />}
    </>
  );
}

function HomeAssistantGenerator() {
  // From the router, which hears Home Assistant's page: a subscription of this
  // section's own would send the router back to the section it came from (#362).
  const { panel } = useRouter();
  return (
    <>
      <p>
        <strong>The browser must be signed in to Home Assistant when you click the bookmarklet.</strong> If it is not, Home
        Assistant&rsquo;s sign-in page drops the tracklist: sign in, then click the bookmarklet again.
      </p>
      {panel === null ? (
        <p className="empty">Asking Home Assistant for the address of Boardtape&rsquo;s panel.</p>
      ) : (
        // Another panel path is another bookmarklet.
        <AddressForm key={panel} start={window.location.origin} path={panel} host="Home Assistant" />
      )}
    </>
  );
}

function Generator() {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [address, setAddress] = useState<string | null>(null);

  // The address starts from server.base_url. If that cannot be read, the
  // address in use is as good a start: the operator confirms it either way.
  useEffect(() => {
    let current = true;
    void attempt(() => clientFor(fetchFn).GET("/api/v1/settings")).then((result) => {
      if (!current) return;
      if (!result.ok && result.denied) onDenied();
      else setAddress(defaultAddress(result.ok ? result.data.items : [], window.location.origin));
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied]);

  if (address === null) return <p className="empty">Reading this server&rsquo;s address.</p>;
  // Outside Home Assistant the UI has a prefix only on the app's own port.
  return <AddressForm start={address} path={prefix()} host="Boardtape" />;
}

// `path` is the path of Home Assistant's panel, or the own port's /boardtape,
// or empty; `host` names what the address reaches.
function AddressForm({ start, path, host }: { start: string; path: string; host: "Home Assistant" | "Boardtape" }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [address, setAddress] = useState(start);
  const [made, setMade] = useState<BookmarkletOut | null>(null);
  const [error, setError] = useState<ErrorResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const result = useRef<HTMLHeadingElement>(null);
  const focus = useRef<"input" | "result" | null>(null);
  useEffect(() => {
    if (focus.current === "input") input.current?.focus();
    if (focus.current === "result") result.current?.focus();
    focus.current = null;
  });

  const destination = opens(address, path);
  const wrong = fieldError(error, "origin");

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    const answer = await attempt(() =>
      clientFor(fetchFn).GET("/api/v1/bookmarklet", {
        params: { query: { origin: address.trim(), ...(path && { path }) } },
      }),
    );
    setBusy(false);
    if (answer.ok) {
      focus.current = "result";
      setMade(answer.data);
    } else if (answer.denied) {
      onDenied();
    } else {
      if (fieldError(answer.error, "origin")) focus.current = "input";
      setError(answer.error);
    }
  };

  return (
    <>
      <form className="form bookmarklet-form" onSubmit={(e) => void submit(e)} noValidate>
        {error && (
          <ErrorSummary title={error.message}>
            {fieldError(error, "path") && <p>{fieldError(error, "path")}</p>}
            {!wrong && error.hint && <p>{error.hint}</p>}
          </ErrorSummary>
        )}
        <FormField
          ref={input}
          label={`${host}'s address`}
          hint="As the browser that will use the bookmarklet reaches it: http or https, a host and perhaps a port."
          name="origin"
          inputMode="url"
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          value={address}
          readOnly={busy}
          onChange={(e) => {
            // A link made for another address must not stay beside this one.
            setAddress(e.currentTarget.value);
            setMade(null);
            setError(null);
          }}
          error={wrong}
          aria-required
        />
        <p>
          {destination ? (
            <>
              It will open <strong className="settings-url">{destination}</strong>
            </>
          ) : (
            "Enter an address to see what the bookmarklet will open."
          )}
        </p>
        {onlyThisComputer(address) && (
          <p className="bookmarklet-warning">
            <strong>Only this computer can use this address.</strong> A browser on another device would look for {host} on
            that device. To use the bookmarklet elsewhere, enter the name or IP address this server has on your network.
          </p>
        )}
        <div className="form-actions">
          <button type="submit" className="primary" disabled={busy} aria-busy={busy || undefined}>
            Make bookmarklet
          </button>
        </div>
      </form>
      {made && (
        <>
          <h3 ref={result} tabIndex={-1}>
            Install the bookmarklet
          </h3>
          <Install made={made} />
        </>
      )}
    </>
  );
}

function Install({ made }: { made: BookmarkletOut }) {
  const [said, setSaid] = useState("");
  const field = useRef<HTMLTextAreaElement>(null);
  // A screen reader skips a message that repeats the last one.
  const say = (text: string) => setSaid((last) => (last === text ? `${text}\u00a0` : text));

  // React refuses a javascript: address as a prop, since one is normally an
  // injection. This one is the server's own, made to be dragged.
  const link = useCallback(
    (element: HTMLAnchorElement | null) => element?.setAttribute("href", made.link),
    [made.link],
  );

  // Not run here: the page's Content Security Policy would refuse it, and it
  // has nothing to read on this page.
  const pressed = (event: MouseEvent) => {
    event.preventDefault();
    say("Drag it to the bookmarks bar. It works on a 1001tracklists page, not here.");
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(made.link);
      say("Copied.");
    } catch {
      // Over plain HTTP there is no clipboard API: copy what the field shows.
      field.current?.select();
      say(document.execCommand?.("copy") ? "Copied." : "It could not be copied. The link is selected: copy it from there.");
    }
  };

  return (
    <>
      <p>
        <a ref={link} className="bookmarklet-link" onClick={pressed}>
          Send to Boardtape
        </a>
      </p>
      <p>
        It opens <span className="settings-url">{made.opens}</span>
      </p>
      <ul className="bookmarklet-steps">
        <li>
          <strong>Chrome and Edge:</strong> show the bookmarks bar with Ctrl+Shift+B, or Command+Shift+B on a Mac, then
          drag <em>Send to Boardtape</em> onto it.
        </li>
        <li>
          <strong>Firefox:</strong> show the bookmarks toolbar with Ctrl+Shift+B, or Command+Shift+B on a Mac, then drag{" "}
          <em>Send to Boardtape</em> onto it.
        </li>
        <li>
          <strong>Safari:</strong> choose View, Show Favourites Bar, then drag <em>Send to Boardtape</em> onto it.
        </li>
        <li>
          <strong>Without dragging:</strong> copy the link below, bookmark any page, then edit that bookmark and put the
          link in place of its address.
        </li>
      </ul>
      <p>To use it, open a tracklist on 1001tracklists.com and click the bookmark.</p>
      <div className="form bookmarklet-form">
        <Field label="The bookmarklet's link">
          {(control) => <textarea {...control} ref={field} readOnly rows={3} value={made.link} spellCheck={false} />}
        </Field>
        <div className="form-actions">
          <button type="button" onClick={() => void copy()}>
            Copy link
          </button>
        </div>
      </div>
      <p className="settings-said" role="status">
        {said}
      </p>
    </>
  );
}
