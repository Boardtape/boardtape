// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// Prototype step engine for the UX redesign spike. Not product code.
// Nothing here talks to a server: every check is simulated, and the
// "Prototype options" panel chooses how each one turns out.
(() => {
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];

  // Color scheme
  const schemeSel = $("#proto-scheme");
  if (schemeSel) {
    const saved = sessionStorage.getItem("proto-scheme") || "auto";
    schemeSel.value = saved;
    const apply = (v) => {
      if (v === "auto") document.documentElement.removeAttribute("data-scheme");
      else document.documentElement.dataset.scheme = v;
      sessionStorage.setItem("proto-scheme", v);
    };
    apply(saved);
    schemeSel.addEventListener("change", () => apply(schemeSel.value));
  }

  const flowTitle = document.title;
  const sections = $$("[data-step]");
  const listed = () => sections.filter((s) => s.dataset.list !== undefined && !s.dataset.off);
  const stepsNav = $(".steps");
  let current = null;

  function renderList() {
    if (!stepsNav) return;
    const items = listed();
    // A sub-step (data-as) counts as the listed step it belongs to.
    const shown = current && current.dataset.as ? document.getElementById(current.dataset.as) : current;
    const idx = items.indexOf(shown);
    const ol = $("ol", stepsNav);
    ol.textContent = "";
    items.forEach((s, i) => {
      const li = document.createElement("li");
      const done = s.dataset.done !== undefined;
      if (done) li.className = "done";
      if (s === shown) li.setAttribute("aria-current", "step");
      const mark = document.createElement("span");
      mark.className = "mark";
      mark.setAttribute("aria-hidden", "true");
      const text = document.createElement("span");
      text.className = "text";
      text.textContent = s.dataset.list;
      const state = document.createElement("span");
      state.className = "vh";
      state.textContent = done ? " (done)" : s === shown ? " (current step)" : "";
      text.append(state);
      if (done && s.dataset.recap) {
        const r = document.createElement("span");
        r.className = "recap";
        r.textContent = s.dataset.recap;
        text.append(r);
      }
      li.append(mark, text);
      ol.append(li);
    });
    const now = $(".now", stepsNav);
    if (now) {
      now.textContent = idx >= 0 ? `Step ${idx + 1} of ${items.length}: ${shown.dataset.list}` : "";
      now.hidden = idx < 0;
    }
    stepsNav.hidden = !!current && current.dataset.nolist !== undefined;
  }

  function go(id, { push = true, focus = true } = {}) {
    const next = document.getElementById(id);
    if (!next) return;
    sections.forEach((s) => (s.hidden = s !== next));
    current = next;
    renderList();
    const h = $("h1", next);
    if (h) {
      const t = h.textContent.trim();
      document.title = t === flowTitle ? flowTitle : `${t} | ${flowTitle}`;
      if (focus) { h.setAttribute("tabindex", "-1"); h.focus({ preventScroll: true }); }
    }
    window.scrollTo({ top: 0 });
    if (push) history.pushState({ step: id }, "", `#/${id}`);
    next.dispatchEvent(new CustomEvent("step:enter"));
  }

  function done(id, recap) {
    const s = document.getElementById(id);
    if (!s) return;
    s.dataset.done = "";
    if (recap) s.dataset.recap = recap;
    renderList();
  }

  // A simulated check: the button is busy, a status line says so, then fn runs.
  function check(button, statusEl, busyText, ms, fn) {
    if (button.getAttribute("aria-disabled") === "true") return;
    button.setAttribute("aria-disabled", "true");
    say(statusEl, "busy", busyText);
    setTimeout(() => { button.removeAttribute("aria-disabled"); fn(); }, ms);
  }

  // Write a check result. kind: ok | fail | warn | busy. html is trusted, authored text.
  function say(el, kind, html) {
    el.className = `result ${kind}`;
    el.innerHTML = html.startsWith("<") ? html : `<p>${html}</p>`;
    el.hidden = false;
  }

  const scenario = (name) => {
    const el = $(`input[name="${name}"]:checked`);
    return el ? el.value : undefined;
  };

  // Show a field's error, or clear it. Returns true when there is an error.
  function fieldError(input, message) {
    const err = document.getElementById(`${input.id}-error`);
    if (message) {
      input.setAttribute("aria-invalid", "true");
      if (err) { err.textContent = message; err.hidden = false; }
      return true;
    }
    input.removeAttribute("aria-invalid");
    if (err) { err.textContent = ""; err.hidden = true; }
    return false;
  }
  document.addEventListener("input", (e) => {
    if (e.target.matches("[aria-invalid='true']")) fieldError(e.target, "");
  });

  // Run a recording's steps one after another. states: per step, the text when done.
  function runSteps(list, texts, { failAt = -1, failText = "", ms = 1100 } = {}) {
    const items = $$("li", list);
    items.forEach((li) => { li.className = ""; $(".state", li).textContent = "Waiting"; });
    return new Promise((resolve) => {
      let i = 0;
      const tick = () => {
        if (i > 0) { items[i - 1].className = "done"; $(".state", items[i - 1]).textContent = texts[i - 1]; }
        if (i === failAt) { items[i].className = "failed"; $(".state", items[i]).textContent = failText; resolve(false); return; }
        if (i >= items.length) { resolve(true); return; }
        items[i].className = "doing"; $(".state", items[i]).textContent = "Now";
        i += 1;
        setTimeout(tick, ms);
      };
      tick();
    });
  }

  document.addEventListener("click", (e) => {
    const t = e.target.closest("[data-go]");
    if (t) { e.preventDefault(); go(t.dataset.go); }
    const b = e.target.closest("[data-back]");
    if (b) { e.preventDefault(); history.back(); }
  });
  window.addEventListener("popstate", (e) => {
    const id = (e.state && e.state.step) || (location.hash || "").replace(/^#\/?/, "") || (sections[0] && sections[0].id);
    if (id) go(id, { push: false });
  });

  // The mark, drawn inline so that it takes the text color in both schemes.
  const MARK = [[0,0,12,1],[0,1,14,1],[0,2,15,2],[0,4,5,2],[11,4,5,2],[0,7,5,1],[10,7,5,1],[0,8,14,1],[0,9,2,1],[12,9,2,1],[0,10,14,1],[0,11,15,1],[0,12,5,1],[11,12,5,1],[0,14,5,2],[11,14,5,2],[0,16,16,1],[0,17,15,1],[0,18,3,1],[6,18,2,1],[11,18,3,1],[0,19,13,1]];
  $$(".wordmark").forEach((w) => {
    const svg = `<svg viewBox="0 0 16 20" aria-hidden="true" shape-rendering="crispEdges">${MARK.map(([x, y, wd, h]) => `<rect x="${x}" y="${y}" width="${wd}" height="${h}"/>`).join("")}</svg>`;
    w.insertAdjacentHTML("afterbegin", svg);
  });

  window.Proto = { $, $$, go, done, check, say, scenario, fieldError, runSteps, renderList };

  if (sections.length) {
    history.scrollRestoration = "manual";
    const asked = (location.hash || "").replace(/^#\/?/, "");
    const first = sections.some((x) => x.id === asked) ? asked : sections[0].id;
    history.replaceState({ step: first }, "", `#/${first}`);
    go(first, { push: false, focus: false });
  }
})();
