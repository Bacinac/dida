import { describe, expect, it } from "vitest";
import type { Device } from "#lib/store.svelte.js";
import { houseItem, houseKey } from "./house.js";

const dev = (entityId: string, name: string, adapter: string) => ({ entityId, name, adapter }) as Device;

describe("Home items", () => {
  it("keys an item by its entity, 8 characters, unique", () => {
    expect(houseKey("virtual:car_gate", [])).toBe("car_gate");
    expect(houseKey("virtual:pedestrian_gate", [])).toBe("pedestri");
    expect(houseKey("virtual:pedestrian_gate", ["pedestri"])).toBe("pedestr2");
    expect(houseKey("shelly:a.b c", [])).toBe("abc");
    expect(houseKey("x:", [])).toBe("item");
  });
  it("turns a helper on, toggles a light, holds a gate", () => {
    const gate = houseItem(dev("virtual:car_gate", "Kapija auto", "virtual"), []);
    expect(gate).toEqual({ action: "dida_event", item: "car_gate", label: "Kapija auto", entity: "virtual:car_gate", command: "turn_on", hold: true });
    const lamp = houseItem(dev("shelly:salon", "Salon", "shelly"), []);
    expect(lamp.command).toBe("toggle");
    expect(lamp.hold).toBeUndefined();
  });
  it("keeps key, label, icon and hold when the entity changes", () => {
    const was = { action: "dida_event" as const, item: "l1", label: "Moje", icon: "bulb.png", hold: true, entity: "a:b", command: "toggle" as const };
    expect(houseItem(dev("virtual:big_screen", "Platno", "virtual"), [], was))
      .toEqual({ action: "dida_event", item: "l1", label: "Moje", icon: "bulb.png", hold: true, entity: "virtual:big_screen", command: "turn_on" });
  });
});
