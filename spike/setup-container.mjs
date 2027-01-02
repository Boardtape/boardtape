// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// node setup-container.mjs <container> <url> <state.json>: first administrator and library.
import { execFileSync, spawnSync } from "node:child_process";
import { writeFileSync } from "node:fs";
import { randomBytes } from "node:crypto";
const [container, url, state] = process.argv.slice(2);
const logs = spawnSync("docker", ["logs", container], { encoding: "utf8" });
const token = /^Boardtape setup token: (\S+)$/m.exec(logs.stdout + logs.stderr)[1];
const who = { username: "synthetic-admin", password: randomBytes(18).toString("base64url") };
let cookie = "";
const call = async (path, body) => {
  const r = await fetch(url + path, { method: "POST", headers: { "content-type": "application/json", cookie, origin: url }, body: JSON.stringify(body) });
  cookie = r.headers.get("set-cookie")?.split(";")[0] ?? cookie; const t = await r.text();
  if (!r.ok) throw new Error(`${path} ${r.status} ${t}`); return t ? JSON.parse(t) : null;
};
await call("/api/v1/setup", { token, ...who });
const storage = await call("/api/v1/plugins/instances", { kind: "storage", plugin: "local", name: "Synthetic Library", config: { root: "/library" } });
const library = await call("/api/v1/libraries", { name: "Synthetic Library", storage_instance_id: storage.id });
writeFileSync(state, JSON.stringify({ url, library: library.id, cookie, share: "/share", who, container }), { mode: 0o600 });
