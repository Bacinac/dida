<script lang="ts">
  // Tuya: devices are pulled from the cloud account with their local keys and
  // found on the LAN, then added; each added device may restore its power
  // state after an outage.
  import { onMount } from "svelte";
  import { Button, Row, State, toasts } from "#lib/kit/index.js";
  import { api, type TuyaCloudDevice } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import AdapterDevice from "./AdapterDevice.svelte";
  import { adapterDevices } from "./adapterDevices.js";

  let found = $state<TuyaCloudDevice[]>([]);
  let fetched = $state(false);
  let busy = $state(false);
  const addable = $derived(found.filter((d) => d.online && !d.already));
  const cmp = (a: TuyaCloudDevice, b: TuyaCloudDevice) => a.name.localeCompare(b.name, "hr", { sensitivity: "base" });

  async function pull() {
    busy = true;
    try {
      found = (await api.tuyaCloudDevices()).devices.sort(cmp);
      fetched = true;
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }
  async function add(ids: string[]) {
    if (!ids.length) return;
    busy = true;
    try {
      await api.tuyaCloudAdd(ids);
      await pull();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }

  let restore = $state<Record<string, { restore: boolean }>>({});
  onMount(async () => {
    try { restore = (await api.tuyaDeviceOptions()).devices; } catch (e) { toasts.error(errMsg(e)); }
  });
  const bare = (key: string) => (key.startsWith("tuya:") ? key.slice(5) : key);
  async function flip(key: string) {
    const on = !restore[bare(key)]?.restore;
    try {
      await api.tuyaSetRestore(bare(key), on);
      restore = { ...restore, [bare(key)]: { restore: on } };
    } catch (e) {
      toasts.error(errMsg(e));
    }
  }
  let openKey = $state<string | null>(null);
</script>

<div class="flex flex-wrap items-center gap-2">
  <Button size="small" onclick={pull} disabled={busy}>{busy ? t("tuya.cloud.fetching") : t("tuya.cloud.fetch")}</Button>
  {#if addable.length > 1}
    <Button tone="primary" size="small" onclick={() => add(addable.map((d) => d.id))} disabled={busy}>{t("tuya.cloud.addAll")}</Button>
  {/if}
</div>
{#if fetched && !found.length}
  <p class="text-s text-dida-text-faint">{t("tuya.cloud.none")}</p>
{/if}
{#if found.length}
  <div class="flex flex-col">
    {#each found as d (d.id)}
      <Row name={d.name}>
        {#snippet state()}
          {#if !d.already && !d.online}<State is="off">{t("tuya.cloud.offline")}</State>{/if}
        {/snippet}
        {#snippet value()}
          <span class="font-mono text-s text-dida-text-faint">{d.cloud ? t("tuya.cloud.viaCloud") : (d.ip ?? t("tuya.cloud.notFound"))}</span>
          {#if d.already}
            <span class="text-s text-dida-text-faint">{t("settings.configured")}</span>
          {:else if d.online}
            <Button tone="primary" size="small" onclick={() => add([d.id])} disabled={busy}>{t("discover.add")}</Button>
          {/if}
        {/snippet}
      </Row>
    {/each}
  </div>
{/if}
{#each adapterDevices("tuya") as g (g.key)}
  <AdapterDevice adapter="tuya" group={g} open={openKey === g.key} ontoggle={(o) => (openKey = o ? g.key : null)}
    restore={restore[bare(g.key)]?.restore} onrestore={() => flip(g.key)} />
{/each}
