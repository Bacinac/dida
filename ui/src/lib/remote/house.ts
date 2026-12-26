// A Home item of the Elite (the mapping's "house" list) made from a DIDA entity.
import type { Device } from "#lib/store.svelte.js";
import type { HubHouseItem } from "./renderer.js";

/** As the hub's RF_HOUSE_MAX and harmony_hub.HOUSE_MAX. */
export const HOUSE_MAX = 16;
const KEY_LEN = 8;
// A gate or a door opens on a held press, so a brush of the screen opens nothing.
const HELD = /gate|door|garage|kapij|vrat|garaž/i;

/** A key the remote and the hub know the item by: up to 8 letters, digits, - or _,
 * taken from the entity id and unique among `taken`. */
export function houseKey(entityId: string, taken: string[]): string {
  const base = (entityId.split(":").pop() ?? "").replace(/[^A-Za-z0-9_-]/g, "").slice(0, KEY_LEN) || "item";
  if (!taken.includes(base)) return base;
  for (let n = 2; ; n++) {
    const count = String(n);
    const key = base.slice(0, KEY_LEN - count.length) + count;
    if (!taken.includes(key)) return key;
  }
}

/** A helper an automation resets (virtual:…) is turned on; anything else toggles. */
const houseCommand = (d: Device): "turn_on" | "toggle" => (d.adapter === "virtual" ? "turn_on" : "toggle");

/** The item for entity `d`; `was` keeps its key, label and icon when the entity is changed. */
export function houseItem(d: Device, taken: string[], was?: HubHouseItem): HubHouseItem {
  const item: HubHouseItem = {
    action: "dida_event",
    item: was?.item ?? houseKey(d.entityId, taken),
    label: was?.label.trim() ? was.label : d.name.slice(0, 39),
    entity: d.entityId,
    command: houseCommand(d),
  };
  if (was?.icon) item.icon = was.icon;
  if (was ? was.hold : HELD.test(`${d.entityId} ${d.name}`)) item.hold = true;
  return item;
}
