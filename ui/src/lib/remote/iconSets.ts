// Icons from the Phosphor and Material Symbols sets for the remote. An icon is named
// `ph-<name>` or `ms-<name>` wherever the hub takes an icon name; its image goes to
// the hub as the custom icon `custom_<ref>.png`, drawn black: the Elite recolours
// black line art in its theme's line_art colour (blit_png_file), as it does the
// stock icons, so one image serves every theme.

export interface SetIcon {
  ref: string;
  /** a whole SVG, black */
  svg: string;
  /** what a search looks in: the name's words and the set's tags */
  words: string;
}

const SET_ICON_PX = 70; // HERO_ICON in remote_ui_activity.c, the largest the Elite draws

const REF = /^(ph|ms)-[a-z0-9_-]+$/;
export const isSetRef = (icon: string | undefined): icon is string => !!icon && REF.test(icon);
export const setIconFile = (ref: string) => "custom_" + ref + ".png";

const phSvg = (body: string) =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" fill="#000">${body}</svg>`;
const msSvg = (d: string) =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -960 960 960" fill="#000"><path d="${d}"/></svg>`;
const wordsOf = (name: string) => name.replace(/[-_]/g, " ");

let loading: Promise<SetIcon[]> | null = null;
export function loadSetIcons(): Promise<SetIcon[]> {
  loading ??= import("virtual:icon-sets").then((m) => m.load()).then(({ ph, ms }) => [
    ...ph.map(([name, body, tags]) => ({ ref: `ph-${name}`, svg: phSvg(body), words: `${wordsOf(name)} ${tags}` })),
    ...ms.map(([name, d]) => ({ ref: `ms-${name}`, svg: msSvg(d), words: wordsOf(name) })),
  ]);
  loading.catch(() => (loading = null));
  return loading;
}

/** Icons whose words hold every word of the query, the closest names first:
 * the name itself, then a name that starts with the query, then the rest. */
export function searchSetIcons(icons: SetIcon[], query: string, limit = 120): SetIcon[] {
  const q = wordsOf(query.trim().toLowerCase()).split(/\s+/).filter(Boolean);
  if (!q.length) return [];
  const whole = q.join(" ");
  const rank = (i: SetIcon) => {
    const name = wordsOf(i.ref.slice(3));
    return name === whole ? 0 : name.startsWith(whole) ? 1 : name.includes(whole) ? 2 : 3;
  };
  return icons
    .filter((i) => q.every((w) => i.words.includes(w)))
    .map((i) => [rank(i), i] as const)
    .sort((a, b) => a[0] - b[0])
    .slice(0, limit)
    .map(([, i]) => i);
}

/** The icon as the PNG the hub takes, base64. */
export async function setIconPng(icon: SetIcon, px = SET_ICON_PX): Promise<string> {
  const img = new Image(px, px);
  img.src = `data:image/svg+xml;base64,${btoa(icon.svg)}`;
  await img.decode();
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = px;
  const pen = canvas.getContext("2d");
  if (!pen) throw new Error("the browser gave no canvas to draw the icon on");
  pen.drawImage(img, 0, 0, px, px);
  const blob = await new Promise<Blob | null>((ok) => { canvas.toBlob(ok, "image/png"); });
  if (!blob) throw new Error(`${icon.ref}: the browser drew no PNG`);
  let bin = "";
  for (const b of new Uint8Array(await blob.arrayBuffer())) bin += String.fromCharCode(b);
  return btoa(bin);
}
