// The browser pass: every route of the dev UI in the marked language, at desktop width.
//
// The UI wraps each text that came from a catalogue or the translations table in
// zero-width marks (ui/src/lib/i18n/index.ts). A letter on screen outside the marks
// was never translated; a control, a choice or a list row whose boxes stand on more
// than one line has wrapped; a page named in FIT that scrolls at its screen size does
// not fit. All are findings, listed by route in out/findings.<locale>.json.
//
// Run through tests/browser/run.sh, which supplies the routes and the container.
import { createRequire } from "node:module";
import fs from "node:fs";

const { chromium } = createRequire("/work/.deps/")("playwright");

const BASE = "http://localhost:5173";
const PASSWORD = fs.readFileSync("/pass", "utf8").trim();
const LOCALE = process.env.LOCALE || "hr";
const WIDTH = Number(process.env.WIDTH || 1440);
const ROUTES = (process.env.ROUTES || "").split(",").filter(Boolean);
const SHOTS = Boolean(process.env.SHOTS);
const OUT = "/work/out";

if (!PASSWORD) throw new Error("empty admin password");
if (!ROUTES.length) throw new Error("no routes given");

// Pages that have to fit a screen without scrolling, and the screen they have to fit.
const FIT = { "/floorplan": { width: 1568, height: 1258 } };

// Names a page shows as they are in every language.
const ALLOW = new Set(JSON.parse(fs.readFileSync("/work/allow.json", "utf8")));

const UNIT =
  "°C|°F|°|kWh|Wh|kW|W|VA|V|mA|A|Hz|lx|hPa|ppm|dBm|dB|kB|MB/s|MB|GB|TB|Mbps|ms|s|min|h|d|km/h|m/s|km|mm|cm|m³|m²|m|l|px|µg/m³";
const UNIT_AFTER_NUMBER = new RegExp(`(\\d)\\s*(?:${UNIT})(?![\\p{L}\\d])`, "gu");
const UNIT_ALONE = new RegExp(`^(?:${UNIT})$`, "u");

// Addresses, hosts, hashes and identifiers: written, never translated.
const ADDRESS = /\S+@\S+|\w+:\/\/\S+|\b[\w-]+(?:\.[\w-]+)+\b|\b[0-9a-f]{7,40}\b|\b\w*[_:]\w+\b/giu;

/** Month and weekday names Intl writes by itself, in both languages. */
function calendarWords() {
  const words = new Set();
  for (const locale of ["hr-HR", "en-US"]) {
    for (const width of ["long", "short"]) {
      for (let m = 0; m < 12; m++) {
        const day = new Date(Date.UTC(2026, m, 15));
        for (const part of new Intl.DateTimeFormat(locale, { month: width, day: "numeric" }).formatToParts(day)) {
          if (part.type === "month") words.add(part.value.replace(/\.$/, "").toLowerCase());
        }
        words.add(new Intl.DateTimeFormat(locale, { month: width }).format(day).replace(/\.$/, "").toLowerCase());
      }
      for (let d = 1; d <= 7; d++) {
        const day = new Date(Date.UTC(2026, 5, d));
        words.add(new Intl.DateTimeFormat(locale, { weekday: width }).format(day).replace(/\.$/, "").toLowerCase());
      }
    }
  }
  words.add("am");
  words.add("pm");
  return words;
}
const CALENDAR = calendarWords();

/** What is left of a bare piece once numbers, units and calendar words are out. */
function residue(piece) {
  if (UNIT_ALONE.test(piece)) return "";
  return piece
    .replace(UNIT_AFTER_NUMBER, "$1")
    .replace(ADDRESS, " ")
    .split(/[^\p{L}\p{M}]+/u)
    .filter((word) => word && !CALENDAR.has(word.toLowerCase()))
    .join(" ");
}

// Every string the server sent: a bare text equal to one of them is data, not chrome.
const served = new Set();
// A page may write a served name in its own case and spacing.
const fold = (s) => s.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
function collect(value) {
  if (typeof value === "string") {
    const s = fold(value);
    if (s.length > 1) served.add(s);
  } else if (Array.isArray(value)) {
    value.forEach(collect);
  } else if (value && typeof value === "object") {
    Object.values(value).forEach(collect);
  }
}

