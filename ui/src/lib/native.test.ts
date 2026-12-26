import { afterEach, describe, expect, it, vi } from "vitest";
import { NativeClient, nativeMatches } from "./native";
import { need } from "./need";

/** The app's side of the bridge: what the client posted, and a reply from the app. */
function fakeApp() {
  const transport = { postMessage: vi.fn<(data: string) => void>(), onmessage: null as ((event: { data: string }) => void) | null };
  const sent = (n: number) => (JSON.parse(need(transport.postMessage.mock.calls[n], `request ${n}`)[0]) as { id: unknown }).id;
  const reply = (data: string) => { need(transport.onmessage, "the client's listener")({ data }); };
  return { transport, sent, reply };
}

const A = { provisioned: true, userId: "1", origin: "https://home.example" };

describe("native provisioning identity", () => {
  it("requires the authenticated user's stable ID", () => {
    expect(nativeMatches(A, "1", A.origin)).toBe(true);
    expect(nativeMatches(A, "2", A.origin)).toBe(false);
    expect(nativeMatches(A, undefined, A.origin)).toBe(false);
  });

  it("does not reuse another instance's provisioning, including a different port", () => {
    expect(nativeMatches(A, "1", "https://cabin.example")).toBe(false);
    expect(nativeMatches(A, "1", "https://home.example:8443")).toBe(false);
  });

  it("requires complete active provisioning", () => {
    expect(nativeMatches({ ...A, provisioned: false }, "1", A.origin)).toBe(false);
    expect(nativeMatches({ ...A, userId: null }, "1", A.origin)).toBe(false);
    expect(nativeMatches(null, "1", A.origin)).toBe(false);
  });
});

afterEach(() => vi.useRealTimers());

describe("native messaging", () => {
  it("matches replies to concurrent requests and rejects native errors", async () => {
    const { transport, sent, reply } = fakeApp();
    const bridge = new NativeClient(transport);
    const version = bridge.appVersion();
    const status = bridge.status();
    reply(JSON.stringify({ id: sent(1), result: { provisioned: true } }));
    reply(JSON.stringify({ id: sent(0), result: "v1.0.17" }));
    expect(await version).toBe("v1.0.17");
    expect(await status).toEqual({ provisioned: true });
    const update = bridge.checkUpdate();
    reply(JSON.stringify({ id: sent(2), error: "install unavailable" }));
    await expect(update).rejects.toThrow("install unavailable");
  });

  it("bounds a missing reply and clears requests on invalid JSON", async () => {
    vi.useFakeTimers();
    const { transport, reply } = fakeApp();
    const bridge = new NativeClient(transport);
    const first = expect(bridge.status()).rejects.toThrow("Native request timed out");
    await vi.advanceTimersByTimeAsync(10_000);
    await first;
    const second = expect(bridge.appVersion()).rejects.toThrow("Invalid native response");
    reply("broken");
    await second;
    expect(vi.getTimerCount()).toBe(0);
  });
});
