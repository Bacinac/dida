<script lang="ts">
  // ESPHome's nodes: each one a device row whose state is the adapter's own
  // word on its link, and whose connection — address, encryption key,
  // password — is edited inside it.
  import { onMount } from "svelte";
  import { State, toasts } from "#lib/kit/index.js";
  import { api, type AdapterField, type NodeLink } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { devices } from "#lib/store.svelte.js";
  import { t } from "#lib/i18n/index.js";
  import AdapterDevice from "./AdapterDevice.svelte";
  import RecordForm from "./RecordForm.svelte";
  import { adapterDevices, deviceArea, suggestAreaId } from "./adapterDevices.js";

  let { field, onchange }: { field: AdapterField; onchange: () => Promise<void> } = $props();

  let links = $state<Record<string, NodeLink>>({});
  let adapterUp = $state(true);
  async function poll() {
    try {
      const r = await api.esphomeNodes();
      links = r.nodes;
      adapterUp = r.adapter_up;
    } catch { /* the adapter's own state is on its row */ }
  }
  onMount(() => {
    void poll();
    const id = setInterval(() => void poll(), 5000);
    return () => { clearInterval(id); };
  });

  const groups = $derived(adapterDevices("esphome"));
  const nodes = $derived(
    (field.records ?? []).map((r) => {
      const g = groups.find((x) => x.key === r.key);
      const name = devices.deviceLabel(r.key) ?? g?.name ?? (r.values.name || r.values.host || r.key);
      return { record: r, group: { key: r.key, name, fields: g?.fields ?? [] } };
    }).sort((a, b) => a.group.name.localeCompare(b.group.name, "hr", { sensitivity: "base" })),
  );
  const strays = $derived(groups.filter((g) => !(field.records ?? []).some((r) => r.key === g.key)));

  // A node seen for the first time takes the room its name points at, once.
  const roomed = new Set<string>();
  $effect(() => {
    for (const { group } of nodes) {
      if (roomed.has(group.key)) continue;
      if (deviceArea(group.key) != null) { roomed.add(group.key); continue; }
      const label = devices.deviceLabel(group.key) ?? devices.deviceRawName(group.key);
      if (!label) continue;
      roomed.add(group.key);
      const room = suggestAreaId(label);
      if (room != null) void devices.setDeviceArea(group.key, room);
    }
  });

  let openKey = $state<string | null>(null);
  const toggle = (key: string) => (o: boolean) => (openKey = o ? key : null);
  const fail = (e: unknown) => { toasts.error(errMsg(e)); };
  async function saved() {
    await onchange();
    await poll();
  }
</script>

{#each nodes as { record, group } (record.key)}
  {const link = $derived(links[record.key])}
  <AdapterDevice adapter="esphome" {group} open={openKey === record.key} ontoggle={toggle(record.key)}
    onremove={async () => { await api.removeRecord("esphome", field.key, record.key); await onchange(); }}>
    {#snippet mark()}
      {#if adapterUp && (link?.state ?? "connecting") === "connecting"}
        <State is="attention">{t("adapters.connecting")}</State>
      {:else if adapterUp && link?.state === "offline"}
        <State is="off">{t("card.unreachable")}</State>
      {:else if adapterUp && link?.state === "error"}
        <State is="fault">{t(`esphome.err.${link.code ?? "error"}`)}</State>
      {/if}
    {/snippet}
    {#snippet inside()}
      <div>
        <RecordForm adapter="esphome" {field} {record} label={t("adapters.editConn")} onsaved={saved} onerror={fail} />
      </div>
    {/snippet}
  </AdapterDevice>
{/each}
{#each strays as g (g.key)}
  <AdapterDevice adapter="esphome" group={g} open={openKey === g.key} ontoggle={toggle(g.key)} />
{/each}
<div>
  <RecordForm adapter="esphome" {field} label={t("esphome.addNode")} onsaved={saved} onerror={fail} />
</div>