function probe() {
  const SAID = "⁣";
  const PASSED = "⁢";
  const END = "⁤";
  const CONTROLS = "button, a.btn, [role=button], [role=tab], [role=menuitem], label, summary, th, h1, h2, h3, .tag, .badge";
  const CHOICES = ".picks, nav.tabs, [role=radiogroup], [role=tablist], [role=group]";
  // The kit's list row is `.row`: only its `.line` is the row, and what opens
  // under it (`.inside`) is a body of its own, measured by its own rows.
  const ROWS = "li, tr, [role=listitem], [role=row], .row";
  const ATTRS = ["placeholder", "title", "aria-label", "alt"];

  const visible = (el) => {
    if (!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };

  const source = (el) => {
    for (let p = el; p; p = p.parentElement) {
      const loc = p.__svelte_meta?.loc;
      if (loc) return `${loc.file}:${loc.line}`;
    }
    return "";
  };

  /** A text split into what stands outside the marks and what passed the
      translations table without a row. Marks nest when a said text carries a
      said parameter, and a sliced text can leave one unbalanced. `stack` holds
      the marks still open when the text begins and is left with those open at
      its end. */
  const split = (text, stack = []) => {
    const bare = [];
    const passed = [];
    let piece = "";
    const flush = () => {
      const into = !stack.length ? bare : stack[stack.length - 1] === PASSED ? passed : null;
      if (into && piece.trim()) into.push(piece.trim().replace(/\s+/g, " "));
      piece = "";
    };
    for (const ch of text) {
      if (ch === SAID || ch === PASSED) {
        flush();
        stack.push(ch);
      } else if (ch === END) {
        // An end with no start is the tail of a said text the page cut in two.
        if (stack.length) flush();
        piece = "";
        stack.pop();
      } else {
        piece += ch;
      }
    }
    flush();
    return { bare, passed };
  };

  const texts = [];
  let open = { root: null, stack: [] };
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const el = node.parentElement;
    if (!el || el.closest("script, style, noscript, template")) continue;
    if (!node.nodeValue.trim() || !visible(el)) continue;
    // A said text written as markup ({@html}) opens in one text node and closes
    // in a later one, so an open mark carries on, but only inside the element it
    // opened in: a text the page sliced never closes, and must not swallow the rest.
    if (!open.root?.contains(node)) open = { root: null, stack: [] };
    const { bare, passed } = split(node.nodeValue, open.stack);
    if (!open.stack.length) open.root = null;
    else if (!open.root) open.root = el;
    if (bare.length || passed.length) texts.push({ where: "text", bare, passed, at: source(el) });
  }
  for (const el of document.body.querySelectorAll(ATTRS.map((a) => `[${a}]`).join(","))) {
    if (!visible(el)) continue;
    for (const attr of ATTRS) {
      const value = el.getAttribute(attr);
      if (!value?.trim()) continue;
      const { bare, passed } = split(value);
      if (bare.length || passed.length) texts.push({ where: attr, bare, passed, at: source(el) });
    }
  }

  /** Lines a set of boxes stands on: boxes whose middles fall inside each other
      share a line. */
  const lines = (rects) => {
    const sorted = rects.filter((r) => r.width > 0 && r.height > 0).sort((a, b) => a.top - b.top);
    const bands = [];
    for (const r of sorted) {
      const last = bands[bands.length - 1];
      const middle = (r.top + r.bottom) / 2;
      if (last && (middle < last.bottom || (last.top + last.bottom) / 2 > r.top)) {
        last.bottom = Math.max(last.bottom, r.bottom);
      } else {
        bands.push({ top: r.top, bottom: r.bottom });
      }
    }
    return bands.length;
  };

  const textRects = (el, directOnly) => {
    const rects = [];
    const range = document.createRange();
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let node = w.nextNode(); node; node = w.nextNode()) {
      if (!node.nodeValue.trim()) continue;
      if (directOnly && node.parentElement !== el) continue;
      if (!node.parentElement.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
      range.selectNodeContents(node);
      rects.push(...range.getClientRects());
    }
    return rects;
  };

  const plain = (el) =>
    (el.innerText || el.getAttribute("aria-label") || "")
      .replace(/[⁢⁣⁤]/g, "")
      .trim()
      .replace(/\s+/g, " ")
      .slice(0, 80);

  const wraps = [];
  const note = (kind, el, count) =>
    wraps.push({ kind, lines: count, text: plain(el), height: Math.round(el.getBoundingClientRect().height), at: source(el) });

  // A control may stack its texts on purpose (a name over its summary); it has
  // wrapped only when one of those stacked blocks stands on more than one line.
  // A block is the nearest box a stacking parent lays out under its sibling:
  // block flow, a flex column, a grid cell. A flex row is one block, so a row
  // that breaks still counts.
  const FLOW = new Set(["block", "inline-block", "flow-root", "list-item", "table-cell", "table-caption"]);
  const stacked = (box) => {
    const parent = getComputedStyle(box.parentElement);
    const display = getComputedStyle(box).display;
    if (display === "contents" || display.startsWith("inline")) return false;
    if (parent.display.endsWith("grid")) return true;
    if (parent.display.endsWith("flex")) return parent.flexDirection.startsWith("column");
    return FLOW.has(parent.display);
  };
  const blockLines = (el, directOnly) => {
    const blocks = new Map();
    const range = document.createRange();
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let node = w.nextNode(); node; node = w.nextNode()) {
      if (!node.nodeValue.trim()) continue;
      if (directOnly && node.parentElement !== el) continue;
      if (!node.parentElement.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
      let block = node.parentElement;
      while (block !== el && !stacked(block)) block = block.parentElement;
      range.selectNodeContents(node);
      if (!blocks.has(block)) blocks.set(block, []);
      blocks.get(block).push(...range.getClientRects());
    }
    return Math.max(0, ...[...blocks.values()].map(lines));
  };

  for (const el of document.body.querySelectorAll(CONTROLS)) {
    if (!visible(el)) continue;
    const count = blockLines(el, el.matches("label"));
    if (count > 1) note("control", el, count);
  }
  for (const el of document.body.querySelectorAll(CHOICES)) {
    if (!visible(el)) continue;
    const count = lines([...el.children].filter(visible).map((c) => c.getBoundingClientRect()));
    if (count > 1) note("choices", el, count);
  }
  for (const row of document.body.querySelectorAll(ROWS)) {
    const el = (row.matches(".row") && row.querySelector(":scope > .line")) || row;
    // a row holding a textarea is an editor of many lines, not a line of a list
    if (!visible(el) || el.querySelector(ROWS) || el.querySelector("textarea")) continue;
    // the line's head is a hit area stretched to the line's full height: its words
    // are measured, its box would merge every band of the line into one
    const head = el !== row ? el.querySelector(":scope > .head") : null;
    const boxes = [...el.querySelectorAll("button, input, select, .tag")]
      .filter((c) => c !== head && visible(c))
      .map((c) => c.getBoundingClientRect());
    const count = lines([...textRects(el, false), ...boxes]);
    if (count > 1) note("row", el, count);
  }

  return { texts, wraps, lang: document.documentElement.lang, marked: document.body.innerHTML.includes(SAID) };
}

