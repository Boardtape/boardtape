// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";

import { fieldsOf, NO_DRAFTS, outdated, placeProblems, read, submissionOf, type Widget } from "./fields";
import { lampInstance, lampPlugin } from "./test-support";

const kinds = (config?: Record<string, unknown>) =>
  Object.fromEntries(
    fieldsOf(lampPlugin(), config && lampInstance({ config })).map((f) => [f.name, f.widget.kind]),
  );

function submit(text: Record<string, string>, config?: Record<string, unknown>, clear: Record<string, boolean> = {}) {
  const plugin = lampPlugin();
  const instance = config && lampInstance({ config });
  return submissionOf(plugin, fieldsOf(plugin, instance), { text, clear }, instance);
}

const property = (schema: Record<string, unknown>, config?: Record<string, unknown>) =>
  fieldsOf(
    { config_schema: { type: "object", properties: { it: schema } }, secret_fields: [] },
    config && { config, secrets: [] },
  )[0];

test("each setting gets a field for its shape, and JSON where there is none", () => {
  expect(kinds()).toEqual({
    address: "text",
    key: "secret",
    backup_key: "secret",
    floors: "number",
    brightness: "number",
    blinking: "switch",
    outdoors: "choice",
    day_tone: "choice",
    rooms: "lines",
    names: "pairs",
    note: "text",
    window: "json",
    limit: "json",
  });
  expect(property({}).widget.kind).toBe("json");
  expect(property({ type: "array", items: { type: "integer" } }).widget.kind).toBe("json");
  expect(property({ $ref: "#/$defs/Gone" }).widget.kind).toBe("json");
  expect(property({ const: 4 }).widget).toEqual({ kind: "choice", options: [{ value: "4", label: "4" }], unset: undefined });
  // An empty list, or null, that is not the default has to be written out.
  expect(property({ type: "array", items: { type: "string" }, default: ["a"] }).widget.kind).toBe("json");
  expect(property({ anyOf: [{ type: "string" }, { type: "null" }], default: "a" }).widget.kind).toBe("json");
  // A schema that refers to itself ends.
  expect(fieldsOf({ config_schema: { $defs: { A: { $ref: "#/$defs/A" } }, properties: { it: { $ref: "#/$defs/A" } } }, secret_fields: [] })[0].widget.kind).toBe("json");
  expect(fieldsOf({ config_schema: null, secret_fields: [] })).toEqual([]);
});

test("a field is named by its own title, and says its default and whether it is required", () => {
  const byName = Object.fromEntries(fieldsOf(lampPlugin()).map((f) => [f.name, f]));
  expect(byName.address.label).toBe("Lamp address");
  // Its type's title, Tone, is not its own.
  expect(byName.day_tone.label).toBe("Day tone");
  expect(byName.address.hint).toBe("Where the lamp listens. Required.");
  expect(byName.floors.hint).toBe("How many floors. Default when empty: 3");
  expect(byName.day_tone.widget).toMatchObject({ unset: "Default: warm" });
  expect(byName.outdoors.widget).not.toHaveProperty("unset");
  expect(byName.names.hint).toBe("One per line, as name: value.");
});

test("a value the usual field cannot hold is edited as JSON, so nothing is lost", () => {
  expect(kinds({ rooms: ["Hall", "Attic"] }).rooms).toBe("lines");
  for (const rooms of [["two\nlines"], [" edge "], [""], "not a list", [1]]) expect(kinds({ rooms }).rooms).toBe("json");
  expect(kinds({ names: { hall: "Blue" } }).names).toBe("pairs");
  for (const names of [{ "a:b": "c" }, { a: "b\nc" }, { a: 1 }, ["a"]]) expect(kinds({ names }).names).toBe("json");
  expect(kinds({ day_tone: "gone" }).day_tone).toBe("json");
  expect(kinds({ blinking: "yes" }).blinking).toBe("json");
  expect(kinds({ floors: "2" }).floors).toBe("json");
  expect(property({ type: "string" }, { it: "a\nb" }).widget).toMatchObject({ kind: "text", multiline: true });
});

test.each<[string, Widget, string, unknown]>([
  ["text", { kind: "text", multiline: false, mono: false }, " as typed ", " as typed "],
  ["a whole number", { kind: "number", integer: true }, " 12 ", 12],
  ["a number", { kind: "number", integer: false }, "-.5", -0.5],
  ["lines", { kind: "lines" }, "a\n\n b \r\n", ["a", "b"]],
  ["pairs", { kind: "pairs" }, "X-One: a:b\nTwo:", { "X-One": "a:b", Two: "" }],
  ["JSON", { kind: "json" }, '{"a": [1]}', { a: [1] }],
])("%s is read as its value, and empty as not set", (_name, widget, text, value) => {
  expect(read(widget, text)).toEqual({ ok: true, value });
  expect(read(widget, "")).toEqual({ ok: true, value: undefined });
});

