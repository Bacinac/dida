<script lang="ts">
  import { onMount, tick } from "svelte";
  import { api, type Zone } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { devices } from "#lib/store.svelte.js";
  import { freeZoneName, persons } from "#lib/presence.js";
  import { Button, Card, Input, SaveButton, Tag, Toggle, dialog, formatNumber } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import { auth } from "#lib/auth.svelte.js";
  import ZoneMap from "#lib/ZoneMap.svelte";

  let zones = $state<Zone[]>([]);
  let nzName = $state("");
  let nzLat = $state("");
  let nzLon = $state("");
  let nzRadius = $state("100");
  let nzHome = $state(false);
  let zoneMsg = $state<string | null>(null);
  let editZoneId = $state<number | null>(null);
  let ezName = $state("");
  let ezLat = $state("");
  let ezLon = $state("");
  let ezRadius = $state("");

  async function loadZones() {
    if (!auth.isAdmin) return;
    try { zones = await api.listZones(); } catch { zones = []; }
  }
  async function addZone() {
    zoneMsg = null;
    const name = nzName.trim();
    const latitude = Number(nzLat), longitude = Number(nzLon), radius_m = Number(nzRadius);
    if (!name || !Number.isFinite(latitude) || !Number.isFinite(longitude) || !(radius_m > 0)) { zoneMsg = t("zones.invalid"); return; }
    try {
      await api.createZone({ name, latitude, longitude, radius_m, is_home: nzHome });
      nzName = ""; nzLat = ""; nzLon = ""; nzRadius = "100"; nzHome = false;
      await loadZones();
    } catch (e) { zoneMsg = errMsg(e); }
  }
  function startEditZone(z: Zone) {
    editZoneId = z.id; ezName = z.name; ezLat = String(z.latitude); ezLon = String(z.longitude); ezRadius = String(z.radius_m); zoneMsg = null;
  }
  async function saveZone(z: Zone) {
    const name = ezName.trim();
    const latitude = Number(ezLat), longitude = Number(ezLon), radius_m = Number(ezRadius);
    if (!name || !Number.isFinite(latitude) || !Number.isFinite(longitude) || !(radius_m > 0)) { zoneMsg = t("zones.invalid"); return; }
    try { await api.updateZone(z.id, { name, latitude, longitude, radius_m }); editZoneId = null; await loadZones(); }
    catch (e) { zoneMsg = errMsg(e); }
  }
  async function setHomeZone(z: Zone) {
    try { await api.updateZone(z.id, { is_home: true }); await loadZones(); }
    catch (e) { zoneMsg = errMsg(e); }
  }
  async function removeZone(z: Zone) {
    const ok = await dialog.confirm({ title: t("common.delete"), message: t("zones.confirmDelete", { name: z.name }), confirmLabel: t("common.delete"), danger: true });
    if (!ok) return;
    try { await api.deleteZone(z.id); await loadZones(); }
    catch (e) { zoneMsg = errMsg(e); }
  }
  async function createZoneAt(latitude: number, longitude: number) {
    zoneMsg = null;
    try {
      const z = await api.createZone({ name: freeZoneName(zones, t("zones.newName")), latitude, longitude, radius_m: 100, is_home: false });
      await loadZones();
      startEditZone(z);
      await tick();
      document.getElementById(`zone-name-${z.id}`)?.focus();
    } catch (e) { zoneMsg = errMsg(e); }
  }
  async function moveZone(id: number, latitude: number, longitude: number) {
    try { await api.updateZone(id, { latitude, longitude }); await loadZones(); }
    catch (e) { zoneMsg = errMsg(e); }
  }

  const people = $derived(
    persons(devices.list, Date.now())
      .filter((p) => p.lat !== null && p.lon !== null)
      .map((p) => ({ name: p.name, lat: p.lat as number, lon: p.lon as number, location: p.location, stale: p.stale })),
  );

  // Clicking a zone row flies the map to it (a fresh object re-triggers the map).
  let focusZone = $state<{ lat: number; lon: number } | null>(null);
  function focusOn(z: Zone) {
    focusZone = { lat: z.latitude, lon: z.longitude };
  }
  onMount(loadZones);
</script>

