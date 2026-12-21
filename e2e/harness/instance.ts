// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// One place that starts a fresh Boardtape: `boardtape serve` on a free port
// of 127.0.0.1, with its own temporary data directory (and so its own SQLite
// database), serving the built UI. Nothing it inherits from the environment
// configures it: every BOARDTAPE_ variable is dropped, and it runs in its data
// directory, so a developer's config.yaml or database is never read.
//
// What it needs, from the repository root:
// - the server installed in .venv (`uv sync`), or BOARDTAPE_E2E_SERVER naming
//   the `boardtape` executable to run;
// - the UI built in web/dist (`pnpm --dir web build`), or BOARDTAPE_E2E_WEB_DIST
//   naming another build. A missing build is an error, never the placeholder.

import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const REPOSITORY = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");

// The line `serve` writes to stderr before setup (boardtape.auth.setup's
// TOKEN_LINE_PREFIX, work package 2.3).
export const SETUP_TOKEN_LINE = /^Boardtape setup token: ([A-Za-z0-9_-]+)$/m;
// uvicorn's line once it listens; with --port 0 it is the only place the port is.
const LISTENING_LINE = /Uvicorn running on (http:\/\/127\.0\.0\.1:\d+)/;

const START_TIMEOUT_MS = 30_000;
// cli.serve's GRACEFUL_SHUTDOWN_TIMEOUT is 10 s; a little more before a kill.
const STOP_TIMEOUT_MS = 15_000;

export interface InstanceOptions {
  // More settings, as BOARDTAPE__... environment variables, for a test that
  // needs them. They are applied after the harness's own, so they can replace
  // them.
  env?: Record<string, string>;
  // Called with the data directory before the server first starts, to put
  // there what it should find, such as a plugin in its install directory
  // (harness/stand-in-source.ts). It may start something the server uses, and
  // return the settings that name it and how to stop it
  // (harness/stand-in-ytdlp.ts).
  prepare?: (dataDir: string) => Promise<void | Prepared>;
}

// What a `prepare` started: more settings, after `env`, and its stop, which
// runs once the server has stopped.
export interface Prepared {
  env?: Record<string, string>;
  stop?: () => Promise<void>;
}

export interface Instance {
  // Where it listens: http://127.0.0.1:<port>. A loopback host, so the setup
  // routes answer (SETUP-3).
  url: string;
  // The setup token from `serve`'s log, or null when it printed none.
  setupToken: string | null;
  dataDir: string;
  // Everything `serve` wrote to stdout and stderr so far, over every start.
  log(): string;
  // Stop it as an operator would (SIGTERM, which shuts down cleanly) and start
  // it again on the same address and data directory, with the same settings:
  // what it keeps across a restart is what a person would see after one.
  restart(): Promise<void>;
  // Stop it (SIGTERM, then SIGKILL) and remove its data directory.
  stop(): Promise<void>;
}

// The Python the server runs with, beside its `boardtape` executable.
export function serverPython(): string {
  return join(dirname(serverCommand()), "python");
}

function serverCommand(): string {
  const command = process.env.BOARDTAPE_E2E_SERVER ?? join(REPOSITORY, ".venv", "bin", "boardtape");
  if (!existsSync(command)) {
    throw new Error(`${command} does not exist: run \`uv sync\` at the repository root, or set BOARDTAPE_E2E_SERVER.`);
  }
  return command;
}

function webDist(): string {
  const dist = resolve(process.env.BOARDTAPE_E2E_WEB_DIST ?? join(REPOSITORY, "web", "dist"));
  if (!existsSync(join(dist, "index.html"))) {
    throw new Error(`${dist} has no index.html: run \`pnpm --dir web build\`, or set BOARDTAPE_E2E_WEB_DIST.`);
  }
  return dist;
}

// The environment without anything that would configure Boardtape.
function cleanEnvironment(): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const [name, value] of Object.entries(process.env)) {
    if (!name.startsWith("BOARDTAPE_")) env[name] = value;
  }
  return env;
}

function exited(child: ChildProcess): Promise<void> {
  if (child.exitCode !== null || child.signalCode !== null) return Promise.resolve();
  return new Promise((done) => child.once("exit", () => done()));
}

interface Running {
  child: ChildProcess;
  url: string;
}

// `serve` on `port` (0 for any free one) in `dataDir`, until it listens.
// Everything it writes is passed to `write`.
async function launch(
  dataDir: string,
  port: number,
  options: InstanceOptions,
  write: (text: string) => void,
): Promise<Running> {
  const command = serverCommand();
  const dist = webDist();
  const child = spawn(command, ["serve", "--host", "127.0.0.1", "--port", String(port)], {
    cwd: dataDir,
    env: {
      ...cleanEnvironment(),
      BOARDTAPE__DATA_DIR: dataDir,
      BOARDTAPE__WEB__DIST: dist,
      PYTHONUNBUFFERED: "1",
      ...options.env,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  const url = await new Promise<string>((ready, failed) => {
    const timer = setTimeout(
      () => failed(new Error(`boardtape serve did not start within ${START_TIMEOUT_MS} ms:\n${output}`)),
      START_TIMEOUT_MS,
    );
    const read = (chunk: Buffer) => {
      const text = chunk.toString("utf8");
      output += text;
      write(text);
      const listening = LISTENING_LINE.exec(output);
      if (listening) {
        clearTimeout(timer);
        ready(listening[1]);
      }
    };
    child.stdout!.on("data", read);
    child.stderr!.on("data", read);
    child.once("error", (error) => {
      clearTimeout(timer);
      failed(error);
    });
    child.once("exit", (code, signal) => {
      clearTimeout(timer);
      failed(new Error(`boardtape serve exited (${signal ?? code}) before it listened:\n${output}`));
    });
  }).catch(async (error: unknown) => {
    await halt(child);
    throw error;
  });
  return { child, url };
}

// SIGTERM, then SIGKILL if it has not stopped in time.
async function halt(child: ChildProcess): Promise<void> {
  if (child.exitCode !== null || child.signalCode !== null) return;
  child.kill("SIGTERM");
  const timer = setTimeout(() => child.kill("SIGKILL"), STOP_TIMEOUT_MS);
  await exited(child);
  clearTimeout(timer);
}

export async function startInstance(options: InstanceOptions = {}): Promise<Instance> {
  const dataDir = await mkdtemp(join(tmpdir(), "boardtape-e2e-"));
  let output = "";
  const log = () => output;
  const write = (text: string) => {
    output += text;
  };

  let running: Running;
  let prepared: Prepared = {};
  let launched: InstanceOptions = options;
  try {
    prepared = (await options.prepare?.(dataDir)) ?? {};
    launched = { ...options, env: { ...options.env, ...prepared.env } };
    running = await launch(dataDir, 0, launched, write);
  } catch (error) {
    await prepared.stop?.();
    await rm(dataDir, { recursive: true, force: true });
    throw error;
  }
  const url = running.url;
  const port = Number(new URL(url).port);

  const restart = async () => {
    await halt(running.child);
    write("\n--- restarted by the test ---\n");
    running = await launch(dataDir, port, launched, write);
  };
  const stop = async () => {
    await halt(running.child);
    await prepared.stop?.();
    await rm(dataDir, { recursive: true, force: true });
  };

  // The token is printed before uvicorn starts, so it is in the log by now.
  const token = SETUP_TOKEN_LINE.exec(output);
  return { url, setupToken: token ? token[1] : null, dataDir, log, restart, stop };
}
