// The Elite's hardware keys by the names the hub maps them under, grouped the way
// they sit on the remote, and what the page shows on each.
import type { MessageKey } from "#lib/i18n/index.js";
import type { HubAction, HubButtons, HubDevice, HubScreenButton } from "./renderer.js";

export interface KeyGroup { key: MessageKey; keys: string[]; cols: number }

export const KEY_GROUPS: readonly KeyGroup[] = [
  { key: "remote.keys.gMenu", keys: ["Menu", "Exit", "Info", "Guide", "Dvr", "Back"], cols: 3 },
  { key: "remote.keys.gNav", keys: ["", "DirectionUp", "", "DirectionLeft", "Select", "DirectionRight", "", "DirectionDown", ""], cols: 3 },
  { key: "remote.keys.gVolume", keys: ["VolumeUp", "VolumeMute", "ChannelUp", "VolumeDown", "", "ChannelDown"], cols: 3 },
  { key: "remote.keys.gColour", keys: ["Red", "Green", "Yellow", "Blue"], cols: 4 },
  { key: "remote.keys.gTransport", keys: ["Rewind", "Play", "FastForward", "Record", "Pause", "Stop"], cols: 3 },
  { key: "remote.keys.gNumbers", keys: ["Number1", "Number2", "Number3", "Number4", "Number5", "Number6", "Number7", "Number8", "Number9", "NumberPlus", "Number0", ""], cols: 3 },
];

// U+FE0E asks for the text glyph: without it ◀ ▶ ↩ come out as colour emoji.
const TEXT = "\uFE0E";
const FACE: Record<string, string> = {
  DirectionUp: "▲", DirectionDown: "▼", DirectionLeft: `◀${TEXT}`, DirectionRight: `▶${TEXT}`, Select: "OK",
  VolumeUp: "VOL +", VolumeDown: "VOL −", VolumeMute: "MUTE", ChannelUp: "CH +", ChannelDown: "CH −",
  Rewind: `◀${TEXT}◀${TEXT}`, Play: `▶${TEXT}`, FastForward: `▶${TEXT}▶${TEXT}`, Record: "●", Pause: "❚❚", Stop: "■",
  NumberPlus: "+", Back: `↩${TEXT}`,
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
