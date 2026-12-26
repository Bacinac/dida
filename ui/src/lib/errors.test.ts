import { describe, expect, it } from "vitest";
import { ApiError, i18n } from "#lib/kit/index.js";
import { en } from "#lib/i18n/en.js";
import { hr } from "#lib/i18n/hr.js";
import { errText, Refused, refused } from "#lib/errors.js";

const answer = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("a refusal of the api", () => {
  it("is worded from its code in the reader's language", async () => {
    i18n.locale = "hr";
    const e = await refused(answer(404, { detail: "entity.not_found", params: {} }));
    expect(e).toBeInstanceOf(Refused);
    expect(e.message).toBe(hr["err.entity.not_found"]);
    expect(e instanceof Refused && e.code).toBe("entity.not_found");
    i18n.locale = "en";
    expect(errText("entity.not_found")).toBe(en["err.entity.not_found"]);
  });

  it("carries its values into the sentence", async () => {
    i18n.locale = "en";
    const e = await refused(answer(422, { detail: "hub.icon_too_big", params: { size: 70000, max: 65536 } }));
    expect(e.message).toBe("The icon is 70,000 bytes; the Elite takes at most 65,536.");
    expect(e.message).not.toContain("{");
  });

  it("passes on a sentence that has no code", async () => {
    const e = await refused(answer(409, { detail: "device is busy" }));
    expect(e).toBeInstanceOf(ApiError);
    expect(e).not.toBeInstanceOf(Refused);
    expect(e.message).toBe("device is busy");
    expect(errText("no.such_code")).toBeNull();
  });
});
