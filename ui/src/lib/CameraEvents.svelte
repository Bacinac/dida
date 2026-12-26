<script lang="ts">
  // A camera's recorded detections as a grid of crops under one heading per day,
  // filtered by what was seen, who (where the archive recognises people) and up
  // to which day; older pages load on request. A tile opens the evidence: the
  // recorded clip, or the still where the recording is gone.
  import { devices } from "#lib/store.svelte.js";
  import { api, type CameraEvent } from "#lib/api.js";
  import { Button, Heading, Input, Picks, Select, Tag, toasts, follow } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import { clock, dateTime, isoDate, longDay } from "#lib/dt.js";
  import { errMsg } from "#lib/errors.js";

  type Kind = "" | "person" | "vehicle" | "animal";
  let { id, name, site = "", kind: firstKind = "", onclose }: {
    id: string; name: string; site?: string; kind?: Kind; onclose: () => void;
  } = $props();

  const PAGE = 60;

  // svelte-ignore state_referenced_locally (the kind the wall opened with; the pills own it after that)
  let kind = $state<Kind>(firstKind);
  let person = $state("");
  let day = $state("");
  let list = $state<CameraEvent[]>([]);
  let loading = $state(false);
  let more = $state(false);
  let open = $state<number | null>(null);

  // People the archive knows: BABA mirrors each recognised identity under the
  // camera that saw it as `<camera>:person:<gid>`, and the gid is global.
  const recognises = $derived(id.startsWith("baba:"));
  const people = $derived.by(() => {
    if (!recognises) return [];
    const byGid = new Map<string, string>();
    for (const d of devices.list) {
      const gid = /^baba:[^:]+:person:(.+)$/.exec(d.entityId)?.[1];
      if (gid !== undefined && !byGid.has(gid)) byGid.set(gid, d.name);
    }
    return [...byGid].map(([value, label]) => ({ value, label }))
      .sort((a, b) => a.label.localeCompare(b.label, "hr", { sensitivity: "base" }));
  });

  const kindPicks = $derived([
    { key: "all", label: t("cameras.kindAll") },
    { key: "person", label: t("objclass.person") },
    { key: "vehicle", label: t("objclass.vehicle") },
    { key: "animal", label: t("objclass.animal") },
  ]);
  const today = isoDate(new Date());

  // The end of the chosen day on this clock, in epoch seconds; none = now.
  function dayEnd(iso: string): number | undefined {
    if (!iso) return undefined;
    const [y = NaN, m = NaN, d = NaN] = iso.split("-").map(Number);
    return new Date(y, m - 1, d + 1).getTime() / 1000;
  }

  let asked = 0;
  async function load(older: boolean) {
    const mine = ++asked;
    const until = (older ? list.at(-1)?.start_time : undefined) ?? dayEnd(day);
    loading = true;
    try {
      const page = (await api.cameraEvents(id, { kind, person, until, limit: PAGE })).events;
      if (mine !== asked) return;
      const seen = new Set(older ? list.map((e) => e.id) : []);
      list = older ? [...list, ...page.filter((e) => !seen.has(e.id))] : page;
      more = page.length === PAGE;
    } catch (e) {
      if (mine === asked) toasts.error(errMsg(e));
    } finally {
      if (mine === asked) loading = false;
    }
  }
  $effect(() => {
    follow(kind, person, day);
    open = null;
    void load(false);
  });

  const days = $derived.by(() => {
    const out: { key: string; at: number; events: { e: CameraEvent; i: number }[] }[] = [];
    list.forEach((e, i) => {
      const key = isoDate(new Date(e.start_time * 1000));
      const last = out[out.length - 1];
      if (last?.key === key) last.events.push({ e, i });
      else out.push({ key, at: e.start_time * 1000, events: [{ e, i }] });
    });
    return out;
  });

  // BABA events carry `thumb` (possibly "" when the visit has no crop); Frigate
  // events don't have the key at all. An empty BABA thumb must NOT fall through
  // to the Frigate snapshot route (its id shape 400s) — it gets a transparent
  // pixel and the clip carries the evidence.
  const BLANK = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
  const cam = $derived(encodeURIComponent(id));
  const evImg = (e: CameraEvent, thumb = false): string =>
    e.thumb != null
      ? (e.thumb ? `/api/camera/${cam}/thumb/${encodeURIComponent(e.thumb)}` : BLANK)
      : `/api/camera/${cam}/event/${encodeURIComponent(e.id)}/snapshot${thumb ? "?thumb=1" : ""}`;
  const evClip = (e: CameraEvent): string => `/api/camera/${cam}/clip?start=${e.clip_start}&end=${e.clip_end}`;
  const hasClip = (e: CameraEvent | null): boolean =>
    !!e && !!e.has_clip && typeof e.clip_start === "number" && typeof e.clip_end === "number";
  const trClass = (c: string) => {
    const key = `objclass.${c.trim()}`;
    const s = t(key as Parameters<typeof t>[0]);
    return s !== key ? s : c.trim();
  };

  const cur = $derived(open === null ? null : (list[open] ?? null));
  let play = $state(false);
  let clipErr = $state<"" | "failed" | "empty">("");
  // Opening an event IS the play gesture: one with a clip starts playing at once;
  // the still is only for visits whose recording didn't survive (retention).
  $effect(() => { play = hasClip(cur); clipErr = ""; });

  function onKey(e: KeyboardEvent) {
    if (open !== null && e.key === "ArrowRight") { open = Math.min(open + 1, list.length - 1); return; }
    if (open !== null && e.key === "ArrowLeft") { open = Math.max(open - 1, 0); return; }
    if (e.key !== "Escape") return;
    if (open !== null) open = null;
    else onclose();
  }
