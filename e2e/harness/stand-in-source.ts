// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The stand-in source, for a test that drives the pipeline (S2): the SDK's
// fake source, installed in the server's plugin install directory
// (<data_dir>/plugins, ADR-0015) the way a third-party plugin is, as the
// `fake` source plugin. Its URLs are https://fake.invalid/..., which never
// resolve; its downloads are generated audio files. Pass it as the instance's
// `prepare`: test.use({ instanceOptions: { prepare: installStandInSource } }).

import { copyFile, mkdir, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const MODULE = "boardtape_e2e_source";
const DIST = `${MODULE}-0.dist-info`;
const SOURCE = join(dirname(fileURLToPath(import.meta.url)), "plugins", `${MODULE}.py`);

// The fake source's recordings (boardtape_sdk.testing.FakeSourceConfig's
// defaults), at the addresses it serves.
export const STAND_IN = {
  plugin: "fake",
  closingSet: {
    url: "https://fake.invalid/item/SyntheticC3",
    title: "Synthetic Artist - Closing Set",
    uploader: "Synthetic Channel",
    duration: "0:09",
  },
};

export async function installStandInSource(dataDir: string): Promise<void> {
  const plugins = join(dataDir, "plugins");
  await mkdir(join(plugins, DIST), { recursive: true, mode: 0o700 });
  await copyFile(SOURCE, join(plugins, `${MODULE}.py`));
  await writeFile(
    join(plugins, DIST, "METADATA"),
    `Metadata-Version: 2.1\nName: ${MODULE.replaceAll("_", "-")}\nVersion: 0\n`,
  );
  await writeFile(
    join(plugins, DIST, "entry_points.txt"),
    `[boardtape.sources]\n${STAND_IN.plugin} = ${MODULE}:StandInSource\n`,
  );
}
