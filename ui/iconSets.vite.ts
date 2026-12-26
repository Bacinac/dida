// The icon sets the remote's icon picker searches, packed at build time from the
// npm packages (the lockfile pins them): Phosphor regular (MIT) and Material
// Symbols outlined, weight 400 (Apache 2.0).
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import type { Plugin } from "vite";

const ID = "virtual:icon-sets";
const RESOLVED = "\0" + ID;
const packageDir = (name: string) => fileURLToPath(new URL(`./node_modules/${name}`, import.meta.url));

async function pack(): Promise<string> {
  const phDir = join(packageDir("@phosphor-icons/core"), "assets", "regular");
  const { icons } = await import("@phosphor-icons/core");
  const tags = new Map<string, string>(icons.map((i) => [i.name, i.tags.filter((t) => !t.startsWith("*")).join(" ")]));
  const ph: [string, string, string][] = readdirSync(phDir).filter((f) => f.endsWith(".svg")).sort().map((f) => {
    const name = f.slice(0, -4);
    const svg = readFileSync(join(phDir, f), "utf8");
    const body = svg.replace(/^<svg[^>]*>/, "").replace(/<\/svg>\s*$/, "");
    return [name, body, tags.get(name) ?? ""];
  });

  const msDir = join(packageDir("@material-symbols/svg-400"), "outlined");
  const ms: [string, string][] = readdirSync(msDir).filter((f) => f.endsWith(".svg") && !f.endsWith("-fill.svg")).sort().map((f) => {
    const svg = readFileSync(join(msDir, f), "utf8");
    const [path, ...more] = [...svg.matchAll(/<path d="([^"]+)"\/>/g)].map((found) => found[1]);
    if (path === undefined || more.length > 0 || !svg.includes('viewBox="0 -960 960 960"'))
      throw new Error(`Material Symbols ${f}: not one path in the 960 box`);
    return [f.slice(0, -4), path];
  });
  // the licences travel in the file that carries the drawings
  const licence = (name: string) => readFileSync(join(packageDir(name), "LICENSE"), "utf8");
  return JSON.stringify({ licences: { ph: licence("@phosphor-icons/core"), ms: licence("@material-symbols/svg-400") }, ph, ms });
}

const DEV_URL = "/@dida/icon-sets.json";

/** `virtual:icon-sets` exports load(): the build emits the pack as a JSON asset (2.5 MB,
 * fetched only when the picker opens, so no script chunk carries it), the dev server
 * serves it, and vitest, which has no server to fetch from, gets it inline. */
export function iconSets(): Plugin {
  let serve = false;
  return {
    name: "dida-icon-sets",
    configResolved: (config) => void (serve = config.command === "serve"),
    configureServer: (server) =>
      void server.middlewares.use(DEV_URL, (_req, res) => {
        pack().then((json) => res.setHeader("content-type", "application/json").end(json), (e: unknown) => res.writeHead(500).end(String(e)));
      }),
    resolveId: (id) => (id === ID ? RESOLVED : undefined),
    async load(id) {
      if (id !== RESOLVED) return;
      if (process.env.VITEST) return `export const load = async () => (${await pack()});`;
      const url = serve ? JSON.stringify(DEV_URL)
        : `import.meta.ROLLUP_FILE_URL_${this.emitFile({ type: "asset", name: "icon-sets.json", source: await pack() })}`;
      return `export const load = () => fetch(${url}).then((r) => { if (!r.ok) throw new Error("icon sets: " + r.status); return r.json(); });`;
    },
  };
}
