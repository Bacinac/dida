// Every API call ends, and ends in words a person can read: a hung connection hits
// the deadline, a dead server says so, and a failed call never shows "HTTP 502".
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, Unauthorized } from "#lib/api.js";
import { on } from "svelte/events";
import { i18n } from "#lib/kit/index.js";
import { need } from "#lib/need.js";

function serve(status: number, body = "") {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(body || null, { status })));
}

/** A server that never answers: the request ends only when it is cancelled, as the
 *  browser's own does. `seen` is handed the request's signal. */
function hang(seen?: (signal: AbortSignal) => void) {
  vi.stubGlobal("fetch", (_url: string, init: RequestInit) => {
    const signal = need(init.signal, "the request's signal");
    seen?.(signal);
    return new Promise((_, reject) => {
      const fail = () => { reject(signal.reason as Error); };
      if (signal.aborted) fail();
      else on(signal, "abort", fail, { once: true });
    });
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  i18n.locale = "hr";
});

describe("the API client", () => {
  it("gives up on a server that never answers", async () => {
    vi.spyOn(AbortSignal, "timeout").mockReturnValue(AbortSignal.abort(new DOMException("", "TimeoutError")));
    hang();
    await expect(api.health()).rejects.toThrow("Poslužitelj ne odgovara.");
  });

  it("says the server is unreachable instead of 'Failed to fetch'", async () => {
    vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
    await expect(api.health()).rejects.toThrow("Poslužitelj nije dostupan.");
  });

  it("names a bare failure by its status, in the active language", async () => {
    serve(502);
    await expect(api.health()).rejects.toThrow("Zahtjev nije uspio (502).");
    i18n.locale = "en";
    await expect(api.deleteDevice("x")).rejects.toThrow("The request failed (502).");
  });

  it("passes the server's own explanation on", async () => {
    serve(409, JSON.stringify({ detail: "device is busy" }));
    await expect(api.restoreDevice("x")).rejects.toThrow("device is busy");
  });

  it("turns a lapsed session into Unauthorized for the auth guard", async () => {
    serve(401);
    await expect(api.me()).rejects.toBeInstanceOf(Unauthorized);
  });
});

describe("assistant cancellation", () => {
  it("passes the caller's cancellation to the pending request", async () => {
    const controller = new AbortController();
    let signal!: AbortSignal;
    hang((s) => (signal = s));
    const turn = api.askAssistant("question", [], undefined, controller.signal);
    controller.abort();
    expect(signal.aborted).toBe(true);
    await expect(turn).rejects.toMatchObject({ name: "AbortError" });
  });

  it("does not report a buffered old tool event after cancellation", async () => {
    const controller = new AbortController();
    const onTool = vi.fn();
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    vi.stubGlobal("fetch", () => Promise.resolve(new Response(new ReadableStream<Uint8Array>({
      start(source) { stream = source; },
    }), { status: 200 })));
    const turn = api.askAssistant("question", [], onTool, controller.signal);
    await Promise.resolve();
    await Promise.resolve();
    controller.abort();
    stream.enqueue(new TextEncoder().encode('data: {"type":"tool","name":"send_command"}\n\n'));
    stream.close();
    await expect(turn).rejects.toMatchObject({ name: "AbortError" });
    expect(onTool).not.toHaveBeenCalled();
  });
});

it("cancels the replay transport when the caller closes the window", async () => {
  const controller = new AbortController();
  let signal!: AbortSignal;
  hang((s) => (signal = s));
  const bundle = api.replayBundle(0, 1000, ["mqtt:light"], controller.signal);
  controller.abort();
  expect(signal.aborted).toBe(true);
  await expect(bundle).rejects.toMatchObject({ name: "AbortError" });
});