/** What scrolls at this screen size: the document, or a pane that fills most of it. */
function overflow() {
  const out = [];
  const doc = document.scrollingElement;
  const over = (el, name) => {
    const down = el.scrollHeight - el.clientHeight;
    const across = el.scrollWidth - el.clientWidth;
    if (down > 1 || across > 1) out.push({ kind: "scroll", text: name, down: Math.max(0, down), across: Math.max(0, across) });
  };
  over(doc, "page");
  for (const el of document.body.querySelectorAll("*")) {
    const style = getComputedStyle(el);
    if (!/(auto|scroll)/.test(style.overflowY + style.overflowX)) continue;
    const r = el.getBoundingClientRect();
    if (r.width * r.height < 0.5 * innerWidth * innerHeight) continue;
    const loc = el.__svelte_meta?.loc;
    over(el, loc ? `${loc.file}:${loc.line}` : el.tagName.toLowerCase());
  }
  return out;
}

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: WIDTH, height: 900 }, locale: "hr-HR" });
await context.addInitScript(() => localStorage.setItem("dida.marked", "1"));

// The signed-in user's saved language wins over the browser's, so it is set here.
for (const path of ["**/api/auth/me", "**/api/auth/login"]) {
  await context.route(path, async (route) => {
    const response = await route.fetch();
    let body;
    try {
      body = await response.json();
    } catch {
      return route.fulfill({ response });
    }
    if (body && typeof body === "object" && "locale" in body) body.locale = LOCALE;
    return route.fulfill({ response, json: body });
  });
}

context.on("response", async (response) => {
  if (!response.url().includes("/api/")) return;
  if (!(response.headers()["content-type"] || "").includes("json")) return;
  try {
    collect(await response.json());
  } catch {
    // A body the page already dropped has nothing to add.
  }
});

function listen(page) {
  page.on("websocket", (socket) =>
    socket.on("framereceived", (frame) => {
      try {
        collect(JSON.parse(frame.payload));
      } catch {
        // Not a JSON frame.
      }
    }),
  );
}

