// SPDX-FileCopyrightText: 2026 Andrew Egenes
// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

/*
 * Build the installable bookmarklet (dependency-free).
 *
 *   node build.mjs --base https://boardtape.example.net   -> dist/bookmarklet.txt
 *   pnpm build --base http://192.168.1.20:8000             (npm run build -- --base ...)
 *   node build.mjs --base https://ha.example.net --path /boardtape
 *                                                          for Home Assistant's panel
 *   node build.mjs --template <file>                       for the server's package
 *
 * --base is required for a bookmarklet: one silently built for localhost would
 * hand exports to the wrong machine. --path is Home Assistant's panel path
 * (ADR-0023 decision 22).
 *
 * The sources are ES modules so node --test can import them. The build strips
 * import/export, inlines them into one IIFE, wraps it in void(...) and
 * percent-encodes it behind javascript:. Newlines survive as %0A, so //
 * comments stay safe.
 *
 * --template writes the same link with the placeholder still in it. The server
 * has no Node, so its package holds that file, and its generator
 * (boardtape.bookmarklet) puts the destination in as fill() does here. The two
 * accept and refuse the same addresses: test/addresses.json lists them, and
 * the tests of both read it.
 *
 * The origin and the path are untrusted text that ends up in a javascript:
 * link. Each is held to a short list of characters, none of which can end a
 * string, and the result replaces the quoted placeholder as a JSON string
 * literal, percent-encoded like the rest, so it can never become code.
 */

import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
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

// What an origin looks like before the URL API sees it. That API is lenient: it
// folds "/." and "\\" into "/", drops an empty user name, decodes %61 and trims
// control characters, so what it would only tidy up is refused here.
const ORIGIN = /^https?:\/\/(\[[0-9a-f:.]+\]|[^\s\/?#\\@:%[\]\x00-\x1f\x7f]+)(?::[0-9]{0,5})?\/?$/i;
const HOST = /^(?:[a-z0-9-]+\.)*[a-z0-9-]+$|^\[[0-9a-f:.]+\]$/;
const IPV4 = /^[0-9]+(?:\.[0-9]+){3}$/;

/**
 * Validate and normalise an instance base URL: an http(s) origin, optionally
 * with one trailing "/", returned without it. No credentials, path, query or
 * fragment (PRD-0001 CFG-7); a panel's path is --path's.
 */
export function normalizeBase(base) {
  const refuse = (why) => new Error(`invalid base URL: ${base} (${why})`);
  let u;
  try {
    u = new URL(base);
  } catch {
    throw refuse("not an http(s) origin, such as http://192.168.1.20:8000");
  }
  const written = ORIGIN.exec(base);
  if (!written || !HOST.test(u.hostname)) {
    throw refuse("http(s) origin only: no credentials, path, query or fragment");
  }
  // The URL API reads 192.168.1 as 192.168.0.1: another machine than was meant.
  if (IPV4.test(u.hostname) && written[1] !== u.hostname) {
    throw refuse(`write the address in full; this one means ${u.hostname}`);
  }
  return u.origin;
}

/**
 * Validate a panel's path: one or two segments of letters, digits, "_" and "-"
 * (/boardtape, /app/boardtape). Nothing under /api, so never Home Assistant's
 * Ingress address, which works only from inside Home Assistant (HA-12).
 */
export function normalizePath(path) {
  if (!/^(?:\/[A-Za-z0-9_-]+){1,2}$/.test(path) || /^\/api(?:\/|$)/.test(path)) {
    throw new Error(
      `invalid path: ${path} (one or two parts of letters, digits, "_" and "-", such as /boardtape, and not under /api)`,
    );
  }
  return path;
}

/** The origin and the path together: what the placeholder becomes. */
export function destination(base, path) {
  return normalizeBase(base) + (path === undefined ? "" : normalizePath(path));
}

function code() {
  const body = SOURCES.map((name) => strip(readFileSync(join(HERE, "src", name), "utf8"))).join("\n");
  return `(function () {\n"use strict";\n${body}\nrun({ window: window, document: document, location: location, navigator: navigator });\n})()`;
}

function fill(text, placeholder, literal) {
  const parts = text.split(placeholder);
  if (parts.length !== 2) throw new Error(`expected exactly one ${placeholder}, found ${parts.length - 1}`);
  return parts.join(literal);
}

export function bundle(base, path) {
  return fill(code(), PLACEHOLDER, JSON.stringify(destination(base, path)));
}

// encodeURIComponent leaves !'()* alone; encode them too, as some browsers mangle them.
const encode = (s) =>
  encodeURIComponent(s).replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`);

/** The link with the placeholder still in it, as the server's package holds it. */
export function template() {
  const link = "javascript:" + encode(`void(${code()}\n)`);
  fill(link, encode(PLACEHOLDER), ""); // exactly one, or this throws
  return link;
}

export function build(base, path) {
  return fill(template(), encode(PLACEHOLDER), encode(JSON.stringify(destination(base, path))));
}

export const USAGE = `usage: node build.mjs --base <http(s) origin> [--path </panel path>]
       node build.mjs --template <file>
(e.g. --base http://192.168.1.20:8000, or --base http://homeassistant.local:8123 --path /boardtape)`;

/** Parse CLI arguments: {base, path} or {template}, or throws with a message for the user. */
export function parseCli(argv) {
  // `npm run build -- --base ...` passes the "--" on with some package managers.
  const args = argv[0] === "--" ? argv.slice(1) : argv;
  const options = { base: { type: "string" }, path: { type: "string" }, template: { type: "string" } };
  const { base, path, template: file } = parseArgs({ args, options, strict: true }).values;
  if (file !== undefined) {
    if (!file) throw new Error("--template needs a file name");
    if (base !== undefined || path !== undefined) throw new Error("--template takes no --base or --path");
    return { template: file };
  }
  if (!base) throw new Error("--base is required");
  return { base, path };
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  let args;
  let link;
  try {
    args = parseCli(process.argv.slice(2));
    link = args.template ? template() : build(args.base, args.path);
  } catch (e) {
    console.error(`build.mjs: ${e.message}\n${USAGE}`);
    process.exit(2);
  }
  const file = args.template ? resolve(args.template) : join(HERE, "dist", "bookmarklet.txt");
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, link + "\n");
  console.log(
    args.template
      ? `wrote ${args.template} (${link.length} chars), with its placeholder`
      : `wrote dist/bookmarklet.txt (${link.length} chars) for ${destination(args.base, args.path)}`,
  );
}
