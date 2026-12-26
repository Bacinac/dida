// A refusal of the api arrives as `{detail: <code>, params}` (dida_api/errors.py)
// and is worded here, from the catalogue key `err.<code>`.
import { ApiError, formatNumber, refusal } from "#lib/kit/index.js";
import { t } from "#lib/i18n/index.js";
import { tr } from "#lib/translations.svelte.js";
import { record } from "#lib/json.js";

export type ErrParams = Record<string, string | number | boolean>;

/** A refusal with its code, for a caller that acts on which one it was. */
export class Refused extends ApiError {
  constructor(
    status: number,
    message: string,
    readonly code: string,
    readonly params: ErrParams,
  ) {
    super(status, message, code);
  }
}

const say = t as (key: string, params?: Record<string, string | number>) => string;

/** The words of a code in the reader's language, or null for a code the
 *  catalogue does not hold. */
export function errText(code: string, params: ErrParams = {}): string | null {
  const key = `err.${code}`;
  const words: Record<string, string> = {};
  for (const [k, v] of Object.entries(params)) {
    // `detail` is a sentence somebody else wrote (an adapter, the hub), localised
    // where the translations table knows it
    if (k === "detail") words[k] = tr(String(v));
    else words[k] = typeof v === "number" ? formatNumber(v) : String(v);
  }
  const said = say(key, words);
  return said === key ? null : said;
}

/** Why the api refused, read from its answer. */
export async function refused(r: Response): Promise<ApiError> {
  const body = record(await r.clone().json().catch(() => null));
  if (body && typeof body.detail === "string") {
    const params = (record(body.params) ?? {}) as ErrParams;
    const said = errText(body.detail, params);
    if (said !== null) return new Refused(r.status, said, body.detail, params);
  }
  const e = await refusal(r);
  return new ApiError(e.status, tr(e.detail) || e.message, e.detail);
}

/** Unwrap a thrown value to a human string for display. */
export function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}
