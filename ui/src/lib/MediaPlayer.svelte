<script lang="ts">
  import { api } from "#lib/api.js";
  import { Icon, Picks, Tag, follow } from "#lib/kit/index.js";
  import { auth } from "#lib/auth.svelte.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import SignalPath from "#lib/SignalPath.svelte";
  import type { Device } from "#lib/store.svelte.js";
  import {
    fmtTime, gradient, isPlaying, mediaAlbum, mediaArt, mediaArtist, mediaCmd, mediaDuration,
    mediaMuted, mediaQuality, mediaQueue, mediaSource, mediaTitle, mediaVolume, nextTrack, positionBase,
    prevTrack, transport, transportLabel,
  } from "#lib/media.js";

  let { device, compact = false, volumeDevice = null }: {
    device: Device;
    compact?: boolean;
    // Route volume/mute to a DIFFERENT device than the one showing now-playing —
    // e.g. a streaming player whose analog gain lives on an AVR zone (iFi → Zone 2),
    // so the player stays bit-perfect and the slider drives the real loudness knob.
    volumeDevice?: Device | null;
  } = $props();
  const volDev = $derived(volumeDevice ?? device);
  // No transport for a view-only user, nor on a player nobody answers for; the
  // volume may live on another device (an AVR zone), which answers for itself.
  const readOnly = $derived(!auth.canControl || !device.reachable);
  const volumeOff = $derived(!auth.canControl || !volDev.reachable);

  // NB: not named `state` — that collides with the `$state` rune and breaks
  // svelte-check (it reads `$state(…)` as store-subscribing this variable).
  const xport = $derived(transport(device));
  const playing = $derived(isPlaying(device));
  const title = $derived(mediaTitle(device));
  const artist = $derived(mediaArtist(device));
  const art = $derived(mediaArt(device));
  const duration = $derived(mediaDuration(device));
  const vol = $derived(mediaVolume(volDev) ?? 0);
  const muted = $derived(mediaMuted(volDev));
  const album = $derived(mediaAlbum(device));
  const quality = $derived(mediaQuality(device));
  // Hi-res = above CD (24-bit OR >48 kHz, e.g. "FLAC 96kHz/24bit") → gold badge.
  const hires = $derived.by(() => {
    if (!quality) return false;
    const bits = /(\d{1,3})bit/.exec(quality)?.[1];
    const khz = /(\d{1,3}(?:\.\d)?)kHz/.exec(quality)?.[1];
    return (bits !== undefined && +bits > 16) || (khz !== undefined && +khz > 48);
  });
  const heading = $derived(title ?? device.name);
  // A live stream has no seekable duration → drives the progress-bar-vs-indicator
  // layout. "UŽIVO" (`live`) is stricter: the stream must actually be playing, so
  // a stopped radio reads "Zaustavljeno", not a lying red LIVE badge.
  const stream = $derived(duration <= 0);
  const live = $derived(stream && playing);
  // Richer now-playing: "Artist • Album" when known, else the live/transport state.
  const sub = $derived(
    [artist, album].filter(Boolean).join(" • ") || (live && title ? t("media.live") : transportLabel(xport)),
  );
  // Some players own no volume (e.g. a HEOS player on a Denon/Marantz — volume
  // is the AVR's job). Hide the slider rather than show a dead control. When a
  // volumeDevice is given, its caps decide (the AVR zone owns the loudness).
  const hasVolume = $derived("volume" in volDev.caps);

  // Ticking clock so the playhead advances between sparse position updates.
  // (The interval itself is set up after the lyrics logic, so it can speed up
  // for smooth karaoke scrolling — see below.)
  let now = $state(Date.now());
  const position = $derived.by(() => {
    const base = positionBase(device);
    if (!base) return 0;
    let p = base.pos;
    if (playing) p += (now - base.at) / 1000;
    if (duration > 0) p = Math.min(p, duration);
    return Math.max(0, p);
  });
  const pct = $derived(duration > 0 ? Math.min(100, (position / duration) * 100) : 0);

  // Volume slider follows the real value unless the user is dragging it.
  let dragging = $state(false);
  let localVol = $state(0);
  $effect(() => {
    if (!dragging) localVol = vol;
  });

  let artFailed = $state(false);
  $effect(() => {
    follow(art); // reset the fallback when the art URL changes
    artFailed = false;
  });

  // Now-playing views — big art / full queue / lyrics / signal path. The card
  // never grows; the alternate views scroll within it.
  type View = "normal" | "queue" | "lyrics" | "pipeline";
  let view = $state<View>("normal");
  const VIEW_ICON: Record<View, string> = { normal: "disc", queue: "queue", lyrics: "lyrics", pipeline: "flow" };
  const lyricsOpen = $derived(view === "lyrics");
  const source = $derived(mediaSource(device));

  // The play queue + lyrics come straight from device state / a uniform endpoint
  // — no per-source branching here. The queue is whatever the adapter is driving
  // (any source); lyrics are dispatched server-side by the entity's source.
  const queueData = $derived(mediaQueue(device));
  const hasLyrics = $derived(source === "library"); // sources that can supply lyrics
  const viewTabs = $derived([
    { key: "normal", label: t("media.cover") },
    ...(queueData.items.length ? [{ key: "queue", label: t("media.queue") }] : []),
    ...(hasLyrics ? [{ key: "lyrics", label: t("media.lyrics") }] : []),
    { key: "pipeline", label: t("pipeline.title") },
  ].map((tab) => ({ ...tab, title: tab.label })));
  function playFrom(i: number): void {
    void run(mediaCmd.playIndex(device.entityId, i));
  }

  // Lyrics — cached per track, cleared on track change, (re)loaded when shown.
  let lyrics = $state<string | null>(null);
  let lyricsSynced = $state<string | null>(null);
  let lyricsLoading = $state(false);
  let lyricsErr = $state(false);
  let lyricsBox = $state<HTMLElement | null>(null);
  $effect(() => {
    follow(title); // a new track invalidates the cached lyrics
    lyrics = null;
    lyricsSynced = null;
    lyricsErr = false;
  });
  $effect(() => {
    // lyricsErr gates the retry: without it, a failed fetch (lyrics stays null)
    // re-triggers this effect via lyricsLoading→false and refetches forever. The
    // track-change effect above clears lyricsErr, so a new track retries cleanly.
    if (view !== "lyrics" || lyrics !== null || lyricsLoading || lyricsErr) return;
    lyricsLoading = true;
    lyricsErr = false;
    api.mediaLyrics(device.entityId)
      .then((r) => { lyrics = r.text ?? ""; lyricsSynced = r.subtitles ?? null; })
      .catch(() => (lyricsErr = true))
      .finally(() => (lyricsLoading = false));
  });
  // Parse LRC subtitles ("[mm:ss.xx] line") into timestamped lines.
  const syncedLines = $derived.by(() => {
    const out: { t: number; text: string }[] = [];
    for (const raw of (lyricsSynced ?? "").split("\n")) {
      const m = /^\[(\d+):(\d+(?:\.\d+)?)\]\s?(.*)$/.exec(raw);
      if (!m) continue;
      const [, min = "", sec = "", text = ""] = m;
      out.push({ t: +min * 60 + parseFloat(sec), text });
    }
    return out;
  });
  // The line the playhead has reached (-1 = none yet). `position` is the live playhead.
  const activeLine = $derived.by(() => {
    let idx = -1;
    for (const [i, line] of syncedLines.entries()) {
      if (line.t <= position + 0.25) idx = i;
      else break;
    }
    return idx;
  });
  // Keep the active line centred as it advances — scroll inside the box only.
  $effect(() => {
    const i = activeLine;
    const box = lyricsBox;
    if (!lyricsOpen || i < 0 || !box) return;
    const el = box.querySelector<HTMLElement>(`[data-li="${i}"]`);
    if (el) box.scrollTop = el.offsetTop - box.clientHeight / 2 + el.clientHeight / 2;
  });

  // Advance the playhead clock; tick fast while synced lyrics are open so the
  // karaoke highlight tracks closely, otherwise once a second is plenty.
  $effect(() => {
    if (!playing) return;
    const ms = lyricsOpen && syncedLines.length ? 250 : 1000;
    const id = setInterval(() => (now = Date.now()), ms);
    return () => { clearInterval(id); };
  });

  let err = $state<string | null>(null);
  async function run(p: Promise<unknown>): Promise<void> {
    err = null;
    try {
      await p;
    } catch (e) {
      err = errMsg(e);
    }
  }
  const commitVol = () => {
    dragging = false;
    void run(mediaCmd.setVolume(volDev.entityId, Math.round(localVol)));
  };
