// Exit 1 when an installed node_modules tree is not the one package-lock.json names.
//
//   node tests/npm-tree.mjs <dir>        (or: node - <dir> < tests/npm-tree.mjs)
//
// npm's own .package-lock.json can name 3.2.0 over a tree that still holds 3.1.0
// (measured in ui/ on 30. 11. 2026), so its mtime proves nothing: every package the
// lockfile pins is read from the tree itself.
import { readFileSync } from "node:fs";
import { join } from "node:path";

const dir = process.argv[2] ?? ".";
const lock = JSON.parse(readFileSync(join(dir, "package-lock.json"), "utf8"));
const wrong = [];
for (const [path, entry] of Object.entries(lock.packages ?? {})) {
  if (!path || entry.link || !entry.version) continue;
  let installed;
  try {
    installed = JSON.parse(readFileSync(join(dir, path, "package.json"), "utf8")).version;
  } catch {
    if (entry.optional) continue;
    installed = "missing";
  }
  if (installed !== entry.version) wrong.push(`${path}: ${installed}, lock ${entry.version}`);
}
if (wrong.length) {
  console.error(`${dir}: node_modules differs from package-lock.json in ${wrong.length} package(s)`);
  for (const line of wrong.slice(0, 10)) console.error(`  ${line}`);
  process.exit(1);
}
