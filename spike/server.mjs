// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// node server.mjs <state.json> <share>: a real `boardtape serve` with a library and an
// import root, set up with a synthetic administrator, until it is stopped.
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { randomBytes } from "node:crypto";
const [state, share] = process.argv.slice(2);
const repo = new URL("..", import.meta.url).pathname;
const old = existsSync(state) ? JSON.parse(readFileSync(state)) : null; // start again on the same data
const data = old?.data ?? mkdtempSync(join(tmpdir(), "boardtape-trial-"));
const port = old ? new URL(old.url).port : "0";
const env = Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.startsWith("BOARDTAPE_")));
const child = spawn(join(repo, ".venv/bin/boardtape"), ["serve", "--host", "127.0.0.1", "--port", port], {
  cwd: data, stdio: ["ignore", "pipe", "pipe"],
  env: { ...env, BOARDTAPE__DATA_DIR: data, PYTHONUNBUFFERED: "1", BOARDTAPE__IMPORTS__ROOTS: JSON.stringify([share]) },
});
let out = "";
const url = await new Promise((ok, no) => {
  const read = (b) => { out += b; const m = /Uvicorn running on (http:\S+)/.exec(out); if (m) ok(m[1]); };
  child.stdout.on("data", read); child.stderr.on("data", read); child.on("exit", () => no(new Error(out)));
});
if (old) writeFileSync(state, JSON.stringify({ ...old, pid: child.pid }));
else {
const token = /^Boardtape setup token: (\S+)$/m.exec(out)[1];
const who = { username: "synthetic-admin", password: randomBytes(18).toString("base64url") };
let cookie = "";
const call = async (method, path, body) => {
  const r = await fetch(url + path, { method, headers: { "content-type": "application/json", cookie, origin: url }, body: body && JSON.stringify(body) });
  cookie = r.headers.get("set-cookie")?.split(";")[0] ?? cookie;
  const text = await r.text();
  if (!r.ok) throw new Error(`${method} ${path} ${r.status} ${text}`);
  return text ? JSON.parse(text) : null;
};
await call("POST", "/api/v1/setup", { token, ...who });
mkdirSync(join(data, "library"));
const storage = await call("POST", "/api/v1/plugins/instances", { kind: "storage", plugin: "local", name: "Synthetic Library", config: { root: join(data, "library") } });
const library = await call("POST", "/api/v1/libraries", { name: "Synthetic Library", storage_instance_id: storage.id });
writeFileSync(state, JSON.stringify({ url, data, pid: child.pid, library: library.id, cookie, share, who }), { mode: 0o600 });
}
console.log("ready", url, "pid", child.pid);
process.on("SIGTERM", () => child.kill("SIGTERM"));
child.on("exit", (c) => { console.log(out.slice(-3000)); process.exit(c ?? 0); });
