// The remote page opens a new rule on the activity's edge; the rule page has to read
// back exactly the trigger the link names, the activity by id, never by its name.
import { describe, expect, it } from "vitest";
import { need } from "#lib/need.js";
import { activityRuleLink, readRuleLink } from "#lib/remote/links.js";

const read = (href: string) => readRuleLink(new URL(href, "http://x").searchParams);

describe("a new rule from the remote page", () => {
  it("turning on fires on the switch to the activity", () => {
    expect(read(activityRuleLink("4", "SHIELD TV", "on"))).toEqual({
      entity_id: "harmony:hub", capability: "source", from: "", to: "4", name: expect.stringContaining("SHIELD TV") as string,
    });
  });

  it("turning off fires on the switch away from it", () => {
    const link = need(read(activityRuleLink("3", "SERVER", "off")), "the rule the link names");
    expect([link.from, link.to]).toEqual(["3", ""]);
  });

  it("a plain rule page address opens no editor", () => {
    expect(read("/automations?q=SHIELD")).toBeNull();
    expect(read("/automations?entity=harmony:hub&capability=source")).toBeNull();
  });
});
