<script lang="ts">
  import { Button, Input, Picks, Select, formatNumber } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import { typeLabel, adapterLabel } from "#lib/capabilities.js";
  import { devices } from "#lib/store.svelte.js";

  let {
    q = $bindable(),
    room = $bindable(),
    type = $bindable(),
    adapter = $bindable(),
    onlyOn = $bindable(),
    groupBy = $bindable(),
    types,
    adapters,
    visible,
    total,
  }: {
    q: string;
    room: string;
    type: string;
    adapter: string;
    onlyOn: boolean;
    groupBy: string;
    types: string[];
    adapters: string[];
    visible: number;
    total: number;
  } = $props();

  const rooms = $derived(devices.sortedAreas);
  const active = $derived(
    !!q || room !== "all" || type !== "all" || adapter !== "all" || onlyOn,
  );

  const GROUPS: { key: string; labelKey: "filter.room" | "filter.type" | "filter.source" }[] = [
    { key: "room", labelKey: "filter.room" },
    { key: "type", labelKey: "filter.type" },
    { key: "adapter", labelKey: "filter.source" },
  ];

  function clear() {
    q = "";
    room = "all";
    type = "all";
    adapter = "all";
    onlyOn = false;
  }

</script>

<div class="mb-4 flex flex-col gap-2 rounded-lg border border-dida-border bg-dida-panel p-3">
  <div class="flex flex-wrap items-center gap-2">
    <div class="min-w-[10rem] flex-1">
      <Input bind:value={q} label={t("filter.search")} placeholder={t("filter.search")} wide />
    </div>

    <Select bind:value={room} label={t("filter.room")} options={[
      { value: "all", label: `${t("filter.room")}: ${t("filter.all")}` },
      ...rooms.map((a) => ({ value: String(a.id), label: devices.roomLabel(a) })),
      { value: "none", label: t("room.unassigned") },
    ]} />

    <Select bind:value={type} label={t("filter.type")} options={[
      { value: "all", label: `${t("filter.type")}: ${t("filter.all")}` },
      ...types.map((ty) => ({ value: ty, label: typeLabel(ty) })),
    ]} />

    {#if adapters.length > 1}
      <Select bind:value={adapter} label={t("filter.source")} options={[
        { value: "all", label: `${t("filter.source")}: ${t("filter.all")}` },
        ...adapters.map((ad) => ({ value: ad, label: adapterLabel(ad) })),
      ]} />
    {/if}

    <Button selected={onlyOn} onclick={() => (onlyOn = !onlyOn)}>⚡ {t("filter.onlyOn")}</Button>
  </div>

  <div class="flex flex-wrap items-center gap-2 text-m">
    <span class="text-dida-text-faint">{t("filter.groupBy")}:</span>
    <div class="flex gap-1">
      <Picks picks={GROUPS.map((g) => ({ key: g.key, label: t(g.labelKey) }))} chosen={[groupBy]} onpick={(k) => (groupBy = k)} />
    </div>

    <span class="ml-auto text-dida-text-faint">
      {formatNumber(visible, { maximumFractionDigits: 1 })} / {formatNumber(total, { maximumFractionDigits: 1 })}
    </span>
    {#if active}
      <Button size="small" onclick={clear}>{t("filter.clear")}</Button>
    {/if}
  </div>
</div>
