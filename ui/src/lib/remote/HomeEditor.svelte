<script lang="ts">
  // The Elite's Home screen: house actions, each a DIDA entity switched on a press.
  // The hub keeps an item's key, label, icon and hold; the entity and its command stay
  // in DIDA (harmony_house), which does the work when the press arrives.
  import { Input, Menu, State, Toggle, type MenuItem } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import { need } from "#lib/need.js";
  import { devices, type Device } from "#lib/store.svelte.js";
  import EntityPicker, { pickerItem } from "#lib/EntityPicker.svelte";
  import { planCandidates } from "#lib/floorplanItems.js";
  import type { HubPage } from "./hub.svelte.js";
  import type { HubHouseItem } from "./renderer.js";
  import { HOUSE_MAX, houseItem } from "./house.js";
  import IconField from "./IconField.svelte";

  let { hub }: { hub: HubPage } = $props();

  const switchable = $derived(planCandidates().filter((d) => d.capabilities.includes("on_off")));
  const items = $derived(switchable.map(pickerItem));
  const house = $derived(hub.mappingEdit?.house ?? []);

  function list(): HubHouseItem[] {
    return (need(hub.mappingEdit, "the key mapping under edit").house ??= []);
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
    if (x) l.splice(to, 0, x);
  }

  let adding = $state("");

  const rowMenu = (i: number): MenuItem[] => [
    { label: t("remote.keys.up"), disabled: i === 0, onpick: () => { move(i, i - 1); } },
    { label: t("remote.keys.down"), disabled: i === house.length - 1, onpick: () => { move(i, i + 1); } },
    { label: t("common.delete"), danger: true, onpick: () => list().splice(i, 1) },
  ];
</script>

<div class="grid gap-2">
  {#each house as x, i (x.item)}
    <div class="flex flex-wrap items-center gap-2 rounded border border-dida-border p-2">
      <div class="min-w-48 flex-1">
        <EntityPicker value={x.entity ?? ""} {items} onchange={(id) => { setEntity(i, id); }} />
      </div>
      <Input bind:value={x.label} maxlength={39} chars={16} placeholder={t("remote.keys.label")} label={t("remote.keys.label")} />
      <IconField {hub} bind:value={x.icon} name={x.label} />
      <span class="flex items-center gap-1 text-s">
        <Toggle size="small" checked={!!x.hold} label={t("remote.keys.hold")} onclick={() => (x.hold = x.hold ? undefined : true)} />
        {t("remote.keys.hold")}
      </span>
      {#if !x.label.trim()}<State is="fault">{t("remote.keys.needsLabel")}</State>{/if}
      {#if !x.entity || !switchable.some((d) => d.entityId === x.entity)}<State is="fault">{t("remote.house.needsEntity")}</State>{/if}
      <div class="ml-auto"><Menu items={rowMenu(i)} label={x.label} /></div>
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
