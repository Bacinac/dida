// Which living-room source is live, and what picking one does. Harmony reports the
// activity it last started, not what the amplifier listens to: OPUS switching the
// Marantz to the Shield for a film left Harmony on ZEN, the hub showed the radio as
// playing, and play fed a DAC nobody was listening to.
import { beforeEach, describe, expect, it, vi } from "vitest";
import { need } from "#lib/need.js";

const api = { sendCommand: vi.fn() };
vi.mock("#lib/api.js", () => ({ api, stateWs: vi.fn(), Unauthorized: class Unauthorized extends Error {} }));
vi.mock("#lib/auth.svelte.js", () => ({ auth: { user: null } }));
vi.mock("#lib/translations.svelte.js", () => ({ tr: (s: string) => s, translations: { load: vi.fn() } }));

const { devices } = await import("#lib/store.svelte.js");
const { resolvedSources, selectSource } = await import("#lib/mediaSources.js");

const ZEN = {
  key: "zen", label: "MUSIC", kind: "player", remote: "harmony:hub", activity: "1",
  avr: "denon:marantz_main", avr_input: "MUSIC", player: "opus:dac", nowplaying: "opus:dac",
};
const SHIELD = {
  key: "shield", label: "SHIELD", kind: "activity", remote: "harmony:hub",
  activity: "4", avr: "denon:marantz_main",
};

const HUB_IDS = JSON.stringify(["4", "1", "-1"]);
const HUB_NAMES = JSON.stringify({ "4": "SHIELD TV", "1": "MUSIC", "-1": "PowerOff" });

function seed(entityId: string, caps: Record<string, unknown>, reachable = true) {
  devices.byId[entityId] = {
    entityId, rawName: entityId, name: entityId, label: null, adapter: entityId.split(":")[0],
    deviceKey: null, hasOwnName: true, areaId: null, exposed: true, hiddenCaps: [], reachable,
    caps: Object.fromEntries(Object.entries(caps).map(([k, v]) => [k, { value: v, unit: null, updatedAt: 1 }])),
  } as never;
}

function house(harmony: string, amp: { on: boolean; input: string }, dac: string) {
  seed("harmony:hub", { source: harmony, source_options: HUB_IDS, source_labels: HUB_NAMES });
  seed("denon:marantz_main", { on_off: amp.on, source: amp.input });
  seed("opus:dac", { media_transport: dac });
}

const source = (key: string) => need(resolvedSources(17).find((s) => s.src.key === key), `the source ${key}`);
const active = (key: string) => source(key).active;

beforeEach(() => {
  devices.byId = {};
  devices.areas = [{ id: 17, name: "Living Room", media_config: { sources: [ZEN, SHIELD] } }] as never;
  api.sendCommand.mockReset().mockResolvedValue(undefined);
});

describe("which living-room source is live", () => {
  it("Harmony still on ZEN while the amp listens to the Shield is not the radio", () => {
    house("1", { on: true, input: "SHIELD" }, "playing");
    expect(active("zen")).toBe(false);
  });

  it("Harmony on ZEN with the amp on MUSIC is the radio, playing or not", () => {
    house("1", { on: true, input: "MUSIC" }, "stopped");
    expect(active("zen")).toBe(true);
  });

  it("the amp on MUSIC with the DAC playing is the radio whatever Harmony says", () => {
    house("-1", { on: true, input: "MUSIC" }, "playing");
    expect(active("zen")).toBe(true);
  });

  it("the amp on MUSIC with nothing playing is not the radio when Harmony is elsewhere", () => {
    house("-1", { on: true, input: "MUSIC" }, "stopped");
    expect(active("zen")).toBe(false);
  });

  it("a source that declares no input still follows Harmony", () => {
    house("4", { on: true, input: "MUSIC" }, "stopped");
    expect(active("shield")).toBe(true);
  });
});

describe("an activity the hub no longer has", () => {
  it("is missing, not quietly inactive", () => {
    house("-1", { on: false, input: "MUSIC" }, "stopped");
    devices.areas = [{ id: 17, name: "Living Room", media_config: { sources: [ZEN, SHIELD, { ...SHIELD, key: "ps5", activity: "9" }] } }] as never;
    const missing = Object.fromEntries(resolvedSources(17).map((s) => [s.src.key, s.missing]));
    expect(missing).toEqual({ zen: false, shield: false, ps5: true });
  });
});

describe("picking a source", () => {
  it("routes the amp to the declared input, not only the Harmony activity", async () => {
    house("1", { on: true, input: "SHIELD" }, "playing");
    await selectSource(source("zen"));
    expect(api.sendCommand.mock.calls.map(([c]): unknown => c)).toEqual([
      { entity_id: "harmony:hub", capability: "source", command: "set_source", args: { value: "1" } },
      { entity_id: "denon:marantz_main", capability: "on_off", command: "turn_on" },
      { entity_id: "denon:marantz_main", capability: "source", command: "set_source", args: { value: "MUSIC" } },
    ]);
  });

  it("turning a player source on resumes the player it paused when turned off", async () => {
    house("-1", { on: false, input: "MUSIC" }, "stopped");
    await selectSource(source("zen"));
    expect(api.sendCommand.mock.calls.at(-1)?.[0]).toEqual(
      { entity_id: "opus:dac", capability: "media_transport", command: "play" },
    );
  });

  // 28 Dec, the emergency install holding the house: the DAC stayed on the machine
  // that fell, and every press sent it an order nobody was there to take.
  it("a player nobody answers for is routed but not asked to play", async () => {
    house("-1", { on: false, input: "MUSIC" }, "stopped");
    seed("opus:dac", { media_transport: "stopped" }, false);
    await selectSource(source("zen"));
    expect(api.sendCommand.mock.calls.map(([c]): unknown => (c as { entity_id: string }).entity_id)).toEqual([
      "harmony:hub", "denon:marantz_main", "denon:marantz_main",
    ]);
  });

  it("a source without a declared input leaves the amp to Harmony", async () => {
    house("-1", { on: false, input: "MUSIC" }, "stopped");
    await selectSource(source("shield"));
    expect(api.sendCommand.mock.calls.map(([c]): unknown => c)).toEqual([
      { entity_id: "harmony:hub", capability: "source", command: "set_source", args: { value: "4" } },
    ]);
  });
});
