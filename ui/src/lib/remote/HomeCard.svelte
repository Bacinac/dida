<script lang="ts">
  // The Elite's Home screen: house actions, each a DIDA entity switched on a press.
  // The hub keeps an item's key, label, icon and hold; the entity and its command stay
  // in DIDA (harmony_house), which does the work when the press arrives.
  import { Button, Card, SaveButton, Tag, Toggle, toasts } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { devices, type Device } from "#lib/store.svelte.js";
  import EntityPicker, { pickerItem } from "#lib/EntityPicker.svelte";
  import { planCandidates } from "#lib/floorplanItems.js";
  import type { HubPage } from "./hub.svelte.js";
  import type { HubHouseItem } from "./renderer.js";
  import { HOUSE_MAX, houseItem } from "./house.js";
  import IconField from "./IconField.svelte";

  let { hub }: { hub: HubPage } = $props();

  let saving = $state(false);

  const switchable = $derived(planCandidates().filter((d) => d.capabilities.includes("on_off")));
  const items = $derived(switchable.map(pickerItem));
  const house = $derived(hub.mappingEdit?.house ?? []);

  function list(): HubHouseItem[] {
    return (hub.mappingEdit!.house ??= []);
  }

  function setEntity(i: number, id: string) {
    const d: Device | undefined = devices.list.find((x) => x.entityId === id);
    if (!d) return;
    const l = list();
    l[i] = houseItem(d, l.filter((_, k) => k !== i).map((x) => x.item), l[i]);
  }

  function add(id: string) {
    const d = devices.list.find((x) => x.entityId === id);
    if (d) list().push(houseItem(d, list().map((x) => x.item)));
  }

  function move(from: number, to: number) {
    const l = list();
    if (to < 0 || to >= l.length) return;
    const [x] = l.splice(from, 1);
    l.splice(to, 0, x);
  }

  async function save() {
    saving = true;
    try {
      await hub.saveMapping();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      saving = false;
    }
  }

  let adding = $state("");
</script>

<Card title={t("remote.house.title")}>
  {#snippet actions()}
    <SaveButton size="small" dirty={hub.mappingDirty} {saving}
      blocked={house.some((x) => !x.label.trim() || !x.entity)} onclick={save} />
  {/snippet}
  <div class="grid gap-2">
    {#each house as x, i (x.item)}
      <div class="flex flex-wrap items-center gap-2 rounded border border-dida-border p-2">
        <div class="min-w-48 flex-1">
          <EntityPicker value={x.entity ?? ""} {items} onchange={(id) => setEntity(i, id)} />
        </div>
        <input bind:value={x.label} maxlength="39" class="w-36" placeholder={t("remote.keys.label")} aria-label={t("remote.keys.label")} />
        <IconField {hub} bind:value={x.icon} name={x.label} />
        <span class="flex items-center gap-1 text-s">
          <Toggle size="small" checked={!!x.hold} label={t("remote.house.hold")} onclick={() => (x.hold = x.hold ? undefined : true)} />
          {t("remote.house.hold")}
        </span>
        {#if !x.label.trim()}<Tag tone="err">{t("remote.keys.needsLabel")}</Tag>{/if}
        {#if !x.entity || !switchable.some((d) => d.entityId === x.entity)}<Tag tone="err">{t("remote.house.needsEntity")}</Tag>{/if}
        <div class="ml-auto flex gap-1">
          <Button size="small" disabled={i === 0} label={t("remote.keys.up")} title={t("remote.keys.up")} onclick={() => move(i, i - 1)}>↑</Button>
          <Button size="small" disabled={i === house.length - 1} label={t("remote.keys.down")} title={t("remote.keys.down")} onclick={() => move(i, i + 1)}>↓</Button>
          <Button size="small" tone="danger" label={t("common.delete")} title={t("common.delete")} onclick={() => list().splice(i, 1)}>✕</Button>
        </div>
      </div>
    {:else}
      <p class="text-s text-dida-text-faint">{t("remote.house.empty")}</p>
    {/each}
    {#if house.length < HOUSE_MAX}
      <div class="max-w-sm">
        {#key house.length}
          <EntityPicker bind:value={adding} {items} placeholder={t("remote.house.add")} onchange={(id) => { add(id); adding = ""; }} />
        {/key}
      </div>
    {/if}
  </div>
</Card>
