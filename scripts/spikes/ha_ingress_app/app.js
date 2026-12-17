// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Spike #19: the test page's script. Classic, in <head>, so its first lines run
// before the body is parsed, as web/public/cut-opener.js does in the real UI.
// It never displays a secret: tokens in Home Assistant's storage are reported
// as present or absent, cookies by name only.

"use strict";

const SCRIPT = document.currentScript;
const PREFIX = SCRIPT.dataset.prefix || "";
const SLUG_PART = "boardtape_ingress_spike";
const T0 = performance.now();

// What the opener situation is before anything else runs.
const EARLY = (() => {
  const out = { framed: window.top !== window };
  out.own_opener = window.opener !== null;
  try {
    out.top_opener = window.top.opener !== null;
    out.top_readable = true;
  } catch (err) {
    out.top_readable = false;
    out.top_error = String(err);
  }
  return out;
})();

function show(id, value) {
  const el = document.getElementById(id);
  el.textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

function safe(fn) {
  try {
    return fn();
  } catch (err) {
    return `throws ${err.name}: ${err.message}`;
  }
}

// FNV-1a over the payload's characters, to check it arrived intact.
function fnv1a(text) {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, "0");
}

// The launcher sends #tracklist=v1.<length>.<fnv1a>.<data>.
function checkPayload(hash) {
  const m = /^#tracklist=v1\.(\d+)\.([0-9a-f]{8})\.(.*)$/s.exec(hash);
  if (!m) return { kind: hash ? "other fragment" : "none", length: hash.length };
  const [, len, sum, data] = m;
  return {
    kind: "tracklist",
    declared_length: Number(len),
    received_length: data.length,
    intact: Number(len) === data.length && fnv1a(data) === sum,
  };
}

function handoff() {
  const result = { early: EARLY };
  result.own = { href_length: location.href.length, hash: checkPayload(location.hash) };
  const top = safe(() => ({
    pathname: window.top.location.pathname,
    search: window.top.location.search,
    hash: checkPayload(window.top.location.hash),
  }));
  result.top = top;
  if (typeof top === "object" && top.hash.kind === "tracklist") {
    // Clear it from the top-level address and history, as ING-6 requires.
    result.clear = safe(() => {
      const loc = window.top.location;
      window.top.history.replaceState(window.top.history.state, "", loc.pathname + loc.search);
      return { cleared: window.top.location.hash === "", top_href_after: loc.pathname };
    });
  }
  show("handoff", result);
}

function themeInfo() {
  return safe(() => {
    const doc = window.top.document;
    const style = getComputedStyle(doc.documentElement);
    const ha = doc.querySelector("home-assistant");
    const hass = ha && ha.hass;
    return {
      dark_mode: hass ? hass.themes && hass.themes.darkMode : "no hass object",
      theme: hass ? hass.themes && hass.themes.theme : null,
      primary_color: style.getPropertyValue("--primary-color").trim(),
      primary_background: style.getPropertyValue("--primary-background-color").trim(),
      primary_text: style.getPropertyValue("--primary-text-color").trim(),
      prefers_dark: matchMedia("(prefers-color-scheme: dark)").matches,
      user_is_admin: hass && hass.user ? hass.user.is_admin : null,
    };
  });
}

function environment() {
  const env = {
    href_path: location.pathname,
    prefix_from_server: PREFIX,
    variant: SCRIPT.dataset.variant,
    framed: window.top !== window,
    same_origin_as_top: safe(() => window.top.location.origin === location.origin),
    top_origin: safe(() => window.top.location.origin),
    referrer: document.referrer,
    cookie_names_here: document.cookie
      .split(";")
      .map((c) => c.split("=")[0].trim())
      .filter(Boolean),
    cookie_names_at_top: safe(() =>
      window.top.document.cookie
        .split(";")
        .map((c) => c.split("=")[0].trim())
        .filter(Boolean),
    ),
    // Presence only: never the value.
    ha_tokens_readable: safe(() => window.top.localStorage.getItem("hassTokens") !== null),
    secure_context: window.isSecureContext,
    user_agent: navigator.userAgent,
    viewport: `${innerWidth}x${innerHeight}`,
    theme: themeInfo(),
  };
  show("env", env);
}

let source = null;
function startStream(interval) {
  if (source) source.close();
  const opened = performance.now();
  const arrivals = [];
  let errors = 0;
  source = new EventSource(`${PREFIX}/events?interval=${interval}`);
  const render = () => {
    if (!arrivals.length) {
      show("sse", { state: source.readyState, errors, events: 0 });
      return;
    }
    const first = arrivals[0];
    // Lag: how much later than the server's spacing each event arrived. The
    // clocks of the VM and this machine differ, so only differences are used.
    const lags = arrivals.map((a) => a.at - first.at - (a.t - first.t));
    const gaps = arrivals.slice(1).map((a, i) => a.at - arrivals[i].at);
    show("sse", {
      state: ["connecting", "open", "closed"][source.readyState],
      errors,
      events: arrivals.length,
      last_seq: arrivals[arrivals.length - 1].seq,
      first_event_after_ms: Math.round(first.at - opened),
      max_lag_ms: Math.round(Math.max(...lags)),
      min_gap_ms: gaps.length ? Math.round(Math.min(...gaps)) : null,
      max_gap_ms: gaps.length ? Math.round(Math.max(...gaps)) : null,
      seconds_open: Math.round((performance.now() - opened) / 1000),
    });
  };
  source.addEventListener("tick", (ev) => {
    const data = JSON.parse(ev.data);
    arrivals.push({ seq: data.seq, t: data.t, at: performance.now() });
    render();
  });
  source.onerror = () => {
    errors += 1;
    render();
  };
  render();
}

