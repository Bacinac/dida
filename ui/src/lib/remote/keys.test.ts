import { describe, expect, it } from "vitest";
import { FIXED_KEYS, keyFace, keyLayout } from "./keys.js";

const keys = (model: string) => keyLayout(model).flatMap((s) => s.rows.flat()).filter(Boolean);

describe("keyLayout", () => {
  it("lays out every hard key the Elite sends, and no number keys on its body", () => {
    const body = keyLayout("elite")[0].rows.flat();
    for (const k of ["PowerOffActivity", "Menu", "Exit", "Info", "Guide", "Dvr", "Back", "Select", "VolumeMute",
      "ChannelUp", "ChannelDown", "Play", "Pause", "Record", "Stop", "Rewind", "FastForward",
      "Red", "Green", "Yellow", "Blue", "Ha1", "Ha2", "Ha3", "Ha4", "RockerUp", "RockerDown"]) {
      expect(body, k).toContain(k);
    }
    expect(body.some((k) => k.startsWith("Number"))).toBe(false);
    expect(keys("elite")).toContain("Number5");
  });

  it("gives the 950 the Elite's layout and an unknown remote the grouped one", () => {
    expect(keyLayout("950")).toBe(keyLayout("elite"));
    expect(keyLayout("unknown")).not.toBe(keyLayout("elite"));
    expect(keyLayout(undefined)).toBe(keyLayout("unknown"));
  });

  it("splits every row evenly over twelve columns and names each key", () => {
    for (const m of ["elite", "unknown"]) {
      for (const sec of keyLayout(m)) for (const row of sec.rows) expect(12 % row.length).toBe(0);
      for (const k of keys(m)) expect(keyFace(k)).not.toBe("");
    }
    expect(FIXED_KEYS.has("PowerOffActivity")).toBe(true);
  });
});
