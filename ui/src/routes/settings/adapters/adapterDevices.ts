// What an adapter's card knows about the things that report through it: its
// devices grouped by device_key, the noun it counts them by, and which of them
// are not devices at all (a calendar, a tunnel route) and so take no type, room
// or removal.
import { devices, type Device } from "#lib/store.svelte.js";
import { adapterLabel, capRank } from "#lib/capabilities.js";
import { plural } from "#lib/kit/index.js";
import { groupDevices } from "#lib/devices.js";
import { record } from "#lib/json.js";

export interface DeviceGroup { key: string; name: string; fields: Device[] }

const cmp = (a: string, b: string) => a.localeCompare(b, "hr", { sensitivity: "base" });

export function adapterDevices(adapter: string): DeviceGroup[] {
  const groups = new Map<string, DeviceGroup>();
  for (const d of devices.list) {
    if (d.adapter !== adapter) continue;
    const key = d.deviceKey ?? d.entityId;
    const group = groups.get(key) ?? { key, name: "", fields: [] };
    groups.set(key, group);
    group.fields.push(d);
  }
  for (const g of groups.values()) {
    g.name = groupDevices(g.fields)[0]?.name ?? "";
    g.fields.sort((a, b) => cmp(a.name, b.name));
  }
  return [...groups.values()].sort((a, b) => cmp(a.name, b.name));
}

// What an adapter counts. A thing that is not a device is listed for its fields
// but has no type, no room and no Remove: deleting a calendar or a tunnel route
// here would only make the adapter publish it again.
type Noun = "adapter" | "device" | "camera" | "calendar" | "route" | "destination" | "speaker" | "person" | "item";
const NOUNS: Record<string, Noun> = {
  frigate: "camera", baba: "camera",
  calendar: "calendar", cloudflare: "route", notify: "destination",
  announce: "speaker", presence: "person", astro: "item", contacts: "item",
};
const NOT_DEVICES = new Set<Noun>(["calendar", "route", "destination", "speaker", "person", "item"]);

const nounOf = (adapter: string): Noun => NOUNS[adapter] ?? "device";
export const isDevice = (adapter: string): boolean => !NOT_DEVICES.has(nounOf(adapter));

export const counted = (noun: Noun, n: number): string =>
  plural(n, `adapters.count.${noun}.one`, `adapters.count.${noun}.few`, `adapters.count.${noun}.many`);
export const countOf = (adapter: string, n: number): string => counted(nounOf(adapter), n);

// The name of an adapter as a person reads it: the label set on its card wins
// over the catalogue's word for it.
export const adapterName = (adapter: string, label?: string): string => label || adapterLabel(adapter);

// Metadata capabilities are companions (option lists, a "has a screen" marker),
// never fields of their own.
const META_CAPS = new Set([
  "number_options", "enum_options", "effect_options", "source_options", "source_labels",
  "hvac_mode_options", "fan_mode_options", "vacuum_mode_options", "media_display",
]);
export const realCaps = (caps: string[]) => caps.filter((c) => !META_CAPS.has(c));

// The device's room: the area any of its entities carries.
export function deviceArea(key: string): number | null {
  return devices.list.find((x) => x.deviceKey === key && x.areaId != null)?.areaId ?? null;
}

// The device's type override; "" when its entities disagree (a mixed device is
// typed gang by gang, inside the row).
export function deviceKind(key: string): string {
  const kinds = new Set(
    devices.list.filter((x) => x.deviceKey === key || x.entityId === key)
      .map((x) => x.deviceType).filter(Boolean) as string[],
  );
  const [kind = "", ...others] = kinds;
  return others.length ? "" : kind;
}

// A "gang" drives a physical load — the thing whose type one overrides. A
// light that also exposes a Restart button is not two gangs.
const GANG_CAPS = ["on_off", "open_close", "lock", "brightness"];
export const isGang = (f: Device) => realCaps(f.capabilities).some((c) => GANG_CAPS.includes(c));

// The field's rank is its most actuator-like capability, so switches stand
// before momentary buttons.
export function fieldRank(f: Device): number {
  const caps = realCaps(f.capabilities);
  return caps.length ? Math.min(...caps.map(capRank)) : Number.MAX_SAFE_INTEGER;
}

// The room a name points at, by a room's own name first and its kind second
// ("living-room-light" → the living room).
export function suggestAreaId(name: string | null): number | null {
  if (!name) return null;
  const n = name.toLowerCase();
  return devices.areas.find((a) => a.name && n.includes(a.name.toLowerCase()))?.id
    ?? devices.areas.find((a) => a.kind && n.includes(a.kind.toLowerCase()))?.id
    ?? null;
}

// A camera's location, from its descriptor's `site`, slugged the way the api
// keys a record (dida_core.slug), so a camera finds its location by key.
export const siteKey = (name: string): string =>
  name.trim().toLowerCase().replace(/[^a-z0-9_-]+/g, "_").replace(/^_+|_+$/g, "");

export function cameraSite(g: DeviceGroup): string {
  for (const f of g.fields) {
    const v = f.caps.camera?.value;
    if (typeof v === "string") {
      try {
        const site = record(JSON.parse(v))?.site;
        return typeof site === "string" ? site : "";
      } catch { /* a broken descriptor has no site */ }
    }
  }
  return "";
}
