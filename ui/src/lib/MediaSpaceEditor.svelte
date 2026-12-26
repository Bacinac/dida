<script lang="ts">
  // Inline source editor for ONE space at a time (Living Room / Outdoor). A source
  // maps an experience to its mechanism — a Harmony activity (internal AV) or a
  // streaming player optionally routed through an AVR zone (external). Every field
  // is a dropdown fed from the LIVE device list, so the mapping can't be mistyped.
  // Opened from the MediaHub by an admin; not a standalone settings page.
  import { untrack } from "svelte";
  import { Button, Icon, Input, Picks, SaveButton, Select, Toggle } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { deviceMarks, iconName } from "#lib/deviceIcons.js";
  import { isAvrZone, SOURCE_OFF, sourceLabel, sourceOptions } from "#lib/media.js";
  import { deriveSources } from "#lib/mediaSources.js";
  import { devices, type Device } from "#lib/store.svelte.js";
  import VolumePresetEditor from "#lib/VolumePresetEditor.svelte";
  import type { MediaSource } from "#lib/api.js";

  let { initialArea, onclose }: { initialArea: number | null; onclose: () => void } = $props();

  const areas = $derived(devices.sortedAreas);
  const remotes = $derived(devices.list.filter((d) => d.deviceType === "remote" && d.capabilities.includes("source")));
  const players = $derived(devices.mediaPlayers);
  const zones = $derived(devices.list.filter(isAvrZone).sort((a, b) => a.name.localeCompare(b.name, "hr")));

  const MEDIA_ICONS = ["tv", "player", "media", "speaker", "avr", "remote", "camera"];
  const BROWSE = ["opus", "radio"];
  const browseLabel = (b: string): string => (b === "opus" ? t("nav.library") : t("nav.radio"));

  // The room beside the name — two same-named players in two rooms must read apart.
  const withRoom = (d: Device): string =>
    d.areaId !== null ? `${d.name} · ${devices.areaName(d.areaId)}` : d.name;

  const activitiesOf = (remoteId: string | undefined): string[] => {
    const d = remoteId ? devices.byId[remoteId] : null;
    return d ? sourceOptions(d).filter((x) => x !== SOURCE_OFF) : [];
  };
  const inputsOf = (zoneId: string | undefined): string[] => {
    const d = zoneId ? devices.byId[zoneId] : null;
    return d ? sourceOptions(d) : [];
  };
  // Live-TV tuning: the now-playing device (a Shield) that can type channel numbers.
  const npDev = (s: MediaSource): Device | null => (s.nowplaying ? devices.byId[s.nowplaying] ?? null : null);
  const canTune = (s: MediaSource): boolean => !!npDev(s)?.capabilities.includes("channel");
  const appsOf = (id: string | null | undefined): string[] => {
    const d = id ? devices.byId[id] : null;
    return d ? sourceOptions(d) : [];
  };

  // Seed from the space the hub was showing; then the dropdown owns it. Seeded via
  // an effect (not $state(initialArea)) so it isn't a stale prop capture.
  let areaId = $state<number | null>(null);
  $effect(() => {
    if (areaId !== null) return;
    areaId = initialArea ?? areas.find((a) => (a.media_config?.sources?.length ?? 0) > 0)?.id ?? areas[0]?.id ?? null;
  });

  const savedOf = (id: number): MediaSource[] => {
    const a = devices.areas.find((x) => x.id === id);
    return $state.snapshot(a?.media_config?.sources ?? []);
  };

  // One draft per space so switching spaces keeps unsaved edits. `drafts` is read
  // via untrack so seeding it doesn't re-trigger this effect (no update-depth loop).
  const drafts = $state<Record<number, MediaSource[]>>({});
  $effect(() => {
    const id = areaId;
    if (id === null) return;
    if (!untrack(() => id in drafts)) drafts[id] = savedOf(id);
  });
  const list = $derived(areaId !== null ? drafts[areaId] ?? [] : []);
  const dirty = $derived(
    areaId !== null &&
      JSON.stringify(drafts[areaId] ?? []) !== JSON.stringify(devices.areas.find((a) => a.id === areaId)?.media_config?.sources ?? []),
  );

  let saving = $state(false);
  let err = $state<string | null>(null);

  const newKey = (): string => "src-" + Math.random().toString(36).slice(2, 8);
  function addSource(): void {
    if (areaId === null) return;
    drafts[areaId] = [...(drafts[areaId] ?? []), { key: newKey(), label: t("media.newSource"), kind: "player", browse: ["opus", "radio"] }];
  }
  function generate(): void {
    if (areaId === null) return;
    // Additive + de-duped: append Harmony activities not already in this space,
    // so it never wipes a hand-added streaming source.
    const have = new Set((drafts[areaId] ?? []).filter((s) => s.kind === "activity").map((s) => `${s.remote}|${s.activity}`));
    const add = deriveSources().filter((s) => !have.has(`${s.remote}|${s.activity}`));
    if (add.length) drafts[areaId] = [...(drafts[areaId] ?? []), ...add];
  }
  function move(i: number, dir: -1 | 1): void {
    if (areaId === null) return;
    const l = [...(drafts[areaId] ?? [])];
    const j = i + dir;
    if (j < 0 || j >= l.length) return;
    const from = l[i], to = l[j];
    if (!from || !to) return;
    l[i] = to;
    l[j] = from;
    drafts[areaId] = l;
  }
  function toggleBrowse(s: MediaSource, b: string): void {
    const set = new Set(s.browse ?? []);
    if (set.has(b)) set.delete(b);
    else set.add(b);
    s.browse = BROWSE.filter((x) => set.has(x)); // canonical order
  }

  async function save(): Promise<void> {
    if (areaId === null) return;
    saving = true;
    err = null;
    try {
      const sources = drafts[areaId] ?? [];
      await devices.setAreaMediaConfig(areaId, sources.length ? { sources } : null);
      drafts[areaId] = savedOf(areaId); // clear dirty from the fresh saved value
    } catch (e) {
      err = errMsg(e);
    } finally {
      saving = false;
    }
  }
