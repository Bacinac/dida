<script lang="ts">
  // Live situational-awareness wall — one cumulative grid of every camera across
  // every location (BABA at home + each Frigate site), each tile badged with its
  // `site`. NOT a second NVR: DIDA shows "live + now" (glance & act); BABA/Frigate
  // own the archive (recordings, identities), reached via the per-tile links.
  //
  // Video is pulled from DIDA's OWN proxy (/api/camera/<id>/…), never straight from
  // the source — so it rides DIDA's tunnel, is gated by DIDA login, and needs no
  // camera-subnet exposure. Grid tiles follow the detector's frames; the solo view
  // opens one live stream.
  //
  // Layout: a responsive grid of 16:9 cells. Every camera occupies a whole number
  // of cells (colSpan × rowSpan), so the frame shows COMPLETE (object-contain — no
  // cropping) and tiles still pack into tidy rows (grid-auto-flow: dense). An admin
  // resizes any tile by width/height in edit mode; the arrangement (order + spans)
  // is shared and persisted.
  import { onMount, onDestroy } from "svelte";
  import { on } from "svelte/events";
  import { devices } from "#lib/store.svelte.js";
  import { tr } from "#lib/translations.svelte.js";
  import { auth } from "#lib/auth.svelte.js";
  import { api } from "#lib/api.js";
  import { deviceMarks } from "#lib/deviceIcons.js";
  import { Button, Icon, PageActions, Tag, toasts, follow } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import { sceneLit } from "#lib/capabilities.js";
  import { errMsg } from "#lib/errors.js";
  import { parsedRecord } from "#lib/json.js";
  import CameraLiveTile from "#lib/CameraLiveTile.svelte";
  import CameraEvents from "#lib/CameraEvents.svelte";
  import LiveVideo from "#lib/LiveVideo.svelte";

  // The sister NVR's address is deployment-specific — hardcoding one owner's
  // hostname shipped it to every install, and put a live link to a private
  // system on the public demo. Empty (the default) simply hides the link.
  const BABA_URL = (import.meta.env.VITE_BABA_URL as string | undefined) ?? "";

  interface Zone { name: string; on: boolean }
  interface Scene { label: string; state: string }
  interface Person { name: string; face: boolean }  // face = recognised by face (else body)
  interface NamedObject { name: string; kind: string }  // kind = "pet" | "vehicle"
  interface Lamp { name: string; lit: boolean }
  interface Cam {
    id: string; name: string; stream: string; site: string;
    motion: boolean; count: number; klass: string;
    zones: Zone[]; scenes: Scene[]; people: Person[]; objects: NamedObject[]; hasEvents: boolean;
    lamp: Lamp | null;
  }

  // A shared tick that expires stale detections, so a days-old "vehicle"/motion
  // doesn't linger on a tile.
  let tick = $state(0);
  const FRESH_MS = 180_000;
  const cameras = $derived.by<Cam[]>(() => {
    follow(tick); // re-run periodically so freshness re-evaluates on its own
    const now = Date.now();
    const fresh = (at: number | undefined) => at != null && now - at < FRESH_MS;
    const list = devices.list;
    return list
      .filter((d) => typeof d.caps.camera?.value === "string")
      .map((d) => {
        const desc = parsedRecord(d.caps.camera?.value);
        const stream = typeof desc?.stream === "string" ? desc.stream : "";
        const site = typeof desc?.site === "string" ? desc.site : "";
        const hasEvents = typeof desc?.events === "string" && desc.events.length > 0;
        const zones: Zone[] = list
          .filter((z) => z.entityId.startsWith(`${d.entityId}:zone:`))
          .map((z) => ({ name: z.name, on: z.caps.occupancy?.value === true }));
        const scenes: Scene[] = list
          .filter((s) => s.entityId.startsWith(`${d.entityId}:scene:`))
          .map((s) => ({
            // Just the name — a scene is named after its region alone, exactly like a zone
            // (the camera is the device they group under). Nothing to parse, nothing to
            // fall back to: the adapter never invents a name, so there is no bad one to fix
            // up here. Deriving it from the entity_id is what printed a raw UUID.
            label: s.name,
            state: String(s.caps.scene_state?.value ?? ""),
          }))
          .filter((s) => s.state);
        // Recognised people present now: BABA names only the present (a rare map), and
        // the adapter mirrors a departure as "absent" — so present = value ∈ face/body.
        const people: Person[] = list
          .filter((p) => p.entityId.startsWith(`${d.entityId}:person:`))
          .map((p) => ({ name: p.name, src: String(p.caps.identity_presence?.value ?? "absent") }))
          .filter((p) => p.src === "face" || p.src === "body")
          .map((p) => ({ name: p.name, face: p.src === "face" }));
        // Recognised pets/vehicles present now — the non-person twin of `people`
        // (BABA's separate object_identities map). Present = value ∈ pet/vehicle.
        const objects: NamedObject[] = list
          .filter((p) => p.entityId.startsWith(`${d.entityId}:object:`))
          .map((p) => ({ name: p.name, kind: String(p.caps.object_presence?.value ?? "absent") }))
          // Pets only. A named vehicle belongs to the PLACE it stands in — the tile
          // says the place is taken, the floor plan's marker says whose car it is.
          .filter((o) => o.kind === "pet");
        const mo = d.caps.motion, pc = d.caps.person_count, oc = d.caps.object_class;
        const lampDev = list.find((l) => l.entityId === `${d.entityId}:light`);
        const lit = lampDev?.caps.binary?.value;
        return {
          id: d.entityId, name: d.name, stream, site,
          motion: mo?.value === true && fresh(mo.updatedAt),
          count: typeof pc?.value === "number" ? (pc.value) : 0,
          klass: (typeof oc?.value === "string" && oc.value !== "none" && fresh(oc.updatedAt)) ? (oc.value) : "",
          zones, scenes, people, objects, hasEvents,
          lamp: lampDev && typeof lit === "boolean" ? { name: lampDev.name, lit } : null,
        };
      })
      .filter((c) => c.stream)
      .sort((a, b) => a.name.localeCompare(b.name, "hr"));
  });

  // Shared, admin-set arrangement: tile order (drag-drop) + per-tile grid span.
  interface Span { c: number; r: number }
  const DEFAULT_SPAN: Span = { c: 1, r: 1 };
  let order = $state<string[]>([]);
  let spans = $state<Record<string, Span>>({});
  const spanOf = (id: string): Span => spans[id] ?? DEFAULT_SPAN;
  async function loadLayout() {
    try {
      const l = await api.cameraLayout();
      order = l.order;
      spans = l.spans;
    } catch { /* keep defaults */ }
  }
  async function persist(prevOrder: string[], prevSpans: Record<string, Span>) {
    try {
      await api.setCameraLayout(order, spans);
    } catch (e) {
      order = prevOrder; spans = prevSpans; // roll back so the tiles don't lie
      toasts.error(errMsg(e));
    }
  }
  const ordered = $derived.by<Cam[]>(() => {
    const idx = new Map(order.map((id, i) => [id, i]));
    return [...cameras].sort((a, b) =>
      ((idx.get(a.id) ?? Infinity) - (idx.get(b.id) ?? Infinity)) || a.name.localeCompare(b.name, "hr"));
  });

  // Layout edit mode: tiles become draggable AND show width/height steppers.
  let editMode = $state(false);
  let dragId = $state<string | null>(null);
  async function onDrop(targetId: string) {
    if (!dragId || dragId === targetId) return;
    const ids = ordered.map((c) => c.id);
    const from = ids.indexOf(dragId), to = ids.indexOf(targetId);
    if (from < 0 || to < 0) { dragId = null; return; }
    const [moved] = ids.splice(from, 1);
    if (moved === undefined) return;
    ids.splice(to, 0, moved);
    const prevO = order, prevS = spans;
    order = ids;                     // optimistic
    dragId = null;
    await persist(prevO, prevS);
  }
  // Resize a tile within the grid (clamped so it always tiles cleanly). Width is
  // capped to the current column count; height to a few rows.
  function resize(id: string, dc: number, dr: number) {
    const cur = spanOf(id);
    const c = Math.max(1, Math.min(cols, cur.c + dc));
    const r = Math.max(1, Math.min(4, cur.r + dr));
    if (c === cur.c && r === cur.r) return;
    const prevO = order, prevS = spans;
    spans = { ...spans, [id]: { c, r } };
    void persist(prevO, prevS);
  }

  // A camera is "active" (attention-worthy) when there's motion or a body in view, or a
  // boundary zone/scene is live. Drives a highlighted border. Deliberately NOT sceneLit:
  // an open gate wants attention, a parking spot that is merely occupied does not.
  function isActive(c: Cam): boolean {
    return c.motion || c.count > 0 || c.zones.some((z) => z.on) || c.scenes.some((s) => /open|otvor/i.test(s.state));
  }

  let timer: ReturnType<typeof setInterval> | null = null;

  // ── Responsive 16:9 grid. `cols` cells across (by width); a 1×1 tile is one
  //    16:9 cell, so a 16:9 camera fits with no bars and no crop; odd-aspect
  //    cameras (a tall doorbell) letterbox until an admin resizes them. ──
  let gridW = $state(0);
  const GAP = 8;
  const cols = $derived(gridW >= 1280 ? 4 : gridW >= 768 ? 3 : gridW >= 480 ? 2 : 1);
  const cellW = $derived(cols > 0 ? (gridW - GAP * (cols - 1)) / cols : 0);
  const rowH = $derived(Math.max(80, Math.round(cellW * 9 / 16)));

  // Wall / kiosk mode: fullscreen, chrome-less, fit-every-tile-to-viewport grid —
  // for a big screen or the Nest Hub panel (ignores spans; packs squarely).
  let wall = $state(false);
  let wallEl = $state<HTMLElement | null>(null);
  const kioskCols = $derived(Math.max(1, Math.ceil(Math.sqrt(Math.max(1, cameras.length)))));
  function toggleWall() {
    if (document.fullscreenElement) void document.exitFullscreen();
    // an iPhone has no fullscreen for anything but a video
    else void (wallEl as Partial<HTMLElement> | null)?.requestFullscreen?.();
  }
  function onFsChange() { wall = !!document.fullscreenElement; }
  let offPage: (() => void)[] = [];

  function onKey(e: KeyboardEvent) {
    // The event grid owns the keys while it is open.
    if (evCam || e.key !== "Escape") return;
    if (solo) solo = null;
  }
  onMount(() => {
    timer = setInterval(() => { if (!document.hidden && !solo && !evCam) tick += 1; }, 2500);
    offPage = [on(document, "fullscreenchange", onFsChange), on(window, "keydown", onKey)];
    void loadLayout();
  });
  onDestroy(() => {
    if (timer) clearInterval(timer);
    for (const off of offPage) off();
  });

  // Tiles ask for a tile-sized frame: at full resolution a remote site's uplink
  // goes entirely on frames the grid paints a quarter size, leaving nothing for
  // the recorded clip the viewer actually opened.
  const TILE_W = 640;

  let solo = $state<Cam | null>(null);

  // ── recorded events: tap a detection badge → the archive's evidence. Opened on
  // people when the camera sees someone, which is what the badge was about.
  let evCam = $state<Cam | null>(null);
  let evKind = $state<"" | "person">("");
  function openEvents(c: Cam) {
    evKind = c.count > 0 || c.people.length > 0 ? "person" : "";
    evCam = c;
  }
  const closeEvents = () => { evCam = null; };
