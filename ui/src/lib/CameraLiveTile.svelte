<script lang="ts">
  // A wall tile that shows every frame the camera's detector makes. A source with
  // a frame clock (BABA) answers with the frame it has and its sequence; the tile
  // then asks for the frame after that one, and the source holds the request until
  // the detector has made it — 1–4 frames a second, faster on motion, and never
  // the same frame encoded twice. A source without one (go2rtc, Frigate) is asked
  // on a fixed rhythm. A frame is swapped in only once decoded, so a slow request
  // never blanks the tile; past STALE_MS the tile dims and says how old it is.
  // A camera the api says has no picture (`camera.no_picture`) blanks the tile and says so.
  // Out of view, behind an overlay or in a hidden tab, it asks nothing.
  import { t } from "#lib/i18n/index.js";
  import { Tag } from "#lib/kit/index.js";

  let { entityId, width, paused = false, alt = "", class: klass = "" }: {
    entityId: string; width: number; paused?: boolean; alt?: string; class?: string;
  } = $props();

  const WAIT_S = 4;
  const PACE_MS = 2500;
  const RETRY_MS = 2000;
  const STALE_MS = 8000;

  let el = $state<HTMLElement>();
  let inView = $state(false);
  let pageShown = $state(typeof document === "undefined" || !document.hidden);
  let shown = $state("");
  // When the frame on screen was taken, on this clock: receipt minus the age the
  // source reported (a source without a clock: receipt).
  let takenAt = $state(0);
  let noPicture = $state(false);
  let now = $state(Date.now());

  const active = $derived(inView && pageShown && !paused);
  const ageS = $derived(shown && takenAt ? Math.floor((now - takenAt) / 1000) : 0);
  const stale = $derived(ageS * 1000 > STALE_MS);

  $effect(() => {
    // The tile around this component is the box that scrolls in and out of view.
    const node = el?.parentElement;
    if (!node) return;
    const io = new IntersectionObserver(([e]) => { inView = e.isIntersecting; });
    io.observe(node);
    const onVis = () => { pageShown = !document.hidden; };
    document.addEventListener("visibilitychange", onVis);
    return () => { io.disconnect(); document.removeEventListener("visibilitychange", onVis); };
  });

  const sleep = (ms: number, signal: AbortSignal) => new Promise<void>((done) => {
    const id = setTimeout(done, ms);
    signal.addEventListener("abort", () => { clearTimeout(id); done(); }, { once: true });
  });
  const ageOf = (res: Response): number | null => {
    const raw = res.headers.get("x-frame-age-ms");
    const n = raw === null ? NaN : Number(raw);
    return Number.isFinite(n) ? n : null;
  };

  // The URL on screen and the one before it: the <img> may still be painting the
  // previous one when the next swap lands, so a URL is revoked one swap later.
  let held: string[] = [];
  function swap(url: string) {
    shown = url;
    held.push(url);
    while (held.length > 2) URL.revokeObjectURL(held.shift()!);
  }

  async function follow(id: string, w: number, signal: AbortSignal) {
    let seq: string | null = null;
    while (!signal.aborted) {
      let pause = 0;
      try {
        const q = new URLSearchParams({ w: String(w) });
        if (seq !== null) { q.set("after", seq); q.set("wait", String(WAIT_S)); }
        const res = await fetch(`/api/camera/${encodeURIComponent(id)}/snapshot?${q}`, { signal, cache: "no-store" });
        const age = ageOf(res);
        if (res.status === 204) {
          if (age !== null) takenAt = Date.now() - age;
          continue;
        }
        if (!res.ok) {
          const body = await res.json().catch(() => null);
          if (body?.detail === "camera.no_picture") noPicture = true;
          throw new Error(`HTTP ${res.status}`);
        }
        const url = URL.createObjectURL(await res.blob());
        const img = new Image();
        img.src = url;
        try {
          await img.decode();
        } catch (e) {
          URL.revokeObjectURL(url);
          throw e;
        }
        if (signal.aborted) { URL.revokeObjectURL(url); return; }
        swap(url);
        noPicture = false;
        takenAt = Date.now() - (age ?? 0);
        seq = res.headers.get("x-frame-seq");
        if (seq === null) pause = PACE_MS;
      } catch {
        if (signal.aborted) return;
        pause = RETRY_MS;
      }
      if (pause) await sleep(pause, signal);
    }
  }

  $effect(() => {
    if (!active) return;
    const ctl = new AbortController();
    void follow(entityId, width, ctl.signal);
    const tick = setInterval(() => { now = Date.now(); }, 1000);
    return () => { ctl.abort(); clearInterval(tick); };
  });

  $effect(() => () => { for (const u of held) URL.revokeObjectURL(u); held = []; });
</script>

<span bind:this={el} hidden></span>
{#if noPicture}
  <div class="{klass} aspect-video bg-black"></div>
  <div class="pointer-events-none absolute left-1/2 top-1/2 z-[6] -translate-x-1/2 -translate-y-1/2">
    <Tag onpicture tone="err">{t("cameras.noPicture")}</Tag>
  </div>
{:else if shown}
  <img src={shown} {alt} draggable="false" class="{klass} transition-opacity {stale ? 'opacity-50' : ''}" />
  {#if stale}
    <div class="pointer-events-none absolute left-1/2 top-1/2 z-[6] -translate-x-1/2 -translate-y-1/2">
      <Tag onpicture tone="warn">{t("cameras.frameAge", { n: ageS })}</Tag>
    </div>
  {/if}
{:else}
  <!-- aspect-video keeps an auto-height tile from collapsing to 0 before the first
       frame; a sized tile (h-full) overrides it, so fixed grids are unaffected. -->
  <div class="{klass} aspect-video bg-black"></div>
{/if}