</script>

<svelte:window onkeydown={onKey} />

<div class="fixed inset-0 z-[60] flex flex-col bg-dida-bg p-3 sm:p-6" role="dialog" aria-modal="true" aria-label={name}>
  <div class="mb-3 flex items-center gap-3">
    <span class="text-l font-semibold">{name}</span>
    {#if site}
      <Tag>📍 {site}</Tag>
    {/if}
    <span class="text-s text-dida-text-muted">{t("cameras.recordedEvents")}</span>
    <span class="ml-auto"><Button square onclick={onclose} label={t("common.close")}>✕</Button></span>
  </div>

  <div class="mb-3 flex flex-wrap items-center gap-2">
    <Picks picks={kindPicks} chosen={[kind || "all"]} onpick={(k) => (kind = k === "all" ? "" : (k as Kind))} />
    {#if people.length}
      <Select bind:value={person} options={people} none={t("cameras.personAll")} label={t("cameras.person")} />
    {/if}
    <Input type="date" bind:value={day} max={today} label={t("cameras.upToDay")} />
  </div>

  <div class="min-h-0 flex-1 overflow-y-auto">
    {#if !list.length && loading}
      <p class="py-8 text-center text-dida-text-muted">{t("common.loading")}</p>
    {:else if !list.length}
      <p class="py-8 text-center text-dida-text-muted">{t("cameras.noEvents")}</p>
    {:else}
      {#each days as d (d.key)}
        <section class="mb-4">
          <Heading label={longDay(d.at)} count={d.events.length} />
          <div class="grid grid-cols-[repeat(auto-fill,minmax(9rem,1fr))] gap-2">
            {#each d.events as { e, i } (e.id)}
              <button type="button" onclick={() => (open = i)} aria-label="{trClass(e.label)} {clock(e.start_time * 1000)}"
                class="group relative aspect-video overflow-hidden rounded-lg border border-dida-border bg-black">
                <img src={evImg(e, true)} alt="" loading="lazy" class="size-full object-cover transition group-hover:brightness-110" />
                <div class="pointer-events-none absolute inset-x-0 bottom-0 flex items-center gap-1 bg-gradient-to-t from-black/80 to-transparent px-1.5 pb-1 pt-4">
                  <span class="text-s tabular-nums text-white">{clock(e.start_time * 1000)}</span>
                  <span class="ml-auto"><Tag onpicture tone={e.sub_label ? "ok" : "quiet"}>{e.sub_label || trClass(e.label)}</Tag></span>
                </div>
              </button>
            {/each}
          </div>
        </section>
      {/each}
      {#if more}
        <div class="flex justify-center pb-2">
          <Button onclick={() => load(true)} disabled={loading}>{t("cameras.older")}</Button>
        </div>
      {/if}
    {/if}
  </div>
</div>

{#if cur && open !== null}
  {const e = $derived(cur)}
  <div class="fixed inset-0 z-[70] flex flex-col bg-black/95 p-3 sm:p-6" role="dialog" aria-modal="true" aria-label={name}>
    <div class="mb-2 flex items-center gap-3">
      <span class="text-l font-semibold text-white">{name}</span>
      <span class="text-s text-white/60">{dateTime(e.start_time * 1000, true)}</span>
      <button type="button" onclick={() => (open = null)} aria-label={t("common.close")}
        class="tap ml-auto rounded border border-white/25 px-2.5 py-1 text-s text-white hover:bg-white/10">✕</button>
    </div>
    <div class="relative flex min-h-0 flex-1 items-center justify-center">
      <img src={evImg(e, true)} alt="" aria-hidden="true" class="absolute inset-0 size-full rounded-lg object-contain blur-lg" />
      {#if play && hasClip(e)}
        {#if clipErr}
          <p class="absolute inset-x-0 top-1/2 z-10 -translate-y-1/2 text-center text-m text-dida-warn">
            {clipErr === "empty" ? t("cameras.clipEmpty") : t("cameras.clipFailed")}</p>
        {/if}
        <!-- svelte-ignore a11y_media_has_caption (a camera clip has no caption track to offer; there is nothing to add here, only something to invent) -->
        <!-- An archive with no segments for the window answers 200 with a VALID
             empty MP4 (zero-length, no tracks) — it loads fine and sits at 0:00,
             so the honest signal is metadata duration 0, not onerror. -->
        <video src={evClip(e)} controls autoplay playsinline
          onerror={() => (clipErr = "failed")}
          onloadedmetadata={(ev) => { const d = ev.currentTarget.duration; if (!d || isNaN(d)) clipErr = "empty"; }}
          class="relative max-h-full max-w-full rounded-lg bg-black"></video>
      {:else}
        <img src={evImg(e)} alt={trClass(e.label)} class="relative max-h-full max-w-full rounded-lg object-contain" />
      {/if}
      {#if open > 0}
        <button type="button" onclick={() => { if (open !== null) open -= 1; }} aria-label={t("cameras.prevEvent")}
          class="absolute left-2 top-1/2 -translate-y-1/2 rounded-full bg-black/60 px-3 py-2 text-xl text-white hover:bg-black/80">‹</button>
      {/if}
      {#if open < list.length - 1}
        <button type="button" onclick={() => { if (open !== null) open += 1; }} aria-label={t("cameras.nextEvent")}
          class="absolute right-2 top-1/2 -translate-y-1/2 rounded-full bg-black/60 px-3 py-2 text-xl text-white hover:bg-black/80">›</button>
      {/if}
      <div class="pointer-events-none absolute inset-x-0 bottom-0 flex items-center gap-2 bg-gradient-to-t from-black/80 to-transparent px-3 pb-2 pt-8 text-m text-white">
        <Tag onpicture>{trClass(e.label)}</Tag>
        {#if e.sub_label}
          <Tag onpicture tone="ok">✓ {e.sub_label}</Tag>
        {/if}
        {#if typeof e.top_score === "number"}
          <span class="text-white/70">{Math.round(e.top_score * 100)}%</span>
        {/if}
        <span class="ml-auto text-s text-white/50">{open + 1}/{list.length}</span>
      </div>
    </div>
  </div>
{/if}
