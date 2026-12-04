// The Elite's screen drawn by the remote's own firmware code: dida-remote's
// remote_render.wasm (MIT, vendored under static/remote-render, see NOTICE.md there),
// fed the hub's config in the hub's own format.

const BASE = "/remote-render/";
const ICON_ARCHIVE = "/api/harmony/hub/icons/archive";
// The vendored build; also busts the browser cache when the files are replaced.
export const RENDER_BUILD = "4ee090b6";

/** /api/activities `activities[]` as the hub returns it. */
export interface HubActivity {
  id: string;
  name: string;
  type?: string;
  icon?: string;
  order?: number;
  deviceIds?: string[];
  [k: string]: unknown;
}
/** /api/devices `devices[]` as the hub returns it. */
export interface HubDevice {
  id: string;
  name: string;
  type?: string;
  icon?: string;
  commands?: ({ name: string } | string)[];
  [k: string]: unknown;
}
/** /api/rf-mapping?slot=N: the keys and on-screen buttons per activity and device. */
export interface HubMapping {
  activities?: Record<string, HubButtons>;
  devices?: Record<string, HubButtons>;
  /** the remote's name */
  remote?: string;
  /** the Home screen's items */
  house?: HubHouseItem[];
}
/** A Home item: the hub knows its key, label, icon and hold; `entity` and `command`
 * are DIDA's own and never reach the hub. */
export interface HubHouseItem {
  action: "dida_event";
  item: string;
  label: string;
  icon?: string;
  hold?: boolean;
  entity?: string;
  command?: "turn_on" | "toggle";
}
/** What a key or an on-screen button does. */
export interface HubAction {
  type?: string;
  action: string;
  deviceId?: string;
  command?: string;
  [k: string]: unknown;
}
export interface HubScreenButton extends HubAction {
  label: string;
  icon?: string;
  hold?: boolean;
}
/** One activity's or device's keys, by the Elite's key name, and its screen buttons. */
export type HubButtons = { screen_buttons?: HubScreenButton[] } & { [key: string]: HubAction | HubScreenButton[] | undefined };
/** /api/rf/remote-config?slot=N: the remote's own settings. */
export interface HubRemoteConfig {
  theme?: string;
  layout?: "list" | "grid" | "carousel";
  /** the running activity's screen buttons */
  screenLayout?: "list" | "grid";
  [k: string]: unknown;
}
export interface HubScreenConfig {
  activities: HubActivity[];
  devices: HubDevice[];
  mapping: HubMapping;
  remote: HubRemoteConfig;
  /** custom icons by the hub's file name (activity_8.png), base64 PNG */
  customIcons: Record<string, string>;
}

export type EliteView = "activities" | "commands" | "house" | "device" | "settings";

export interface RenderState {
  view: EliteView;
  select?: number;
  active?: string; // the remote's activity id (remoteActivityId)
  theme?: string;
  layout?: string;
  screenLayout?: string;
  battery?: number;
  minutes?: number;
  houseOn?: string[]; // keys of the Home items whose entity is on
}
type Module = { readonly __module: unique symbol };
type Hit = { activity: string } | { device: number } | null | undefined;
interface PreviewApi {
  loadRenderer(): Promise<Module>;
  STOCK_ASSET_DIR: string;
  fetchTar(url: string): Promise<Uint8Array>;
  writeTar(m: Module, tar: Uint8Array, prefix: string, strip: number): number;
  writeRemoteConfig(m: Module, c: { activities: HubActivity[]; devices: HubDevice[]; remoteMap: HubMapping; customIcons: Record<string, Uint8Array> }): unknown;
  render(m: Module, canvas: HTMLCanvasElement, s: RenderState): { listTop: number; homePageSize: number };
  loadTheme(m: Module, name: string): Promise<boolean>;
  hitTest(m: Module, x: number, y: number): Hit;
  remoteActivityId(id: string): string;
  iconKeywords(m: Module): string[];
  keywordIconUrl(m: Module, keyword: string, theme: string): Promise<string>;
}

export interface Renderer {
  draw(canvas: HTMLCanvasElement, config: HubScreenConfig, state: RenderState): Promise<{ themeMissing: string | null }>;
  hit(x: number, y: number): Hit;
  remoteActivityId(id: string): string;
  /** the icon keywords an activity's icon can name, in the remote's type order */
  keywords(): string[];
  /** the image the remote draws for a keyword in a theme */
  keywordIcon(keyword: string, theme: string): Promise<string>;
}

let loading: Promise<Renderer> | null = null;

/** One renderer per page: the WebAssembly module, the hub's stock icons and the loaded
 * themes are shared. Without the icons the preview would draw other icons than the
 * Elite, so a missing archive fails the preview. */
export function loadRenderer(): Promise<Renderer> {
  loading ??= (async () => {
    const url = new URL(`${BASE}remote_preview.js?v=${RENDER_BUILD}`, location.origin).href;
    const api = (await import(/* @vite-ignore */ url)) as PreviewApi;
    const [module, icons] = await Promise.all([api.loadRenderer(), api.fetchTar(ICON_ARCHIVE)]);
    api.writeTar(module, icons, api.STOCK_ASSET_DIR, 1); // the archive's top folder is "icons/"
    return {
      async draw(canvas, config, state) {
        const theme = config.remote.theme || "classic";
        const loaded = await api.loadTheme(module, theme);
        const customIcons = Object.fromEntries(Object.entries(config.customIcons).map(([name, b64]) =>
          [name, Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))]));
        api.writeRemoteConfig(module, { activities: config.activities, devices: config.devices, remoteMap: config.mapping, customIcons });
        api.render(module, canvas, {
          ...state,
          theme: loaded ? theme : "classic",
          layout: config.remote.layout || "theme",
          screenLayout: config.remote.screenLayout || "list",
        });
        return { themeMissing: loaded ? null : theme };
      },
      hit: (x, y) => api.hitTest(module, x, y),
      remoteActivityId: (id) => api.remoteActivityId(id),
      keywords: () => api.iconKeywords(module),
      async keywordIcon(keyword, theme) {
        const loaded = await api.loadTheme(module, theme);
        return api.keywordIconUrl(module, keyword, loaded ? theme : "classic");
      },
    };
  })();
  loading.catch(() => (loading = null));
  return loading;
}
