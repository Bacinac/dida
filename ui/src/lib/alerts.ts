// An alert arrives as an English template plus its values; the words for the
// reader's language come from the `translations` table, the same ones its push
// was sent in.
import type { AlertParams } from "#lib/api.js";
import { formatNumber } from "#lib/kit/index.js";
import { tr } from "#lib/translations.svelte.js";

export function alertText(a: { message: string; params?: AlertParams }): string {
  let s = tr(a.message);
  for (const [k, v] of Object.entries(a.params ?? {})) {
    s = s.split(`{${k}}`).join(typeof v === "number" ? formatNumber(v) : v);
  }
  return s;
}
