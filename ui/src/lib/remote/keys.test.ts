import { describe, expect, it } from "vitest";
import { FIXED_KEYS, keyFace, keyLayout } from "./keys.js";

const body = (model: string) => keyLayout(model).body.flatMap((s) => s.rows.flat()).filter(Boolean);

describe("keyLayout", () => {
  it("lays out every hard key the Elite sends, and its number keys on the screen", () => {
    for (const k of ["PowerOffActivity", "Menu", "Exit", "Info", "Guide", "Dvr", "Back", "Select", "VolumeMute",
      "ChannelUp", "ChannelDown", "Play", "Pause", "Record", "Stop", "Rewind", "FastForward",
      "Red", "Green", "Yellow", "Blue", "Ha1", "Ha2", "Ha3", "Ha4", "RockerUp", "RockerDown"]) {
      expect(body("elite"), k).toContain(k);
    }
    expect(body("elite").some((k) => k.startsWith("Number"))).toBe(false);
    expect(keyLayout("elite").pad?.rows.flat()).toContain("Number5");
  });

  it("gives the 950 the Elite's layout and an unknown remote the grouped one with its number keys", () => {
    expect(keyLayout("950")).toEqual(keyLayout("elite"));
    expect(keyLayout("unknown").body).not.toBe(keyLayout("elite").body);
    expect(keyLayout(undefined)).toEqual(keyLayout("unknown"));
    expect(keyLayout("unknown").pad).toBeUndefined();
    expect(body("unknown")).toContain("Number5");
  });

  it("splits every row evenly over twelve columns and names each key", () => {
    for (const m of ["elite", "unknown"]) {
      const { body: secs, pad } = keyLayout(m);
      for (const sec of [...secs, ...(pad ? [pad] : [])]) for (const row of sec.rows) expect(12 % row.length).toBe(0);
      for (const k of body(m)) expect(keyFace(k)).not.toBe("");
    }
    expect(FIXED_KEYS.has("PowerOffActivity")).toBe(true);
  });
});
