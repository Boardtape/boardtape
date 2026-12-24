// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  // Relative URLs in the build: the server rewrites index.html's references to
  // the request's path prefix as it serves it, and the UI builds every other
  // URL from that prefix (src/lib/prefix.ts). ADR-0023 decision 7.
  base: "./",
  server: {
    // `uv run boardtape serve` in another terminal. The string shorthand would
    // set changeOrigin: true and rewrite Host to the target's; the server then
    // sees a Host that does not match the browser's Origin, and refuses every
    // write as cross-site (CSRFGuard).
    proxy: { "/api": { target: "http://127.0.0.1:8000", changeOrigin: false } },
  },
  build: {
    // Never inline an asset as a data: URL: the Content Security Policy allows
    // images and fonts from the server itself only ('self', ADR-0023 decision 11).
    assetsInlineLimit: 0,
    // Deliberate: the maps (~1 MB) ship in the wheel and image so the served UI
    // maps back to its source, in the spirit of the AGPL's corresponding source.
    sourcemap: true,
    // The licence notices of every bundled dependency (React's MIT notice, ...),
    // served at /licenses.md next to the bundle. check-dist.py (wheel) and
    // smoke-test.sh (image) fail without it.
    license: { fileName: "licenses.md" },
  },
  // Pure modules are tested in Node. A test that renders has
  // "// @vitest-environment jsdom" in its header, under the SPDX lines.
  test: { environment: "node", include: ["src/**/*.test.{ts,tsx}"] },
});
