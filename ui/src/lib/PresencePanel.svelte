<script lang="ts">
  import { onMount, onDestroy } from "svelte";
  import { devices } from "#lib/store.svelte.js";
  import { api } from "#lib/api.js";
  import { auth } from "#lib/auth.svelte.js";
  import { Button, toasts } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import { persons, presenceStatus, presenceToneClass, type Person, type LastZone } from "#lib/presence.js";
  import PresenceMap from "#lib/PresenceMap.svelte";

  // Outer spacing/width is the caller's call — the Devices page keeps its bottom
  // margin (default), the floorplan aligns the track under the plan (max-w-2xl).
  // `faces`: a ring with an initial for each person, coloured by where they are.
  let { class: cls = "mb-4", faces = false }: { class?: string; faces?: boolean } = $props();

  // A tapped chip opens a focused map at that person's last-known location.
  let mapPerson = $state<Person | null>(null);

  // Last real zone per person (from history) — the live store only holds the
  // latest value, which the network adapters overwrite with "away".
  let lastZones = $state<Record<string, LastZone>>({});
  async function loadLastZones() {
    try { lastZones = await api.presenceLastLocations(); } catch { /* keep prior */ }
  }

  // Who the household curated OUT of the panel (a GLOBAL display choice; only an
  // admin edits it). Fetched once — it changes rarely and only from this UI.
  let hidden = $state<Set<string>>(new Set());
  let editing = $state(false);
  async function loadHidden() {
    try { hidden = new Set((await api.presenceHidden()).hidden); } catch { /* keep prior */ }
  }
  async function toggleHidden(entityId: string) {
    const next = new Set(hidden);
    if (next.has(entityId)) next.delete(entityId); else next.add(entityId);
    const prev = hidden;
    hidden = next; // optimistic — persist immediately, revert on failure
    try {
      await api.setPresenceHidden([...next]);
    } catch {
      hidden = prev;
      toasts.error(t("presence.saveError"));
    }
  }

  // Wall-clock tick so staleness re-evaluates as time passes (not just on events).
  let now = $state(Date.now());
  let timer: ReturnType<typeof setInterval>;
  let zoneTimer: ReturnType<typeof setInterval>;
  onMount(() => {
    void loadLastZones();
    void loadHidden();
    timer = setInterval(() => (now = Date.now()), 30_000);
    zoneTimer = setInterval(() => void loadLastZones(), 60_000); // a new zone arriving rarely — refresh gently
  });
  onDestroy(() => { clearInterval(timer); clearInterval(zoneTimer); });

  const allPeople = $derived(persons(devices.list, now));
  const people = $derived(allPeople.filter((p) => !hidden.has(p.entityId)));
  // Edit mode shows EVERYONE (so an admin can unhide); otherwise the curated set.
  const shown = $derived(editing ? allPeople : people);
</script>

{#if allPeople.length}
  <!-- One row: a person and where they are (the last real place, never a placeless
       "away": green when there now, amber when only last-known, muted when no zone
       was ever seen), then Edit. While editing everyone shows and a press takes the
       person in or out of the row instead of opening the map. -->
  {#if faces}
  <section class="{cls} flex items-center gap-1" aria-label={t("presence.title")}>
    {#each people as p (p.entityId)}
      {const st = $derived(presenceStatus(p, lastZones[p.entityId], now))}
      <button type="button" title="{p.name} · {st.text}" onclick={() => (mapPerson = p)}
        class="grid size-7 place-items-center rounded-full border-2 bg-black/40 text-s font-semibold backdrop-blur
          {st.tone === 'present' ? 'border-dida-ok text-white' : st.tone === 'lastKnown' ? 'border-dida-warn text-white/80' : 'border-white/20 text-white/50'}">
        {p.name.slice(0, 1).toUpperCase()}
      </button>
    {/each}
  </section>
  {:else}
  <section class="{cls} flex items-center gap-1.5" aria-label={t("presence.title")}>
    <div class="flex min-w-0 flex-1 gap-1.5 overflow-x-auto">
      {#each shown as p (p.entityId)}
        {const st = $derived(presenceStatus(p, lastZones[p.entityId], now))}
        {const isHidden = $derived(hidden.has(p.entityId))}
<span class="shrink-0">        <Button size="small" selected={editing && !isHidden}
          title={editing ? t(isHidden ? "presence.hiddenTag" : "presence.shown") : `${p.name} · ${st.text}`}
          onclick={() => (editing ? toggleHidden(p.entityId) : (mapPerson = p))}>
          <span class="whitespace-nowrap"><span class="font-semibold">{p.name}</span><span class="text-dida-text-faint">&nbsp;·&nbsp;</span><span
              class={presenceToneClass[st.tone]} style:color={st.color}>{st.place}</span></span>
        </Button></span>
      {:else}
        <p class="text-s text-dida-text-faint">{t("presence.allHidden")}</p>
      {/each}
    </div>
    {#if auth.isAdmin}
      <Button size="small" selected={editing} onclick={() => (editing = !editing)}>{editing ? t("presence.editDone") : t("presence.edit")}</Button>
    {/if}
  </section>
  {/if}
{/if}

{#if mapPerson}
  <PresenceMap person={mapPerson} last={lastZones[mapPerson.entityId]} {now} onClose={() => (mapPerson = null)} />
{/if}
