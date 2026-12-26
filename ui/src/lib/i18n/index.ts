import { i18n, recall, registerModule, type Word } from "#lib/kit/index.js";
import { hr } from "./hr";
import { en } from "./en";

export type MessageKey = keyof typeof hr | Word;

export const t = registerModule({ hr, en });

// The marked language of the browser pass (tests/browser): every catalogue text is
// wrapped in zero-width marks, so a letter on screen outside them was never
// translated. The marks are default-ignorable code points with no width and no
// line-break effect, so the layout measured under them is the real one.
const SAID = "⁣";
const PASSED = "⁢";
const END = "⁤";

export const marked = import.meta.env.DEV && recall("dida.marked") === "1";

/** A text that came out of a catalogue or the translations table. */
export const said = (s: string): string => SAID + s + END;
/** A text that went through the translations table and found no row. */
export const passed = (s: string): string => PASSED + s + END;

if (marked) {
  // In place: the kit's own words sit in the same catalogues and it offers no way
  // to say a word again, by design.
  for (const catalog of Object.values(i18n.catalogs)) {
    for (const [key, text] of Object.entries(catalog)) catalog[key] = said(text);
  }
}
