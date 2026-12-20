// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A tiny selector-keyed fake DOM: enough for the extractor, no dependencies.

export function el({ text = "", attrs = {}, classes = [], children = {} } = {}) {
  const classList = Object.assign([...classes], { contains: (c) => classes.includes(c) });
  return {
    textContent: text,
    classList,
    getAttribute: (name) => (name in attrs ? attrs[name] : null),
    querySelector: (sel) => {
      const v = children[sel];
      return Array.isArray(v) ? (v[0] ?? null) : (v ?? null);
    },
    querySelectorAll: (sel) => (children[sel] === undefined ? [] : [].concat(children[sel])),
  };
}

export function row(sel, { number, name, cue = "", label, isWith = false }) {
  const children = {
    [sel.number]: el({ text: number }),
    [sel.name]: el({ attrs: { content: name } }),
    [sel.cue]: el({ text: cue }),
  };
  if (label) children[sel.label] = el({ text: label });
  return el({ classes: isWith ? ["tlpItem", "con"] : ["tlpItem"], children });
}

export function tracklistPage(sel, { videoIds = ["SyntheticB2"] } = {}) {
  const rows = [
    row(sel, { number: "01", name: "Synthetic Artist 01 - Opening Theme" }),
    row(sel, { number: "02", name: "Synthetic Artist 02 - Warehouse Tool", cue: "4:30" }),
    row(sel, { number: "w/", name: "Synthetic Artist 03 - Acapella One", isWith: true }),
    row(sel, { number: "03", name: "Synthetic Artist 04 - Rolling Bass", cue: "1:02:33", label: "SYNTH" }),
  ];
  return el({
    children: {
      [sel.row]: rows,
      [sel.setTitle]: el({ attrs: { content: "DJ Placeholder @ Synthetic Hall" } }),
      [sel.dj]: el({ attrs: { content: "DJ Placeholder" } }),
      [sel.ldJson]: el({
        text: JSON.stringify(videoIds.length ? { video: { embedUrl: `https://www.youtube.com/embed/${videoIds[0]}` } } : {}),
      }),
      [sel.links]: videoIds.slice(1).map((id) => el({ attrs: { href: `https://youtu.be/${id}` } })),
    },
  });
}

export const LOCATION = {
  hostname: "www.1001tracklists.com",
  origin: "https://www.1001tracklists.com",
  pathname: "/tracklist/synthetic/synthetic-set.html",
};

export function fakeEnv({ blockPopup = false, clipboard = true, execCommand = false, answers = [] } = {}) {
  const events = [];
  const tab = {
    closed: false,
    location: { href: "about:blank" },
    close() {
      events.push("tab.close");
      this.closed = true;
    },
  };
  const appended = [];
  const document = {
    body: { appendChild: (node) => appended.push(node) },
    createElement: (tag) => ({
      tag, style: {}, setAttribute() {}, select() {}, remove() {},
      click() { events.push(`click:${this.download}`); },
    }),
    execCommand: (cmd) => {
      events.push(`execCommand:${cmd}`);
      return execCommand;
    },
  };
  const window = {
    open: (url, target) => {
      events.push(`open:${url}:${target}`);
      return blockPopup ? null : tab;
    },
    alert: (msg) => events.push(`alert:${msg}`),
    prompt: (msg, value) => {
      events.push(`prompt:${msg}|${value}`);
      return answers.length ? answers.shift() : null;
    },
  };
  const navigator = {
    clipboard: {
      writeText: async (v) => {
        if (!clipboard) throw new Error("denied");
        events.push(`clipboard:${v.length}`);
      },
    },
  };
  return { env: { window, document, navigator, location: LOCATION }, tab, events };
}
