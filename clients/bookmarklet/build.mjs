// SPDX-FileCopyrightText: 2026 Andrew Egenes
// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

/*
 * Build the installable bookmarklet (dependency-free).
 *
 *   node build.mjs --base https://boardtape.example.net   -> dist/bookmarklet.txt
 *   pnpm build --base http://192.168.1.20:8000             (npm run build -- --base …)
 *
 * --base is required: a bookmarklet silently built for localhost would hand
 * exports to the wrong machine.
 *
 * The sources are ES modules so node --test can import them. The build strips
 * import/export, inlines them into one IIFE, wraps it in void(...) and
 * percent-encodes it behind javascript:. Newlines survive as %0A, so //
 * comments stay safe. The server's bookmarklet generator (Phase 1) bakes in the
 * instance URL the same way.
 *
 * The base URL is parsed with the URL API (http/https origin only: no
 * credentials, path, query or fragment) and substituted for the quoted placeholder string literal
 * as a JSON string, so it can never escape into code or comments.
 */

import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCES = ["extract.js", "handoff.js", "main.js"];
const PLACEHOLDER = '"__BOARDTAPE_BASE__"'; // the string literal, quotes included

export function strip(source) {
  return source
    .replace(/^import[\s\S]*?from\s+"[^"]+";\s*$/gm, "")
    .replace(/^export\s+(?=(var|function|async function|const|let)\b)/gm, "");
}

/**
 * Validate and normalise an instance base URL: an http(s) origin, optionally
 * with one trailing "/", returned without it. The SPA is only served at "/"
 * (absolute /assets, /api), so a path prefix is rejected for now.
 */
export function normalizeBase(base) {
  let u;
  try {
    u = new URL(base);
  } catch {
    throw new Error(`invalid base URL: ${base}`);
  }
  if (
    (u.protocol !== "http:" && u.protocol !== "https:") ||
    u.username || u.password || u.search || u.hash || base.includes("#") || base.includes("?") ||
    !/^([A-Za-z0-9-]+\.)*[A-Za-z0-9-]+$|^\[[0-9A-Fa-f:.]+\]$/.test(u.hostname)
  ) {
    throw new Error(`invalid base URL: ${base} (http(s) origin only)`);
  }
  // Checked on the raw string too: the URL API folds "/." and "\\" into "/".
  if (u.pathname !== "/" || !/^https?:\/\/[^/?#\\\s]+\/?$/i.test(base)) {
    throw new Error(
      `invalid base URL: ${base} (a path prefix isn't supported yet; use the bare origin, e.g. ${u.origin})`,
    );
  }
  return u.origin;
}

export function bundle(base) {
  const normalized = normalizeBase(base);
  const body = SOURCES.map((name) => strip(readFileSync(join(HERE, "src", name), "utf8"))).join("\n");
  const code = `(function () {\n"use strict";\n${body}\nrun({ window: window, document: document, location: location, navigator: navigator });\n})()`;
  const parts = code.split(PLACEHOLDER);
  if (parts.length !== 2) throw new Error(`expected exactly one ${PLACEHOLDER} literal, found ${parts.length - 1}`);
  return parts.join(JSON.stringify(normalized));
}

// encodeURIComponent leaves !'()* alone; encode them too, as some browsers mangle them.
const encode = (s) =>
  encodeURIComponent(s).replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`);

export function build(base) {
  return "javascript:" + encode(`void(${bundle(base)}\n)`);
}

export const USAGE = "usage: node build.mjs --base <http(s) origin>   (e.g. --base http://192.168.1.20:8000)";

/** Parse CLI arguments; returns the base URL or throws with a message for the user. */
export function parseCli(argv) {
  // `npm run build -- --base …` passes the "--" on with some package managers.
  const args = argv[0] === "--" ? argv.slice(1) : argv;
  const { values } = parseArgs({ args, options: { base: { type: "string" } }, strict: true });
  if (!values.base) throw new Error("--base is required");
  return values.base;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  let base;
  let url;
  try {
    base = parseCli(process.argv.slice(2));
    url = build(base);
  } catch (e) {
    console.error(`build.mjs: ${e.message}\n${USAGE}`);
    process.exit(2);
  }
  mkdirSync(join(HERE, "dist"), { recursive: true });
  writeFileSync(join(HERE, "dist", "bookmarklet.txt"), url + "\n");
  console.log(`wrote dist/bookmarklet.txt (${url.length} chars) for ${normalizeBase(base)}`);
}
