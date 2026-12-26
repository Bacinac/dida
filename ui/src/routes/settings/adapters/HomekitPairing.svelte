<script lang="ts">
  // HomeKit accessories join by pairing: found on the LAN, then paired with
  // the setup code from their label. Paired ones are devices like any other.
  import { Button, Input, Row, toasts } from "#lib/kit/index.js";
  import { api, type HomekitDevice } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";

  let found = $state<HomekitDevice[]>([]);
  let searched = $state(false);
  let searching = $state(false);
  const pins = $state<Record<string, string>>({});
  const names = $state<Record<string, string>>({});
  let pairing = $state<string | null>(null);

  async function search() {
    searching = true;
    try {
      found = ((await api.homekitDiscovered()).devices ?? [])
        .sort((a, b) => a.name.localeCompare(b.name, "hr", { sensitivity: "base" }));
      searched = true;
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      searching = false;
    }
  }
  async function pair(d: HomekitDevice) {
    pairing = d.device_id;
    try {
      const r = await api.homekitPair(d.device_id, pins[d.device_id] ?? "", names[d.device_id] ?? d.name);
      toasts.success(`${t("homekit.paired")} ${r.name}`);
      pins[d.device_id] = "";
      await search();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      pairing = null;
    }
  }
</script>

<div>
  <Button size="small" onclick={search} disabled={searching}>{searching ? t("homekit.searching") : t("homekit.discover")}</Button>
</div>
{#if searched && !found.length}
  <p class="text-s text-dida-text-faint">{t("homekit.none")}</p>
{/if}
{#if found.length}
  <div class="flex flex-col">
    {#each found as d (d.device_id)}
      <Row name={d.name}>
        {#snippet value()}
          {#if d.pairable}
            <Input id="hk-name-{d.device_id}" bind:value={names[d.device_id]} placeholder={d.name} />
            <Input id="hk-pin-{d.device_id}" bind:value={pins[d.device_id]} placeholder="123-45-678" chars={10} />
            <Button tone="primary" size="small" onclick={() => pair(d)}
              disabled={pairing === d.device_id || !(pins[d.device_id] ?? "").trim()}
            >{pairing === d.device_id ? t("homekit.pairing") : t("homekit.pair")}</Button>
          {:else}
            <span class="text-s text-dida-text-faint">{t("homekit.alreadyPaired")}</span>
          {/if}
        {/snippet}
      </Row>
    {/each}
  </div>
{/if}