async function request(label, url, init) {
  const res = await fetch(url, init);
  const text = await res.text();
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    body = text.slice(0, 500);
  }
  return { label, status: res.status, url: res.url.replace(location.origin, ""), body };
}

function frameCheck(variant) {
  return new Promise((resolve) => {
    const frame = document.createElement("iframe");
    frame.className = "check";
    const done = (result) => {
      window.removeEventListener("message", onMessage);
      frame.remove();
      resolve({ variant, ...result });
    };
    const onMessage = (ev) => {
      if (ev.source === frame.contentWindow && ev.data && ev.data.type === "spike-frame") {
        done({ loaded: true });
      }
    };
    window.addEventListener("message", onMessage);
    setTimeout(() => done({ loaded: false }), 4000);
    frame.src = `${PREFIX}/frame-check?headers=${variant}`;
    document.body.appendChild(frame);
  });
}

function followRedirect(to) {
  return new Promise((resolve) => {
    const frame = document.createElement("iframe");
    frame.className = "check";
    frame.onload = () => {
      resolve({ to, landed_at: safe(() => frame.contentWindow.location.pathname) });
      frame.remove();
    };
    frame.src = `${PREFIX}/redirect?to=${to}`;
    document.body.appendChild(frame);
  });
}

function haPanelBase() {
  return safe(() => {
    const parts = window.top.location.pathname.split("/");
    const i = parts.findIndex((p) => p.includes(SLUG_PART));
    return i < 0 ? null : parts.slice(0, i + 1).join("/");
  });
}

function wire() {
  show("initial", JSON.parse(document.getElementById("initial-data").textContent));
  handoff();
  environment();
  const out = (v) => show("out", v);
  document.getElementById("sse-start").onclick = () => startStream(1);
  document.getElementById("sse-slow").onclick = () => startStream(45);
  document.getElementById("sse-stop").onclick = () => {
    if (source) source.close();
    show("sse", "stopped");
  };
  document.getElementById("post").onclick = async () =>
    out(
      await request("POST", `${PREFIX}/probe`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ synthetic: "payload" }),
      }),
    );
  document.getElementById("get").onclick = async () =>
    out(await request("GET", `${PREFIX}/probe?q=1&space=a%20b`));
  document.getElementById("cookie").onclick = async () => {
    const set = await request("cookie", `${PREFIX}/cookie`);
    const back = await request("probe", `${PREFIX}/probe`);
    const deeper = await request("probe", `${PREFIX}/screen/deeper/probe-path`);
    const cookieHeader = (r) =>
      (typeof r.body === "object" ? r.body.headers : []).filter(([n]) => n.toLowerCase() === "cookie");
    out({
      set: set.body.set,
      sent_back_to_probe: cookieHeader(back),
      document_cookie_here: document.cookie.split(";").map((c) => c.split("=")[0].trim()),
      document_cookie_at_top: safe(() =>
        window.top.document.cookie.split(";").map((c) => c.split("=")[0].trim()),
      ),
      deeper_status: deeper.status,
    });
  };
  document.getElementById("redirects").onclick = async () =>
    out(await Promise.all(["relative", "root", "prefixed"].map(followRedirect)));
  document.getElementById("frames").onclick = async () =>
    out(await Promise.all(["self", "sameorigin", "boardtape", "none"].map(frameCheck)));
  document.getElementById("cut").onclick = () =>
    out(
      safe(() => {
        window.top.opener = null;
        return { top_opener_after: window.top.opener };
      }),
    );
  document.getElementById("push").onclick = () => {
    history.pushState(null, "", `${PREFIX}/screen/c`);
    const base = haPanelBase();
    if (typeof base === "string") {
      window.parent.postMessage(
        { type: "home-assistant/navigate", path: `${base}/screen/c`, options: { replace: false } },
        "*",
      );
    }
    out({ iframe_path: location.pathname, asked_home_assistant_for: `${base}/screen/c` });
  };
  document.getElementById("props").onclick = () => {
    window.addEventListener("message", (ev) => {
      if (ev.data && ev.data.type === "home-assistant/properties") {
        out({ properties: { narrow: ev.data.narrow, route: ev.data.route } });
      }
    });
    window.parent.postMessage({ type: "home-assistant/subscribe-properties" }, "*");
    out("subscribed; waiting for home-assistant/properties");
  };
  document.body.dataset.readyAfterMs = String(Math.round(performance.now() - T0));
}

document.addEventListener("DOMContentLoaded", wire);
