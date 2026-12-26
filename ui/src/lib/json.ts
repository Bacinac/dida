// Reading values whose shape nothing has checked yet: a parsed JSON text, a response body.

/** The value as a keyed object, or null when it is anything else. */
export function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

/** The value as a list, empty when it is anything else. */
export function list(value: unknown): unknown[] {
  return Array.isArray(value) ? (value as unknown[]) : [];
}

/** The value when it is a text, the fallback when it is anything else. */
export function text(value: unknown, otherwise = ""): string {
  return typeof value === "string" ? value : otherwise;
}

/** A JSON text as a keyed object: null when it is no text, no JSON, or anything else. */
export function parsedRecord(text: unknown): Record<string, unknown> | null {
  if (typeof text !== "string") return null;
  try {
    return record(JSON.parse(text));
  } catch {
    return null;
  }
}

/** A JSON text as a list: empty when it is no text, no JSON, or anything else. */
export function parsedList(text: unknown): unknown[] {
  if (typeof text !== "string") return [];
  try {
    return list(JSON.parse(text));
  } catch {
    return [];
  }
}