</script>

{#snippet artTile(cover = false)}
  {#if art && !artFailed}
    <!-- White base so a transparent brand wordmark (radio-station logos) stays
         readable; object-contain shows the WHOLE logo — never cropped or zoomed.
         Opaque square art (album covers, favicons) fills edge-to-edge, so the
         white never shows. The big cover adds a blurred fill of the same art. -->
    <div class="relative h-full w-full overflow-hidden bg-white">
      {#if cover}
        <div class="absolute inset-0 scale-110 bg-cover bg-center blur-2xl brightness-90"
             style:background-image="url({art})" aria-hidden="true"></div>
      {/if}
      <img src={art} alt="" onerror={() => (artFailed = true)}
           class="relative h-full w-full object-contain" class:p-2={cover} />
    </div>
  {:else}
    <div class="grid h-full w-full place-items-center" style:background="{gradient(heading)}">
      <div class="h-1/3 w-1/3 text-white/85"><Icon name="note" size="100%" /></div>
    </div>
  {/if}
{/snippet}

{#snippet qualityBadge()}
  {#if quality}
    <Tag tone="quiet" kind={hires ? "hires" : undefined} title={t("media.quality")}>
      <span class="inline-flex" class:text-dida-accent={!hires}><Icon name="levels" size={12} /></span>
      <span class="font-mono">{quality}</span>
    </Tag>
  {/if}
{/snippet}

{#snippet iconBtn(label: string, onclick: () => void, name: string, big = false)}
  <button
    type="button" {onclick} aria-label={label} title={label} disabled={readOnly}
    class="grid place-items-center rounded-full transition disabled:opacity-50 disabled:hover:bg-transparent
           {big
            ? 'size-14 bg-dida-accent-strong text-dida-on-accent shadow-lg hover:brightness-110'
            : 'size-10 text-dida-text-muted hover:bg-dida-panel-2 hover:text-dida-text'}"
  >
    <Icon {name} size={big ? 28 : 20} />
  </button>
{/snippet}

{#snippet transportRow(big: boolean)}
  {@render iconBtn(t("media.previous"), () => void run(prevTrack(device)), "previous")}
  {@render iconBtn(playing ? t("media.pause") : t("media.play"), () => void run(mediaCmd.playPause(device)), playing ? "pause" : "play", big)}
  {@render iconBtn(t("media.stop"), () => void run(mediaCmd.stop(device.entityId)), "stop")}
  {@render iconBtn(t("media.next"), () => void run(nextTrack(device)), "next")}
{/snippet}

{#snippet volumeRow()}
  <button
    type="button" onclick={() => run(mediaCmd.toggleMute(volDev.entityId))} disabled={volumeOff}
    aria-label={muted ? t("media.unmute") : t("media.mute")} title={muted ? t("media.unmute") : t("media.mute")}
    class="tap grid shrink-0 place-items-center text-dida-text-muted hover:text-dida-text disabled:opacity-50" class:opacity-60={muted}
  >
    <Icon name={muted ? "mute" : "sound"} size={20} />
  </button>
  <input
    type="range" min="0" max="100" step="1" bind:value={localVol}
    oninput={() => (dragging = true)} onchange={commitVol} disabled={volumeOff}
    aria-label={t("media.volume")} class="w-full accent-dida-accent disabled:opacity-50"
  />
  <span class="w-9 shrink-0 text-right font-mono text-s tabular-nums text-dida-text-faint">{Math.round(localVol)}%</span>
{/snippet}

{#snippet barTransport()}
  <button type="button" onclick={() => run(prevTrack(device))} disabled={readOnly} aria-label={t("media.previous")} title={t("media.previous")}
          class="tap grid size-8 place-items-center rounded-full text-dida-text-muted transition hover:bg-dida-panel-2 hover:text-dida-text disabled:opacity-50 disabled:hover:bg-transparent">
    <Icon name="previous" size={20} />
  </button>
  <button type="button" onclick={() => run(mediaCmd.playPause(device))} disabled={readOnly} aria-label={playing ? t("media.pause") : t("media.play")} title={playing ? t("media.pause") : t("media.play")}
          class="tap grid size-10 place-items-center rounded-full bg-dida-accent-strong text-dida-on-accent shadow transition hover:brightness-110 disabled:opacity-50">
    <Icon name={playing ? "pause" : "play"} size={20} />
  </button>
  <button type="button" onclick={() => run(nextTrack(device))} disabled={readOnly} aria-label={t("media.next")} title={t("media.next")}
          class="tap grid size-8 place-items-center rounded-full text-dida-text-muted transition hover:bg-dida-panel-2 hover:text-dida-text disabled:opacity-50 disabled:hover:bg-transparent">
    <Icon name="next" size={20} />
  </button>
{/snippet}

{#snippet viewTab(tab: { key: string; label: string })}
  <Icon name={VIEW_ICON[tab.key as View]} size={16} />
  <span class="hidden sm:inline">{tab.label}</span>
{/snippet}

{#if compact}
  <!-- Inline control for the dashboard DeviceCard. -->
  <div class="flex flex-col gap-2 py-1">
    <div class="flex items-center gap-3">
      <div class="size-12 shrink-0 overflow-hidden rounded-md">{@render artTile()}</div>
      <div class="min-w-0 flex-1">
        <p class="truncate text-m font-medium">{heading}</p>
        <p class="truncate text-s text-dida-text-faint">{sub}</p>
        {#if quality}<div class="mt-1">{@render qualityBadge()}</div>{/if}
      </div>
    </div>
    <div class="flex items-center justify-between">
      <div class="flex items-center -ml-2">{@render transportRow(false)}</div>
      {#if live}<Tag tone="err">{t("media.live")}</Tag>{/if}
    </div>
    {#if hasVolume}<div class="flex items-center gap-2">{@render volumeRow()}</div>{/if}
  </div>
{:else}
  <!-- Now-playing card: fills the height its parent leaves (capped at the former
       fixed size) so a short screen shrinks the cover instead of scrolling the
       page. The PLAY CONTROLS + progress are a PINNED
       header (always at the top — never scroll for them); the view content
       (cover art / queue / lyrics / signal-path) scrolls below within the card. -->
  <div class="relative flex h-full min-h-[14rem] max-h-[34rem] flex-col overflow-hidden rounded-2xl border border-dida-border bg-dida-panel sm:max-h-[38rem]">
    <!-- Blurred art/gradient backdrop. -->
    <div class="pointer-events-none absolute inset-0 opacity-30 blur-2xl"
         style:background={art && !artFailed ? `url(${art}) center / cover` : gradient(heading)}></div>
    <div class="pointer-events-none absolute inset-0 bg-dida-panel/70"></div>

    <!-- PINNED CONTROL HEADER (transport + progress + view tabs). -->
    <div class="relative flex shrink-0 flex-col gap-2 border-b border-dida-border/60 p-3">
      <div class="flex items-center gap-3">
        <div class="size-12 shrink-0 overflow-hidden rounded-md shadow">{@render artTile()}</div>
        <div class="min-w-0 flex-1">
          <p class="truncate text-m font-semibold">{heading}</p>
          <p class="truncate text-s text-dida-text-faint">{sub}</p>
        </div>
        <div class="flex shrink-0 items-center gap-1">{@render barTransport()}</div>
      </div>
      <!-- progress -->
      {#if stream}
        <div class="flex items-center justify-center gap-2 text-s font-semibold tracking-wider {playing ? 'text-dida-danger' : 'text-dida-text-faint'}">
          {#if playing}<span class="inline-block size-2 animate-pulse rounded-full bg-dida-danger"></span>{t("media.live")}{:else}{transportLabel(xport)}{/if}
        </div>
      {:else}
        <div class="flex items-center gap-2">
          <span class="w-9 shrink-0 text-right font-mono text-xs tabular-nums text-dida-text-faint">{fmtTime(position)}</span>
          <div class="h-1 flex-1 overflow-hidden rounded-full bg-dida-border"><div class="h-full rounded-full bg-dida-accent transition-[width] duration-1000 ease-linear" style:width="{pct}%"></div></div>
          <span class="w-9 shrink-0 font-mono text-xs tabular-nums text-dida-text-faint">{fmtTime(duration)}</span>
        </div>
      {/if}
      <!-- view tabs (appear by availability) -->
      <div class="self-center"><Picks picks={viewTabs} chosen={[view]} onpick={(k) => (view = k as View)} face={viewTab} /></div>
    </div>

    <!-- CONTENT (scrolls within the fixed height). -->
    <div bind:this={lyricsBox} class="relative min-h-0 flex-1 overflow-y-auto scroll-smooth">
      {#if view === "normal"}
        <!-- Cover fills the content area (height-bound square), so it scales up
             with the card instead of a fixed small max-width. -->
        <div class="flex h-full items-center justify-center p-3">
          <div class="aspect-square h-full max-h-full max-w-full overflow-hidden rounded-xl shadow-2xl ring-1 ring-black/10">{@render artTile(true)}</div>
        </div>
      {:else if view === "lyrics"}
        <div class="px-4 py-6 text-center leading-relaxed">
          {#if lyricsLoading}<span class="text-m text-dida-text-muted">{t("common.loading")}</span>
          {:else if syncedLines.length}
            {#each syncedLines as line, i (i)}
              <p data-li={i} class="py-1 text-xl transition-all duration-300 {i === activeLine ? 'font-semibold text-dida-accent' : i < activeLine ? 'text-dida-text-faint/60' : 'text-dida-text-muted'}">{#if line.text}{line.text}{:else}<Icon name="note" size={20} />{/if}</p>
            {/each}
          {:else if lyricsErr || !lyrics}<span class="text-m text-dida-text-muted">{t("media.noLyrics")}</span>
          {:else}<div class="whitespace-pre-line text-l text-dida-text-muted">{lyrics}</div>{/if}
        </div>
      {:else if view === "queue"}
        {#if queueData.items.length}
          <ul class="divide-y divide-dida-border/40">
            {#each queueData.items as tr, i (i)}
              <li>
                <button type="button" onclick={() => { playFrom(i); }} disabled={!device.reachable}
                        class="tap flex w-full items-center gap-3 px-3 py-2 text-left transition hover:bg-dida-panel-2/50 disabled:opacity-50 disabled:hover:bg-transparent {i === queueData.current ? 'bg-dida-accent/10' : ''}">
                  <span class="grid w-5 shrink-0 place-items-center">
                    {#if i === queueData.current}<span class="inline-flex text-dida-accent"><Icon name="play" /></span>
                    {:else}<span class="font-mono text-s text-dida-text-faint">{i + 1}</span>{/if}
                  </span>
                  <span class="min-w-0 flex-1 truncate text-m {i === queueData.current ? 'font-semibold text-dida-accent' : ''}">{tr.title}</span>
                  <span class="hidden max-w-[40%] flex-1 truncate text-right text-s text-dida-text-faint sm:block">{tr.artist}</span>
                </button>
              </li>
            {/each}
          </ul>
        {:else}
          <p class="px-4 py-10 text-center text-m text-dida-text-faint">{t("media.queueEmpty")}</p>
        {/if}
      {:else}
        <div class="p-3"><SignalPath entityId={device.entityId} trackKey="{heading}|{quality ?? ''}" /></div>
      {/if}
    </div>

    {#if err}<p class="relative px-3 pb-2 text-center text-s text-dida-danger">{err}</p>{/if}
  </div>
{/if}
