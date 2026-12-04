// The keys of each remote model by the names the hub maps them under, laid out the way
// they sit on that remote, and what the page shows on each.
import type { MessageKey } from "#lib/i18n/index.js";
import type { HubAction, HubButtons, HubDevice, HubScreenButton } from "./renderer.js";

/** A run of key rows; "" leaves a cell empty. */
export interface KeySection { label?: MessageKey; rows: string[][] }

/** Keys drawn where they sit on the remote but bound by the remote itself, not per activity. */
export const FIXED_KEYS: ReadonlySet<string> = new Set(["PowerOffActivity", "Activities", "Devices"]);

// The number keys reach the hub from the number pad on the screen.
const NUMBER_PAD: KeySection = {
  label: "remote.keys.gNumbers",
  rows: [["Number1", "Number2", "Number3"], ["Number4", "Number5", "Number6"], ["Number7", "Number8", "Number9"], ["NumberPlus", "Number0", ""]],
};

// Top to bottom as on the Elite (the 950 is the same remote): Off above the screen, the two
// touch keys below it, then playback, the D-pad between the volume and channel rockers,
// DVR, Guide and Info, the colours, and the lights and plugs around the dimmer.
const ELITE: readonly KeySection[] = [
  {
    rows: [
      ["", "", "PowerOffActivity"],
      ["Activities", "Devices"],
      ["Rewind", "Play", "FastForward"],
      ["Record", "Pause", "Stop"],
      ["Exit", "", "Menu"],
      ["VolumeUp", "DirectionUp", "ChannelUp"],
      ["DirectionLeft", "Select", "DirectionRight"],
      ["VolumeDown", "DirectionDown", "ChannelDown"],
      ["VolumeMute", "", "Back"],
      ["Dvr", "Guide", "Info"],
      ["Red", "Green", "Yellow", "Blue"],
      ["Ha1", "RockerUp", "Ha3"],
      ["Ha2", "RockerDown", "Ha4"],
    ],
  },
  NUMBER_PAD,
];

// A remote with no layout of its own yet: its keys grouped by what they do.
const GENERIC: readonly KeySection[] = [
  { label: "remote.keys.gMenu", rows: [["Menu", "Exit", "Info"], ["Guide", "Dvr", "Back"]] },
  { label: "remote.keys.gNav", rows: [["", "DirectionUp", ""], ["DirectionLeft", "Select", "DirectionRight"], ["", "DirectionDown", ""]] },
  { label: "remote.keys.gVolume", rows: [["VolumeUp", "VolumeMute", "ChannelUp"], ["VolumeDown", "", "ChannelDown"]] },
  { label: "remote.keys.gColour", rows: [["Red", "Green", "Yellow", "Blue"]] },
  { label: "remote.keys.gTransport", rows: [["Rewind", "Play", "FastForward"], ["Record", "Pause", "Stop"]] },
  NUMBER_PAD,
];

/** The key layout of a remote by the model id the hub reports for its slot. */
export function keyLayout(model: string | null | undefined): readonly KeySection[] {
  return model === "elite" || model === "950" ? ELITE : GENERIC;
}

// U+FE0E asks for the text glyph: without it ◀ ▶ ↩ come out as colour emoji.
const TEXT = "\uFE0E";
const FACE: Record<string, string> = {
  DirectionUp: "▲", DirectionDown: "▼", DirectionLeft: `◀${TEXT}`, DirectionRight: `▶${TEXT}`, Select: "OK",
  VolumeUp: "VOL +", VolumeDown: "VOL −", VolumeMute: "MUTE", ChannelUp: "CH +", ChannelDown: "CH −",
  Rewind: `◀${TEXT}◀${TEXT}`, Play: `▶${TEXT}`, FastForward: `▶${TEXT}▶${TEXT}`, Record: "●", Pause: "❚❚", Stop: "■",
  NumberPlus: "+", Back: `↩${TEXT}`, PowerOffActivity: "OFF",
  Ha1: "LIGHT 1", Ha2: "LIGHT 2", Ha3: "PLUG 1", Ha4: "PLUG 2", RockerUp: "+", RockerDown: "−",
};

/** The key as it is printed on the remote. */
export function keyFace(key: string): string {
  return FACE[key] ?? (key.startsWith("Number") ? key.slice(6) : key.toUpperCase());
}

export function keyAction(buttons: HubButtons | undefined, key: string): HubAction | undefined {
  const a = buttons?.[key];
  return a && !Array.isArray(a) ? a : undefined;
}

export function deviceCommand(deviceId: string, command: string): HubAction {
  return { type: "command", action: "device_cmd", deviceId, command };
}

export function blankScreenButton(deviceId: string, command: string): HubScreenButton {
  return { ...deviceCommand(deviceId, command), label: "", icon: "" };
}

export function commandNames(d: HubDevice | undefined): string[] {
  return (d?.commands ?? []).map((c) => (typeof c === "string" ? c : c.name)).sort((a, b) => a.localeCompare(b, "hr"));
}
