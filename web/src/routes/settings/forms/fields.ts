// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// From a plugin's config_schema to the fields of a form, and from what was
// typed in them to what the API takes (CFG-3, CFG-6). Nothing here knows any
// plugin: a schema this module cannot make a plain field of is edited as JSON,
// so that every setting a plugin declares can be edited.
//
// The rules a form keeps:
// - A setting that is not set is left out of what is sent, so the plugin's
//   default goes on applying; emptying a field unsets it.
// - A setting that was not touched is sent as it was saved.
// - A secret's value is never here: a field knows only whether one is set.
// - The server's plugin model is the judge of a value. What is checked here is
//   only that it can be read at all, and that a required one is there.

import type { PluginInfo, PluginInstanceOut } from "../../../api/schema";

type Schema = Record<string, unknown>;

export type Widget =
  | { kind: "text"; multiline: boolean; mono: boolean }
  | { kind: "number"; integer: boolean }
  // Each option's value is its JSON, the text of the field when it is chosen.
  // `unset` names choosing none, where that means the default.
  | { kind: "choice"; options: { value: string; label: string }[]; unset?: string }
  | { kind: "switch" }
  | { kind: "lines" }
  | { kind: "pairs" }
  | { kind: "json" }
  // `file`: a text of several lines, which is chosen as a file.
  | { kind: "secret"; isSet: boolean; file: boolean };

export interface ConfigField {
  name: string;
  label: string;
  hint: string;
  required: boolean;
  widget: Widget;
  // The value the instance has, or undefined while it has none. Always
  // undefined for a secret.
  saved: unknown;
  // What the field shows before it is touched.
  initial: string;
}