</script>

<!-- Identity badges only. The raw COUNTERS (person_count 👤 + object_class) were
     deliberately dropped: a bare "2 people" / "vehicle" tally is noise next to the
     signals that matter — WHO/WHAT is recognised (below) and the scene states
     (parking occupancy, gate) rendered on the tile. `count`/`klass` stay computed
     (they drive the events filter), just not shown. -->
{#snippet detBadges(c: Cam)}
  <!-- Named people, coloured by recognition confidence to match BABA's own badge:
       green = confirmed by face, amber = re-ID by body (a provisional match). -->
  {#each c.people as p (p.name)}
    <Tag onpicture tone={p.face ? "ok" : "warn"}><Icon name="check" size={12} />{p.name}</Tag>
  {/each}
  <!-- Named pets/vehicles (body vs enrolled reference). Uncoloured so they never
       read as people; icon by kind. -->
  {#each c.objects as o (o.name)}
    <Tag onpicture>{#if o.kind === 'pet'}<Icon name="paw" size={12} />{:else}<Icon marks={deviceMarks("car")} size={12} />{/if}{o.name}</Tag>
  {/each}
{/snippet}

{#snippet lampTag(lamp: Lamp | null | undefined)}
  {#if lamp}
    <Tag onpicture tone="quiet" kind={lamp.lit ? "lit" : undefined}><Icon marks={deviceMarks("light")} size={12} />{tr(lamp.name)}</Tag>
  {/if}
{/snippet}

<div bind:this={wallEl} class={wall ? "flex h-dvh flex-col bg-black p-2" : ""}>
  {#if wall}
    <!-- the wall is full screen: the frame's bar is not there to carry the way out -->
    <div class="mb-2 flex items-center justify-end gap-2">
      <Button onclick={toggleWall}><Icon name="shrink" />{t("cameras.exitWall")}</Button>
    </div>
  {:else}
    <PageActions>
      {#if auth.isAdmin}
        <Button selected={editMode} onclick={() => (editMode = !editMode)}>{editMode ? t("cameras.layoutDone") : t("cameras.editLayout")}</Button>
      {/if}
      <Button onclick={toggleWall}><Icon name="expand" />{t("cameras.wall")}</Button>
    </PageActions>
  {/if}

  {#if cameras.length === 0}
    <div class="rounded-xl border border-dashed border-dida-border p-8 text-center text-dida-text-muted">
      <p>{t("cameras.empty")}</p>
      <p class="mt-1 text-m text-dida-text-faint">{t("cameras.emptyHint")}</p>
    </div>
  {:else}
    <div
      bind:clientWidth={gridW}
      class="grid gap-2 {wall ? 'min-h-0 flex-1' : ''}"
      style:grid-template-columns={cols === 1 && !wall ? "1fr" : `repeat(${wall ? kioskCols : cols}, minmax(0,1fr))`}
      style:grid-auto-rows={wall ? "minmax(0,1fr)" : cols === 1 ? "auto" : `${rowH}px`}
      style:grid-auto-flow={wall || cols === 1 ? null : "row dense"}
    >
      {#each ordered as c (c.id)}
        {const active = $derived(isActive(c))}
        {const sp = $derived(spanOf(c.id))}
        <!-- svelte-ignore a11y_no_static_element_interactions (drag-to-reorder in edit mode; there is no keyboard gesture for "put this tile there", and the wall is read-only outside edit) -->
        <div
          draggable={editMode}
          ondragstart={() => (dragId = c.id)}
          ondragover={(e) => { if (editMode) e.preventDefault(); }}
          ondrop={() => onDrop(c.id)}
          style:grid-column={wall || cols === 1 ? null : `span ${Math.min(sp.c, cols)}`}
          style:grid-row={wall || cols === 1 ? null : `span ${sp.r}`}
          class="group relative block h-full overflow-hidden rounded-xl border bg-black text-left transition
                 {active ? 'border-dida-warn/60' : 'border-dida-border'}
                 {editMode ? 'cursor-move ring-2 ring-dida-accent/50' : ''}" class:opacity-40={dragId === c.id}
        >
          <!-- One column (phone): the tile takes the FRAME's own aspect — a panorama
               is a short wide strip, a portrait doorbell a tall one; no letterboxing.
               Multi-column keeps the 16:9 cell packing (admin-arranged wall). -->
          <CameraLiveTile entityId={c.id} width={TILE_W} paused={!!solo || !!evCam} alt={c.name}
            class={cols === 1 && !wall ? "block h-auto w-full" : "size-full object-contain"} />

          {#if !editMode}
            <button type="button" onclick={() => (solo = c)} aria-label={c.name}
              class="absolute inset-0 z-[5] cursor-pointer"></button>
          {/if}

          <!-- edit mode: width/height steppers (snap to the grid, so tiles stay tidy) -->
          {#if editMode}
            <div class="absolute left-1 top-1 z-[8] flex items-center gap-1 rounded-lg bg-black/80 px-1.5 py-1 text-white"
                 onpointerdown={(e) => { e.stopPropagation(); }} role="group" aria-label={t("cameras.resize")}>
              <span class="pr-0.5 text-2xs text-white/60">{t("cameras.widthShort")}</span>
              <button type="button" onclick={(e) => { e.stopPropagation(); resize(c.id, -1, 0); }}
                class="flex size-5 items-center justify-center rounded bg-white/15 text-m leading-none hover:bg-white/30" aria-label={t("cameras.narrower")}><Icon name="minus" size={12} /></button>
              <button type="button" onclick={(e) => { e.stopPropagation(); resize(c.id, 1, 0); }}
                class="flex size-5 items-center justify-center rounded bg-white/15 text-m leading-none hover:bg-white/30" aria-label={t("cameras.wider")}><Icon name="plus" size={12} /></button>
              <span class="pl-1 pr-0.5 text-2xs text-white/60">{t("cameras.heightShort")}</span>
              <button type="button" onclick={(e) => { e.stopPropagation(); resize(c.id, 0, -1); }}
                class="flex size-5 items-center justify-center rounded bg-white/15 text-m leading-none hover:bg-white/30" aria-label={t("cameras.shorter")}><Icon name="minus" size={12} /></button>
              <button type="button" onclick={(e) => { e.stopPropagation(); resize(c.id, 0, 1); }}
                class="flex size-5 items-center justify-center rounded bg-white/15 text-m leading-none hover:bg-white/30" aria-label={t("cameras.taller")}><Icon name="plus" size={12} /></button>
            </div>
          {/if}

          <!-- top-right: recognised identities (people + pets/vehicles). Shown only
               when something is NAMED — anonymous detection is deliberately silent.
               With an events feed the badge is a button. -->
          {#if c.people.length > 0 || c.objects.length > 0}
            {#if c.hasEvents && !editMode}
              <button type="button" title={t("cameras.viewEvents")}
                onclick={(e) => { e.stopPropagation(); openEvents(c); }}
                class="absolute right-1.5 top-1.5 z-[7] flex flex-wrap justify-end gap-1 rounded-full ring-dida-accent/0 transition hover:brightness-125">
                {@render detBadges(c)}
              </button>
            {:else}
              <div class="pointer-events-none absolute right-1.5 top-1.5 z-[6] flex flex-wrap justify-end gap-1">
                {@render detBadges(c)}
              </div>
            {/if}
          {/if}

          <!-- top-left (view mode): one badge per scene region — the NAME, lit when the
               region reads active. The state itself is the colour, so it isn't spelled out. -->
          {#if c.scenes.length && !editMode}
            <div class="pointer-events-none absolute left-1.5 top-1.5 z-[6] flex flex-wrap gap-1">
              {#each c.scenes as s (s.label)}
                <Tag onpicture tone="quiet" kind={sceneLit(s.state) ? "lit" : undefined}>{tr(s.label)}</Tag>
              {/each}
            </div>
          {/if}

          <!-- bottom bar: name + site + activity -->
          <div class="pointer-events-none absolute inset-x-0 bottom-0 z-[6] flex items-center gap-2 bg-gradient-to-t from-black/80 to-transparent px-2.5 pb-1.5 pt-6">
            {#if c.motion}
              <span class="size-2 shrink-0 animate-pulse rounded-full bg-dida-warn"></span>
            {:else}
              <span class="size-2 shrink-0 rounded-full bg-dida-ok/80"></span>
            {/if}
            <span class="truncate text-m font-medium text-white">{c.name}</span>
            {#if c.site}
              <Tag onpicture><Icon name="pin" size={12} />{c.site}</Tag>
            {/if}
            {@render lampTag(c.lamp)}
          </div>
        </div>
      {/each}
    </div>
  {/if}

  <!-- Solo / focused view: one live stream, closed when dismissed. -->
  {#if solo}
    {const c = $derived(solo)}
    <div class="fixed inset-0 z-50 flex flex-col bg-black/90 p-3 sm:p-6" role="dialog" aria-modal="true">
      <div class="mb-2 flex items-center gap-3">
        <span class="text-l font-semibold text-white">{c.name}</span>
        {#if c.site}
          <Tag onpicture><Icon name="pin" size={12} />{c.site}</Tag>
        {/if}
        {#each c.scenes as s (s.label)}
          <Tag onpicture tone="quiet" kind={sceneLit(s.state) ? "lit" : undefined}>{tr(s.label)}</Tag>
        {/each}
        <!-- `solo` is the Cam as it was when opened; the lamp changes under an open view. -->
        {@render lampTag(cameras.find((x) => x.id === c.id)?.lamp)}
        <div class="ml-auto flex items-center gap-2">
          {#if c.hasEvents}
            <button type="button" onclick={() => { openEvents(c); }}
              class="tap rounded border border-white/25 px-2.5 py-1 text-s text-white hover:bg-white/10">{t("cameras.events")}</button>
          {/if}
          {#if c.id.startsWith("baba:") && auth.isAdmin}
            {#if BABA_URL}
              <a href={BABA_URL} target="_blank" rel="external noopener noreferrer"
                 class="tap inline-flex items-center gap-1 rounded border border-white/25 px-2.5 py-1 text-s text-white hover:bg-white/10">{t("cameras.openInBaba")}<Icon name="external" size={12} /></a>
            {/if}
          {/if}
          <button type="button" onclick={() => (solo = null)} aria-label={t("common.close")}
            class="tap rounded border border-white/25 px-2.5 py-1 text-s text-white hover:bg-white/10"><Icon name="close" /></button>
        </div>
      </div>
      <div class="flex min-h-0 flex-1 items-center justify-center">
        <!-- Closed while the event viewer covers it: a stream behind it is bandwidth
             taken from the clip playing in front of it. -->
        {#if !evCam}
          <LiveVideo entityId={c.id} alt={c.name} class="max-h-full max-w-full rounded-lg object-contain" />
        {/if}
      </div>
    </div>
  {/if}

  <!-- Recorded events: the evidence behind a live detection. -->
  {#if evCam}
    <CameraEvents id={evCam.id} name={evCam.name} site={evCam.site} kind={evKind} onclose={closeEvents} />
  {/if}
</div>
