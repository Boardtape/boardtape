// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A stand-in yt-dlp for the default YouTube source (S2, SRC-8, SRC-9): a
// package index on 127.0.0.1 (stand_in_ytdlp_index.py, run with the server's
// own Python) that offers it to *Update yt-dlp now*. The instance is pointed
// there with development.package_index. Once a test has pressed the button,
// the YouTube source downloads with the stand-in, which writes real audio with
// ffmpeg and never touches the network. Pass it as the instance's `prepare`:
// test.use({ instanceOptions: { prepare: serveStandInYtDlp } }).

import { spawn } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { serverPython, type Prepared } from "./instance";

const SCRIPT = join(dirname(fileURLToPath(import.meta.url)), "stand_in_ytdlp_index.py");
const READY_LINE = /^Package index: (http:\/\/127\.0\.0\.1:\d+\/simple\/)$/m;
const START_TIMEOUT_MS = 15_000;

// The stand-in's version and its synthetic recording (stand_in_ytdlp_index.py).
export const STAND_IN_YTDLP = {
  version: "2099.1.1",
  url: "https://www.youtube.com/watch?v=BTsynth0002",
  title: "Synthetic Artist - Sunrise Set",
  uploader: "Synthetic Channel",
  duration: "0:12",
  date: "2026-04-04",
};

export async function serveStandInYtDlp(): Promise<Prepared> {
  const child = spawn(serverPython(), ["-I", SCRIPT], { stdio: ["ignore", "pipe", "pipe"] });
  let output = "";
  const url = await new Promise<string>((ready, failed) => {
    const timer = setTimeout(() => failed(new Error(`the package index did not start:\n${output}`)), START_TIMEOUT_MS);
    const read = (chunk: Buffer) => {
      output += chunk.toString("utf8");
      const found = READY_LINE.exec(output);
      if (found) {
        clearTimeout(timer);
        ready(found[1]);
      }
    };
    child.stdout.on("data", read);
    child.stderr.on("data", read);
    child.once("exit", (code) => {
      clearTimeout(timer);
      failed(new Error(`the package index exited (${code}):\n${output}`));
    });
  });
  return {
    env: { BOARDTAPE__DEVELOPMENT__PACKAGE_INDEX: url },
    stop: async () => {
      if (child.exitCode !== null || child.signalCode !== null) return;
      const exited = new Promise((done) => child.once("exit", done));
      child.kill("SIGTERM");
      await exited;
    },
  };
}
