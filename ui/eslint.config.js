import { createRequire } from "node:module";
import js from "@eslint/js";
import svelte from "eslint-plugin-svelte";
import svelteParser from "svelte-eslint-parser";
import globals from "globals";
import ts from "typescript-eslint";
import * as extraFiles from "typescript-eslint-parser-for-extra-files";

// The parser hands every component to svelte2tsx without saying that its script is
// TypeScript, and svelte2tsx then writes the types of what a component exports as
// JSDoc, which the checker does not read in a TypeScript file: a function called on a
// component was `any`. Every component here is `lang="ts"` (svelte/block-lang below).
const svelte2tsx = createRequire(import.meta.url)("svelte2tsx");
const toTsx = svelte2tsx.svelte2tsx;
svelte2tsx.svelte2tsx = (code, options) => toTsx(code, { ...options, isTsFile: true });

export default ts.config(
  {
    ignores: [
      ".svelte-kit/",
      "build/",
      "node_modules/",
      // Build output of dida-remote (Emscripten glue and its loader), shipped as built;
      // its source is linted where it is written.
      "static/remote-render/",
    ],
  },
  js.configs.recommended,
  ...ts.configs.strictTypeChecked,
  ...ts.configs.stylisticTypeChecked,
  ...svelte.configs.all,
  {
    languageOptions: {
      globals: { ...globals.browser, ...globals.node },
      parser: extraFiles,
      parserOptions: {
        project: ["./tsconfig.eslint.json", "./src/service-worker/tsconfig.json"],
        tsconfigRootDir: import.meta.dirname,
        extraFileExtensions: [".svelte"],
      },
    },
  },
  {
    files: ["**/*.svelte", "**/*.svelte.ts"],
    languageOptions: { parser: svelteParser, parserOptions: { parser: extraFiles } },
  },
  {
    rules: {
      "svelte/block-lang": ["error", { script: ["ts"], style: [null] }],

      // A number interpolates as its decimal form, which is what a coordinate, a
      // length or an id in a template wants; String() around it says nothing new.
      "@typescript-eslint/restrict-template-expressions": ["error", { allowNumber: true }],
      // An empty string has to fall back as well, and `??` lets it through.
      "@typescript-eslint/prefer-nullish-coalescing": ["error", { ignorePrimitives: { string: true } }],
      // Naming a property beside a rest is how an object is copied without it.
      "@typescript-eslint/no-unused-vars": ["error", { ignoreRestSiblings: true }],
      // A `$state` record is the keyed collection the stores hold and the pages read as
      // `byId[id]`; `delete` on a computed key is how such a record drops an entry.
      "@typescript-eslint/no-dynamic-delete": "off",
      // Asks for `x!` where strict's no-non-null-assertion forbids it; the two
      // cannot both hold, and the assertion is the one worth forbidding.
      "@typescript-eslint/non-nullable-type-assertion-style": "off",

      // The classes are Tailwind utilities, which have no rule in a component's <style>.
      "svelte/no-unused-class-name": "off",
      // A marker on the floor plan sits at computed coordinates and a tile takes a
      // computed colour: a runtime value reaches CSS only through an inline style.
      "svelte/no-inline-styles": "off",
      // Handlers and bindings on one element run in source order, so sorting
      // attributes changes behaviour, not notation.
      "svelte/sort-attributes": "off",
      // A class says what a rule is for; the type or id selector this asks for in its
      // place matches by accident of markup and stops matching when an element is added.
      "svelte/consistent-selector-style": "off",
      // Reports every Map, Set, Date or URLSearchParams that is built and changed, also one
      // that never leaves the function building it; a reactive class there only makes
      // signals nobody subscribes to.
      "svelte/prefer-svelte-reactivity": "off",
      // A length limit names no fault.
      "svelte/max-lines-per-block": "off",
      // Layout, which a formatter holds and a linter only repeats.
      "svelte/first-attribute-linebreak": "off",
      "svelte/html-closing-bracket-new-line": "off",
      "svelte/html-closing-bracket-spacing": "off",
      "svelte/html-quotes": "off",
      "svelte/html-self-closing": "off",
      "svelte/indent": "off",
      "svelte/max-attributes-per-line": "off",
      "svelte/mustache-spacing": "off",
      "svelte/no-spaces-around-equal-signs-in-attribute": "off",
      "svelte/no-trailing-spaces": "off",
      "svelte/spaced-html-comment": "off",
    },
  },
  {
    files: ["src/lib/kit/**"],
    rules: {
      // The kit is mounted by several products and knows the routes of none: every address
      // it links to is handed to it, and the product resolves it where it writes it.
      "svelte/no-navigation-without-resolve": "off",
    },
  },
  {
    files: ["src/service-worker/**", "static/**"],
    rules: {
      // A service worker and a script the page loads as it is run without Svelte: there
      // is nothing to import `on` from and no delegated handler to keep in order with.
      "svelte/no-add-event-listener": "off",
    },
  },
  // Plain JavaScript sits outside every tsconfig, so there is no type information to
  // check it with; it keeps every rule that reads syntax alone.
  { files: ["**/*.js", "**/*.mjs"], ...ts.configs.disableTypeChecked },
);
