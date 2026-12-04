import { describe, expect, it } from "vitest";
import { isSetRef, loadSetIcons, searchSetIcons, setIconFile } from "./iconSets.js";

describe("icon sets", async () => {
  const icons = await loadSetIcons();

  it("packs both sets, every icon a black SVG under a name the hub files", () => {
    const refs = new Set(icons.map((i) => i.ref));
    expect(refs.has("ph-garage")).toBe(true);
    expect(refs.has("ms-garage_door")).toBe(true);
    expect(icons.filter((i) => i.ref.startsWith("ph-")).length).toBeGreaterThan(1000);
    expect(icons.filter((i) => i.ref.startsWith("ms-")).length).toBeGreaterThan(3000);
    for (const i of icons) {
      expect(isSetRef(i.ref), i.ref).toBe(true);
      // DIDA's icon draft names (custom_<name>.png) take 48 characters, the hub's files 63
      expect(setIconFile(i.ref).length, i.ref).toBeLessThanOrEqual("custom_".length + 48 + ".png".length);
      expect(i.svg).toMatch(/^<svg [^>]*fill="#000">.*<\/svg>$/s);
    }
  });

  it("finds the name first, then names that start with it, then words and tags", () => {
    const garage = searchSetIcons(icons, "garage").map((i) => i.ref);
    expect(garage.slice(0, 2)).toEqual(["ph-garage", "ms-garage"]);
    expect(garage).toContain("ms-garage_door");
    expect(searchSetIcons(icons, "door garage").map((i) => i.ref)).toContain("ms-garage_door");
    expect(searchSetIcons(icons, "Garage-Door").map((i) => i.ref)[0]).toBe("ms-garage_door");
    expect(searchSetIcons(icons, "   ")).toEqual([]);
    expect(searchSetIcons(icons, "a", 5)).toHaveLength(5);
  });

  it("tells a set icon from a keyword or an upload", () => {
    expect(isSetRef("ph-lightbulb")).toBe(true);
    expect(isSetRef("light")).toBe(false);
    expect(isSetRef("activity_8")).toBe(false);
    expect(isSetRef(undefined)).toBe(false);
  });
});