</script>

<div class="space-y-4">
  <!-- header: which space + Save/Done — ALWAYS pinned at the top of the editor -->
  <div class="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-2 border-b border-dida-border bg-dida-bg py-2">
    <label class="tap flex items-center gap-2 text-m">
      <span class="text-dida-text-muted">{t("media.space")}</span>
      <Select value={areaId === null ? "" : String(areaId)} onchange={(v) => (areaId = Number(v))}
        options={areas.map((a) => ({ value: String(a.id), label: `${devices.roomLabel(a)}${(a.media_config?.sources?.length ?? 0) > 0 ? " ●" : ""}` }))} />
    </label>
    <div class="flex items-center gap-1.5">
      <SaveButton size="small" {dirty} {saving} onclick={save} />
      <Button size="small" onclick={onclose}>{t("common.done")}</Button>
    </div>
  </div>

  <!-- Global volume presets (Quiet/Normal/Loud …) — apply to every zone's volume row. -->
  <VolumePresetEditor />

  {#if err}<p class="text-m text-dida-danger">{err}</p>{/if}

  {#if !list.length}
    <p class="py-4 text-center text-m text-dida-text-faint">{t("media.noSourcesRoom")}</p>
  {/if}

  <div class="space-y-3">
    {#each list as s, i (s.key)}
      <div class="rounded-lg border border-dida-border bg-dida-panel-2 p-3 transition-opacity" class:opacity-60={s.enabled === false}>
        <!-- Row 1: show/hide toggle · rename (Naziv) · reorder/delete -->
        <div class="flex items-center gap-2">
          <Toggle size="small" checked={s.enabled !== false}
            onclick={() => (s.enabled = s.enabled === false ? undefined : false)}
            title={t("media.sourceVisible")} label={t("media.sourceVisible")} />
          <span class="inline-flex shrink-0 text-dida-text-muted"><Icon marks={deviceMarks(s.icon ?? (s.kind === "activity" ? "tv" : "player"), "media")} size={20} /></span>
          <label class="flex min-w-0 flex-1 items-center gap-2">
            <span class="shrink-0 text-s text-dida-text-muted">{t("media.sourceLabel")}</span>
            <span class="min-w-0 flex-1"><Input bind:value={s.label} placeholder={t("media.sourceLabel")} wide /></span>
          </label>
          <div class="flex shrink-0 items-center gap-0.5">
            <Button size="small" label={t("common.moveUp")} title={t("common.moveUp")} disabled={i === 0} onclick={() => { move(i, -1); }}><Icon name="up" /></Button>
            <Button size="small" label={t("common.moveDown")} title={t("common.moveDown")} disabled={i === list.length - 1} onclick={() => { move(i, 1); }}><Icon name="down" /></Button>
          </div>
        </div>
        <!-- Row 2: icon · kind -->
        <div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-2">
          <label class="flex items-center gap-1.5 text-s text-dida-text-muted">
            <span>{t("media.icon")}</span>
            <Select bind:value={() => s.icon ?? "", (v) => (s.icon = v || undefined)} none={t("media.iconAuto")}
              options={MEDIA_ICONS.map((ic) => ({ value: ic, label: iconName(ic) }))} />
          </label>
          <div class="flex items-center gap-1.5 text-s text-dida-text-muted">
            <span>{t("media.kind")}</span>
            <Picks small chosen={[s.kind]} onpick={(k) => (s.kind = k as MediaSource["kind"])}
              picks={[{ key: "activity", label: t("media.kindActivity") }, { key: "player", label: t("media.kindPlayer") }]} />
          </div>
        </div>

        {#if s.kind === "activity"}
          <div class="mt-2 grid gap-2 sm:grid-cols-3">
            <label class="text-s text-dida-text-muted">{t("media.remote")}
              <Select wide bind:value={() => s.remote ?? "", (v) => (s.remote = v || undefined)} none="—"
                options={remotes.map((r) => ({ value: r.entityId, label: withRoom(r) }))} />
            </label>
            <label class="text-s text-dida-text-muted">{t("media.activity")}
              <Select wide bind:value={() => s.activity ?? "", (v) => (s.activity = v || undefined)} none="—"
                options={[
                  ...(s.activity && !activitiesOf(s.remote).includes(s.activity) ? [{ value: s.activity, label: t("media.activityGone", { id: s.activity }) }] : []),
                  ...activitiesOf(s.remote).map((act) => ({ value: act, label: sourceLabel(s.remote ? devices.byId[s.remote] : null, act) })),
                ]} />
            </label>
            <label class="text-s text-dida-text-muted">{t("media.nowPlayingFrom")}
              <Select wide bind:value={() => s.nowplaying ?? "", (v) => (s.nowplaying = v || null)} none={t("media.none")}
                options={players.map((p) => ({ value: p.entityId, label: withRoom(p) }))} />
            </label>
          </div>
        {:else}
          <div class="mt-2 grid gap-2 sm:grid-cols-3">
            <label class="text-s text-dida-text-muted">{t("media.player")}
              <Select wide bind:value={() => s.player ?? "", (v) => (s.player = v || undefined)} none="—"
                options={players.map((p) => ({ value: p.entityId, label: withRoom(p) }))} />
            </label>
            <label class="text-s text-dida-text-muted">{t("media.zone")}
              <Select wide bind:value={() => s.zone ?? "", (v) => (s.zone = v || undefined)} none={t("media.none")}
                options={zones.map((z) => ({ value: z.entityId, label: withRoom(z) }))} />
            </label>
            {#if s.zone}
              <label class="text-s text-dida-text-muted">{t("media.zoneInput")}
                <Select wide bind:value={() => s.zone_input ?? "", (v) => (s.zone_input = v || undefined)} none="—"
                  options={inputsOf(s.zone).map((inp) => ({ value: inp, label: inp }))} />
              </label>
            {/if}
          </div>
        {/if}

        <!-- Browse tabs — for any source backed by a DIDA player (an activity's
             now-playing device, or the player). ZEN drives the iFi → the shelf / radio. -->
        {#if (s.kind === "player" && s.player) || (s.kind === "activity" && s.nowplaying)}
          <div class="mt-2">
            <span class="text-s text-dida-text-muted">{t("media.browseTabs")}</span>
            <div class="mt-1 flex flex-wrap gap-1.5">
              {#each BROWSE as b (b)}
                <Button size="small" selected={(s.browse ?? []).includes(b)} onclick={() => { toggleBrowse(s, b); }}>{browseLabel(b)}</Button>
              {/each}
            </div>
          </div>
        {/if}

        <!-- Live-TV channels — when the now-playing device is a Shield that can tune
             (Xplore). Number = position in this list; one channel per line. -->
        {#if canTune(s)}
          <div class="mt-2 space-y-2">
            <label class="flex flex-wrap items-center gap-2 text-s text-dida-text-muted">
              <span>{t("media.tvApp")}</span>
              <Select bind:value={() => s.tv_app ?? "", (v) => (s.tv_app = v || undefined)} none={t("media.none")}
                options={appsOf(s.nowplaying).map((app) => ({ value: app, label: app }))} />
            </label>
            <label class="block text-s text-dida-text-muted">
              {t("media.channels")}
              <textarea
                value={(s.channels ?? []).join("\n")}
                onchange={(e) => (s.channels = e.currentTarget.value.split("\n").map((x) => x.trim()).filter(Boolean))}
                rows="6" placeholder={t("media.channelsHint")}
                class="mt-1 w-full font-mono"
              ></textarea>
            </label>
          </div>
        {/if}
      </div>
    {/each}
  </div>

  <div class="flex flex-wrap gap-2">
    <Button size="small" onclick={addSource}>+ {t("media.addSource")}</Button>
    <Button size="small" onclick={generate}>{t("media.generate")}</Button>
  </div>
</div>