function isSchema(value: unknown): value is Schema {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// A schema without the indirections pydantic writes: a $ref into $defs, an
// allOf of one, and X-or-null, which is X that may be null. What stands beside
// them (a description, a default) wins.
function resolve(schema: Schema, root: Schema, depth = 0): { schema: Schema; nullable: boolean } {
  if (depth > 8) return { schema: {}, nullable: false };
  const { $ref: ref, allOf, anyOf, oneOf, ...own } = schema;
  let inner: unknown;
  let nullable = false;
  if (typeof ref === "string") {
    const defs = isSchema(root.$defs) ? root.$defs : {};
    inner = defs[ref.replace(/^#\/\$defs\//, "")];
  } else if (Array.isArray(allOf) && allOf.length === 1) {
    inner = allOf[0];
  } else {
    const union = Array.isArray(anyOf) ? anyOf : Array.isArray(oneOf) ? oneOf : null;
    if (!union) return { schema, nullable: false };
    const others = union.filter((s) => !(isSchema(s) && s.type === "null"));
    nullable = others.length < union.length;
    // Several types at once: edited as JSON.
    inner = others.length === 1 ? others[0] : {};
  }
  if (!isSchema(inner)) return { schema: own, nullable };
  const found = resolve(inner, root, depth + 1);
  return { schema: { ...found.schema, ...own }, nullable: nullable || found.nullable };
}

function textOf(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value);
}

const MONO_FORMATS = new Set(["path", "file-path", "directory-path", "uri"]);

function widgetOf(schema: Schema, root: Schema, hasDefault: boolean): Widget {
  const options = Array.isArray(schema.enum) ? schema.enum : "const" in schema ? [schema.const] : null;
  if (options) {
    return {
      kind: "choice",
      options: options.map((o) => ({ value: JSON.stringify(o), label: textOf(o) })),
      unset: hasDefault && !isEmpty(schema.default) ? `Default: ${textOf(schema.default)}` : undefined,
    };
  }
  switch (schema.type) {
    case "string":
      return {
        kind: "text",
        multiline: typeof schema.contentMediaType === "string",
        mono: MONO_FORMATS.has(String(schema.format)),
      };
    case "integer":
    case "number":
      return { kind: "number", integer: schema.type === "integer" };
    case "boolean":
      // A box is ticked or not: with no default, "not chosen yet" needs a list.
      if (typeof schema.default === "boolean") return { kind: "switch" };
      return {
        kind: "choice",
        options: [
          { value: "true", label: "Yes" },
          { value: "false", label: "No" },
        ],
      };
    // An empty list or map cannot be told from an unset one, so one whose
    // default is not empty is edited as JSON, where [] and {} can be written.
    case "array":
      if (isSchema(schema.items) && plainString(schema.items, root) && !(hasDefault && !isEmpty(schema.default))) {
        return { kind: "lines" };
      }
      return { kind: "json" };
    case "object":
      if (
        !isSchema(schema.properties) &&
        isSchema(schema.additionalProperties) &&
        plainString(schema.additionalProperties, root) &&
        !(hasDefault && !isEmpty(schema.default))
      ) {
        return { kind: "pairs" };
      }
      return { kind: "json" };
    default:
      return { kind: "json" };
  }
}

function plainString(schema: Schema, root: Schema): boolean {
  const { schema: found, nullable } = resolve(schema, root);
  return found.type === "string" && !("enum" in found) && !nullable;
}

function isEmpty(value: unknown): boolean {
  return value === null || value === "" || (typeof value === "object" && Object.keys(value as object).length === 0);
}

// A saved value as the field's text.
function show(widget: Widget, value: unknown): string {
  if (value === undefined || value === null) return "";
  switch (widget.kind) {
    case "text":
    case "number":
      return String(value);
    case "lines":
      return Array.isArray(value) ? value.join("\n") : "";
    case "pairs":
      return Object.entries(value as object)
        .map(([k, v]) => `${k}: ${String(v)}`)
        .join("\n");
    case "json":
      return JSON.stringify(value, null, 2);
    case "secret":
      return "";
    default:
      return JSON.stringify(value);
  }
}

export type Read = { ok: true; value: unknown } | { ok: false; error: string };

const refuse = (error: string): Read => ({ ok: false, error });
const accept = (value: unknown): Read => ({ ok: true, value });

const INTEGER = /^[+-]?\d+$/;
const NUMBER = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i;

// A field's text as the setting's value; undefined when it is left empty.
export function read(widget: Widget, text: string): Read {
  switch (widget.kind) {
    case "text":
    case "secret":
      return accept(text === "" ? undefined : text);
    case "number": {
      const typed = text.trim();
      if (typed === "") return accept(undefined);
      if (widget.integer && !INTEGER.test(typed)) return refuse("Enter a whole number.");
      if (!NUMBER.test(typed) || !Number.isFinite(Number(typed))) return refuse("Enter a number.");
      // Beyond this, a browser's number is no longer the one that was typed.
      if (widget.integer && !Number.isSafeInteger(Number(typed))) return refuse("This number is too large.");
      return accept(Number(typed));
    }
    case "choice":
    case "switch":
      return accept(text === "" ? undefined : JSON.parse(text));
    case "lines": {
      const lines = text.split("\n").map((l) => l.trim());
      const found = lines.filter((l) => l !== "");
      return accept(found.length ? found : undefined);
    }
    case "pairs": {
      const found = new Map<string, string>();
      for (const line of text.split("\n")) {
        if (line.trim() === "") continue;
        const at = line.indexOf(":");
        const name = line.slice(0, at).trim();
        if (at < 0 || name === "") return refuse(`Write each line as "name: value".`);
        if (found.has(name)) return refuse(`${name} is there twice.`);
        found.set(name, line.slice(at + 1).trim());
      }
      return accept(found.size ? Object.fromEntries(found) : undefined);
    }
    case "json":
      if (text.trim() === "") return accept(undefined);
      try {
        return accept(JSON.parse(text));
      } catch {
        return refuse("This is not valid JSON.");
      }
  }
}

// Whether the widget can show a value and give the same one back. A list with
// a line break in an item, or a value of another type than the schema's, saved
// by an earlier version of the plugin, cannot: it is edited as JSON.
function holds(widget: Widget, value: unknown): boolean {
  if (value === undefined || value === null || (widget.kind === "text" && value === "")) return true;
  if (typeof value === "object" && isEmpty(value)) return widget.kind === "lines" || widget.kind === "pairs";
  if (widget.kind === "choice") return widget.options.some((o) => o.value === JSON.stringify(value));
  if (widget.kind === "switch") return typeof value === "boolean";
  if (widget.kind === "pairs" && !isSchema(value)) return false;
  const again = read(widget, show(widget, value));
  return again.ok && JSON.stringify(again.value) === JSON.stringify(value);
}

const WIDGET_HINTS: Partial<Record<Widget["kind"], string>> = {
  lines: "One per line.",
  pairs: "One per line, as name: value.",
  json: "Written as JSON.",
};

// A box is ticked or not, a choice names its default, and a secret's is not said.
const SAYS_ITS_DEFAULT = new Set<Widget["kind"]>(["switch", "choice", "secret"]);

function hintOf(schema: Schema, widget: Widget, required: boolean): string {
  const parts = [typeof schema.description === "string" ? schema.description.trim() : "", WIDGET_HINTS[widget.kind] ?? ""];
  if (required) {
    parts.push("Required.");
  } else if (!SAYS_ITS_DEFAULT.has(widget.kind) && schema.default !== undefined && !isEmpty(schema.default)) {
    parts.push(`Default when empty: ${textOf(schema.default)}`);
  }
  return parts.filter(Boolean).join(" ");
}

// The field's own title. Not one found through a $ref: that is its type's, and
// two fields may have the same type.
function labelOf(name: string, property: unknown): string {
  if (isSchema(property) && typeof property.title === "string" && property.title) return property.title;
  const words = name.replace(/_+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : name;
}

type Described = Pick<PluginInfo, "config_schema" | "secret_fields">;
type Settings = Pick<PluginInstanceOut, "config" | "secrets">;

// The fields of a plugin's settings, in the order it declares them, with the
// values an instance has.
export function fieldsOf(plugin: Described, instance?: Settings): ConfigField[] {
  const root = plugin.config_schema ?? {};
  const properties = isSchema(root.properties) ? root.properties : {};
  const required = new Set(Array.isArray(root.required) ? root.required : []);
  return Object.entries(properties).map(([name, property]) => {
    const { schema, nullable } = resolve(isSchema(property) ? property : {}, root);
    const secret = plugin.secret_fields.includes(name) || schema.writeOnly === true;
    const saved = secret ? undefined : instance?.config[name];
    let widget: Widget;
    if (secret) {
      widget = {
        kind: "secret",
        isSet: instance?.secrets.some((s) => s.name === name && s.is_set) ?? false,
        file: typeof schema.contentMediaType === "string",
      };
    } else {
      widget = widgetOf(schema, root, "default" in schema);
      // null is what "not set" means, unless the default is something else.
      if (nullable && "default" in schema && schema.default !== null) widget = { kind: "json" };
      if (widget.kind === "text" && typeof saved === "string" && saved.includes("\n")) widget = { ...widget, multiline: true };
      if (!holds(widget, saved)) widget = { kind: "json" };
    }
    return {
      name,
      label: labelOf(name, property),
      hint: hintOf(schema, widget, required.has(name)),
      required: required.has(name),
      widget,
      saved,
      initial: widget.kind === "switch" ? String(saved ?? schema.default) : widget.kind === "json" && saved === null ? "null" : show(widget, saved),
    };
  });
}

// The saved settings that the plugin no longer declares, and would refuse:
// saving leaves them out.
export function outdated(plugin: Described, instance?: Settings): string[] {
  const root = plugin.config_schema;
  if (!root || root.additionalProperties !== false) return [];
  return undeclared(root, instance);
}

function undeclared(root: Schema, instance?: Settings): string[] {
  const properties = isSchema(root.properties) ? root.properties : {};
  return Object.keys(instance?.config ?? {}).filter((name) => !Object.hasOwn(properties, name));
}

// What was typed or chosen: the text of each field that was touched, and the
// secrets to clear.
export interface Drafts {
  text: Readonly<Record<string, string>>;
  clear: Readonly<Record<string, boolean>>;
}

export const NO_DRAFTS: Drafts = { text: {}, clear: {} };

export interface Submission {
  config: Record<string, unknown>;
  // Whether `config` differs from what is saved.
  configChanged: boolean;
  // Only the secrets to replace, or, with null, to clear.
  secrets: Record<string, string | null>;
}

export type Errors = Readonly<Record<string, string>>;

const MISSING = "This is required.";

// What to send for the drafts, and why each field that cannot be sent cannot.
export function submissionOf(
  plugin: Described,
  fields: ConfigField[],
  drafts: Drafts,
  instance?: Settings,
): { submission: Submission; errors: Errors } {
  const config: Record<string, unknown> = {};
  const secrets: Record<string, string | null> = {};
  const errors: Record<string, string> = {};
  const dropped = new Set(outdated(plugin, instance));
  // What the schema does not name but allows is kept as it is.
  for (const name of undeclared(plugin.config_schema ?? {}, instance)) {
    if (!dropped.has(name) && !plugin.secret_fields.includes(name)) config[name] = instance?.config[name];
  }
  let configChanged = dropped.size > 0;
  for (const field of fields) {
    const { name, widget, required } = field;
    const text = drafts.text[name];
    if (widget.kind === "secret") {
      if (drafts.clear[name]) secrets[name] = null;
      else if (text) secrets[name] = text;
      const kept = widget.isSet && !drafts.clear[name];
      if (required && !text && !kept) errors[name] = MISSING;
      continue;
    }
    if (text === undefined || text === field.initial) {
      if (field.saved !== undefined) config[name] = field.saved;
      else if (required) errors[name] = MISSING;
      continue;
    }
    const found = read(widget, text);
    if (!found.ok) {
      errors[name] = found.error;
      continue;
    }
    if (found.value !== undefined) config[name] = found.value;
    else if (required) errors[name] = MISSING;
    if (JSON.stringify(found.value) !== JSON.stringify(field.saved)) configChanged = true;
  }
  return { submission: { config, configChanged, secrets }, errors };
}

// The server's refusals ("config.<setting>", "secrets.<setting>"), each on the
// field it is about; what is about no field is in `rest`.
export function placeProblems(
  fields: ConfigField[],
  problems: readonly { field: string | null; message: string }[],
): { errors: Errors; rest: string[] } {
  const errors: Record<string, string> = {};
  const rest: string[] = [];
  for (const { field: at, message } of problems) {
    const said = message.replace(/^Value error, /, "");
    const path = /^(?:config|secrets)\.(.+)$/s.exec(at ?? "")?.[1];
    // A setting's own name may hold a dot: the longest name that fits.
    const [field] = fields
      .filter((f) => path === f.name || path?.startsWith(`${f.name}.`))
      .sort((a, b) => b.name.length - a.name.length);
    if (!field || !path) {
      rest.push(path ? `${path}: ${said}` : said);
      continue;
    }
    const within = path.slice(field.name.length + 1);
    const where = /^\d+$/.test(within) ? `Item ${Number(within) + 1}` : within;
    const text = where ? `${where}: ${said}` : said;
    errors[field.name] = errors[field.name] ? `${errors[field.name]} ${text}` : text;
  }
  return { errors, rest };
}