async function visit(route) {
  const page = await context.newPage();
  listen(page);
  try {
    await page.goto(BASE + route, { waitUntil: "networkidle", timeout: 20000 });
  } catch {
    // A page that keeps polling never goes idle; it is measured as it stands.
  }
  await page.waitForTimeout(1500);
  const landed = new URL(page.url()).pathname;
  const seen = await page.evaluate(probe);
  seen.scrolls = [];
  if (FIT[route]) {
    await page.setViewportSize(FIT[route]);
    await page.waitForTimeout(1000);
    const size = `${FIT[route].width}x${FIT[route].height}`;
    seen.scrolls = (await page.evaluate(overflow)).map((item) => ({ ...item, size }));
    if (SHOTS) await page.screenshot({ path: `${OUT}/shots/${route.replace(/\//g, "_")}_${size}.png` });
  }
  if (SHOTS) await page.screenshot({ path: `${OUT}/shots/${route.replace(/\//g, "_")}.png`, fullPage: true });
  await page.close();
  return { landed, ...seen };
}

fs.mkdirSync(`${OUT}/shots`, { recursive: true });
const raw = {};
if (ROUTES.includes("/login")) raw["/login"] = await visit("/login");

const login = await context.newPage();
await login.goto(`${BASE}/login`, { waitUntil: "networkidle" });
await login.fill("#u", "admin");
await login.fill("#p", PASSWORD);
await login.click('button[type="submit"]');
await login.waitForURL((url) => !url.pathname.startsWith("/login"), { timeout: 15000 });
await login.close();

for (const route of ROUTES) {
  if (route !== "/login") raw[route] = await visit(route);
}
await browser.close();

// The marks have to be on the page, or a clean result would mean nothing.
const unmarked = Object.entries(raw).filter(([, seen]) => !seen.marked).map(([route]) => route);
if (unmarked.length === Object.keys(raw).length) {
  throw new Error("no page carried a mark: the UI is not running in the marked language (vite dev only)");
}

function tally(list) {
  const counted = new Map();
  for (const item of list) {
    const key = JSON.stringify(item);
    counted.set(key, (counted.get(key) || 0) + 1);
  }
  return [...counted].map(([key, count]) => ({ ...JSON.parse(key), count }));
}

const findings = {};
const totals = { hardcoded: 0, data: 0, passed: 0, control: 0, choices: 0, row: 0, scroll: 0 };
for (const [route, seen] of Object.entries(raw)) {
  const texts = [];
  for (const text of seen.texts) {
    for (const piece of text.bare) {
      if (ALLOW.has(piece) || residue(piece).length < 2) continue;
      texts.push({ kind: served.has(fold(piece)) ? "data" : "hardcoded", text: piece.slice(0, 120), where: text.where, at: text.at });
    }
    for (const piece of text.passed) {
      if (residue(piece).length < 2) continue;
      texts.push({ kind: "passed", text: piece.slice(0, 120), where: text.where, at: text.at });
    }
  }
  const entry = {
    landed: seen.landed === route ? undefined : seen.landed,
    lang: seen.lang,
    marked: seen.marked,
    texts: tally(texts),
    wraps: tally(seen.wraps),
    scrolls: seen.scrolls,
  };
  for (const item of [...entry.texts, ...entry.wraps, ...entry.scrolls]) totals[item.kind] += 1;
  findings[route] = entry;
}

fs.writeFileSync(`${OUT}/findings.${LOCALE}.json`, JSON.stringify({ locale: LOCALE, width: WIDTH, totals, unmarked, routes: findings }, null, 1));

console.log(`locale ${LOCALE}, width ${WIDTH}`);
for (const [route, entry] of Object.entries(findings)) {
  const count = (kind) => [...entry.texts, ...entry.wraps, ...entry.scrolls].filter((item) => item.kind === kind).length;
  console.log(
    `${route.padEnd(28)} hardcoded ${String(count("hardcoded")).padStart(3)}  data ${String(count("data")).padStart(3)}  passed ${String(count("passed")).padStart(3)}` +
      `  control ${String(count("control")).padStart(3)}  choices ${String(count("choices")).padStart(3)}  row ${String(count("row")).padStart(3)}` +
      (FIT[route] ? `  scroll ${count("scroll")}` : "") +
      (entry.landed ? `  -> ${entry.landed}` : "") +
      (entry.marked ? "" : "  NO MARKS"),
  );
}
console.log(JSON.stringify(totals));