{#if !auth.isAdmin}
  <p class="text-m text-dida-text-muted">{t("settings.adminOnly")}</p>
{:else}
  <Card>
    <div class="mb-4"><ZoneMap {zones} {people} focus={focusZone} onCreate={createZoneAt} onMove={moveZone} placeButton /></div>
    <div class="mb-4 flex flex-wrap items-end gap-2">
      <Input bind:value={nzName} placeholder={t("zones.name")} label={t("zones.name")} />
      <Input type="number" step="any" bind:value={nzLat} placeholder={t("zones.lat")} label={t("zones.lat")} chars={17} mono />
      <Input type="number" step="any" bind:value={nzLon} placeholder={t("zones.lon")} label={t("zones.lon")} chars={17} mono />
      <Input type="number" min={0} bind:value={nzRadius} placeholder={t("zones.radius")} label={t("zones.radius")} chars={6} mono />
      <label class="tap flex items-center gap-1.5 text-m text-dida-text-muted">
        <Toggle size="small" checked={nzHome} onclick={() => (nzHome = !nzHome)} label={t("zones.home")} />{t("zones.home")}
      </label>
      <Button tone="primary" onclick={addZone}>{t("zones.add")}</Button>
      {#if zoneMsg}<span class="text-s text-dida-danger">{zoneMsg}</span>{/if}
    </div>
    <div class="overflow-x-auto">
    <table class="w-full text-m">
      <thead class="text-left text-s text-dida-text-muted">
        <tr>
          <th class="py-1 font-medium">{t("zones.name")}</th>
          <th class="py-1 font-medium">{t("zones.lat")}</th>
          <th class="py-1 font-medium">{t("zones.lon")}</th>
          <th class="py-1 font-medium">{t("zones.radius")}</th>
          <th class="py-1"></th>
        </tr>
      </thead>
      <tbody>
        {#each zones as z (z.id)}
          <tr class="border-t border-dida-border/60">
            <td class="py-1.5 font-medium">
              {#if editZoneId === z.id}
                <Input id="zone-name-{z.id}" bind:value={ezName} label={t("zones.name")} maxlength={64} chars={16} />
              {:else}
                <button type="button" onclick={() => { focusOn(z); }} class="tap text-left hover:text-dida-accent" title={t("zones.zoomTo")}>{z.name}</button>
              {/if}
              {#if z.is_home}<Tag tone="busy">{t("zones.home")}</Tag>{/if}
            </td>
            {#if editZoneId === z.id}
              <td class="py-1.5"><Input type="number" step="any" bind:value={ezLat} label={t("zones.lat")} chars={9} mono /></td>
              <td class="py-1.5"><Input type="number" step="any" bind:value={ezLon} label={t("zones.lon")} chars={9} mono /></td>
              <td class="py-1.5"><Input type="number" min={0} bind:value={ezRadius} label={t("zones.radius")} chars={5} mono /></td>
              <td class="py-1.5 text-right">
                <SaveButton size="small" dirty={!(ezName.trim() === z.name && Number(ezLat) === z.latitude && Number(ezLon) === z.longitude && Number(ezRadius) === z.radius_m)} onclick={() => saveZone(z)} />
                <Button size="small" onclick={() => { editZoneId = null; }} label={t("common.cancel")}>✕</Button>
              </td>
            {:else}
              <td class="py-1.5 font-mono tabular-nums">{formatNumber(z.latitude, { maximumFractionDigits: 5 })}</td>
              <td class="py-1.5 font-mono tabular-nums">{formatNumber(z.longitude, { maximumFractionDigits: 5 })}</td>
              <td class="py-1.5 font-mono tabular-nums">{formatNumber(z.radius_m, { maximumFractionDigits: 1 })}</td>
              <td class="py-1.5 text-right">
                {#if !z.is_home}
                  <Button size="small" onclick={() => setHomeZone(z)}>{t("zones.setHome")}</Button>
                {/if}
                <span class="ml-1"><Button size="small" onclick={() => { startEditZone(z); }}>{t("common.edit")}</Button></span>
                <span class="ml-1"><Button tone="danger" size="small" onclick={() => removeZone(z)}>{t("common.delete")}</Button></span>
              </td>
            {/if}
          </tr>
        {:else}
          <tr><td class="py-2 text-s text-dida-text-faint" colspan="5">{t("zones.empty")}</td></tr>
        {/each}
      </tbody>
    </table>
    </div>
  </Card>
{/if}