test.each<[Widget, string, string]>([
  [{ kind: "number", integer: true }, "1.5", "Enter a whole number."],
  [{ kind: "number", integer: true }, "99999999999999999999", "This number is too large."],
  [{ kind: "number", integer: false }, "0x10", "Enter a number."],
  [{ kind: "number", integer: false }, "1e999", "Enter a number."],
  [{ kind: "pairs" }, "no colon", 'Write each line as "name: value".'],
  [{ kind: "pairs" }, "a: 1\na: 2", "a is there twice."],
  [{ kind: "json" }, "{", "This is not valid JSON."],
])("what cannot be read says why: %o", (widget, text, error) => {
  expect(read(widget, text)).toEqual({ ok: false, error });
});

test("only what was set is sent: a default goes on applying, and an emptied field is unset", () => {
  expect(submit({ address: "lamp.invalid", key: "synthetic key" })).toEqual({
    submission: { config: { address: "lamp.invalid" }, configChanged: true, secrets: { key: "synthetic key" } },
    errors: {},
  });
  const saved = { address: "lamp.invalid", floors: 2, rooms: [] };
  expect(submit({}, saved).submission).toEqual({ config: saved, configChanged: false, secrets: {} });
  expect(submit({ floors: "" }, saved).submission).toEqual({
    config: { address: "lamp.invalid", rooms: [] },
    configChanged: true,
    secrets: {},
  });
  expect(submit({ blinking: "true", limit: '"many"' }, saved).submission.config).toEqual({
    ...saved,
    blinking: true,
    limit: "many",
  });
  // Changed, and changed back.
  expect(submit({ floors: "2", blinking: "false" }, saved).submission.configChanged).toBe(false);
});

test("what is required has to be there, a saved secret counting", () => {
  expect(submit({}).errors).toEqual({ address: "This is required.", key: "This is required." });
  expect(submit({ address: "" }, { address: "lamp.invalid" }).errors).toEqual({ address: "This is required." });
  expect(submit({}, { address: "lamp.invalid" }, { key: true })).toMatchObject({
    submission: { secrets: { key: null } },
    errors: { key: "This is required." },
  });
});

test("a saved setting the plugin no longer has is left out where the plugin would refuse it, and kept where not", () => {
  const saved = { address: "lamp.invalid", old: 1 };
  expect(outdated(lampPlugin(), lampInstance({ config: saved }))).toEqual(["old"]);
  expect(submit({}, saved).submission).toEqual({ config: { address: "lamp.invalid" }, configChanged: true, secrets: {} });
  const open = lampPlugin();
  delete open.config_schema!.additionalProperties;
  const instance = lampInstance({ config: saved });
  expect(submissionOf(open, fieldsOf(open, instance), NO_DRAFTS, instance).submission.config).toEqual(saved);
});

test("a secret in the settings, which the server never sends, is neither shown nor sent back", () => {
  const plugin = lampPlugin();
  const instance = lampInstance({ config: { address: "lamp.invalid", key: "synthetic leaked key" } });
  const fields = fieldsOf(plugin, instance);
  expect(JSON.stringify(fields)).not.toContain("synthetic leaked key");
  expect(JSON.stringify(submissionOf(plugin, fields, NO_DRAFTS, instance))).not.toContain("synthetic leaked key");
});

test("the server's refusals go to their fields, and what is about none is kept", () => {
  const { errors, rest } = placeProblems(fieldsOf(lampPlugin()), [
    { field: "config.address", message: "Value error, not an address" },
    { field: "secrets.key", message: "Too short" },
    { field: "config.rooms.1", message: "Too long" },
    { field: "config.names.hall", message: "Unknown" },
    { field: "config.names.attic", message: "Unknown" },
    { field: "config", message: "Value error, the two do not go together" },
    { field: "config.gone", message: "Extra inputs are not permitted" },
  ]);
  expect(errors).toEqual({
    address: "not an address",
    key: "Too short",
    rooms: "Item 2: Too long",
    names: "hall: Unknown attic: Unknown",
  });
  expect(rest).toEqual(["the two do not go together", "gone: Extra inputs are not permitted"]);
});
