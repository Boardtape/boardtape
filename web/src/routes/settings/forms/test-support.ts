// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A plugin the UI has never seen, for the tests of the generated forms: a
// synthetic lamp, with a setting of every shape a plugin's model gives. Its
// schema is as pydantic writes it.

import type { PluginInstanceOut } from "../../../api/schema";
import type { LoadedPlugin } from "./calls";

export function lampPlugin(): LoadedPlugin {
  return {
    kind: "player",
    id: "synthetic_lamp",
    version: "0.1",
    state: "not_configured",
    error: null,
    capabilities: [],
    first_party: false,
    secret_fields: ["key", "backup_key"],
    config_schema: {
      $defs: {
        Tone: { enum: ["warm", "cold"], title: "Tone", type: "string" },
        Window: {
          properties: {
            start: { title: "Start", type: "string" },
            minutes: { default: 5, title: "Minutes", type: "integer" },
          },
          required: ["start"],
          title: "Window",
          type: "object",
        },
      },
      additionalProperties: false,
      properties: {
        address: { description: "Where the lamp listens.", title: "Lamp address", type: "string" },
        key: { description: "The lamp's key.", format: "password", title: "Key", type: "string", writeOnly: true },
        backup_key: {
          anyOf: [{ format: "password", type: "string", writeOnly: true }, { type: "null" }],
          default: null,
          title: "Backup key",
        },
        floors: { default: 3, description: "How many floors.", minimum: 1, title: "Floors", type: "integer" },
        brightness: { anyOf: [{ type: "number" }, { type: "null" }], default: null, title: "Brightness" },
        blinking: { default: false, description: "Blink while a set plays.", title: "Blinking", type: "boolean" },
        outdoors: { anyOf: [{ type: "boolean" }, { type: "null" }], default: null, title: "Outdoors" },
        day_tone: { $ref: "#/$defs/Tone", default: "warm" },
        rooms: { default: [], items: { type: "string" }, title: "Rooms", type: "array" },
        names: { additionalProperties: { type: "string" }, default: {}, title: "Names", type: "object" },
        note: {
          anyOf: [{ type: "string" }, { type: "null" }],
          contentMediaType: "text/plain",
          default: null,
          title: "Note",
        },
        window: { anyOf: [{ $ref: "#/$defs/Window" }, { type: "null" }], default: null },
        limit: { anyOf: [{ type: "integer" }, { type: "string" }], default: 10, title: "Limit" },
      },
      required: ["address", "key"],
      title: "LampConfig",
      type: "object",
    },
  };
}

export function lampInstance(fields: Partial<PluginInstanceOut> = {}): PluginInstanceOut {
  return {
    id: 5,
    kind: "player",
    plugin: "synthetic_lamp",
    name: "Synthetic Lamp",
    enabled: true,
    config: { address: "lamp.invalid", floors: 2 },
    secrets: [
      { name: "key", is_set: true },
      { name: "backup_key", is_set: false },
    ],
    state: "ready",
    message: null,
    hint: null,
    problems: [],
    health: null,
    created_at: "2026-11-01T11:00:00Z",
    updated_at: "2026-11-01T11:00:00Z",
    ...fields,
  };
}
