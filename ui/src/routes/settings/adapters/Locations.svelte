<script lang="ts">
  // The locations of a camera adapter — one Frigate or BABA install each —
  // with the cameras that report from it under it, matched by the camera's
  // site. Removing a location removes its cameras; it is the only thing that
  // does, since an adapter never prunes across installs.
  import { Row, State, toasts } from "#lib/kit/index.js";
  import { api, type AdapterField } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import AdapterDevice from "./AdapterDevice.svelte";
  import RecordForm from "./RecordForm.svelte";
  import { adapterDevices, cameraSite, countOf, siteKey, type DeviceGroup } from "./adapterDevices.js";

  let {
    adapter,
    field,
    onchange,
  }: {
    adapter: string;
    field: AdapterField;
    onchange: () => Promise<void>;
  } = $props();

  const address = $derived(field.items?.find((i) => i.required)?.key ?? "");
  const shown = (values: Record<string, string>) => values.name || values[address] || "";
  const records = $derived(
    [...(field.records ?? [])].sort((a, b) =>
      shown(a.values).localeCompare(shown(b.values), "hr", { sensitivity: "base" })),
  );
  const bySite = $derived.by(() => {
    const m = new Map<string, DeviceGroup[]>();
    for (const g of adapterDevices(adapter)) {
      const k = siteKey(cameraSite(g));
      let groups = m.get(k);
      if (!groups) m.set(k, (groups = []));
      groups.push(g);
    }
    return m;
  });
  const orphans = $derived(
    [...bySite.entries()].filter(([k]) => !records.some((r) => r.key === k)).flatMap(([, gs]) => gs),
  );

  let openKey = $state<string | null>(null);
  let openCamera = $state<string | null>(null);

  async function remove(key: string) {
    try {
      await api.removeRecord(adapter, field.key, key);
      await onchange();
    } catch (e) {
      toasts.error(errMsg(e));
    }
  }
</script>

{#each records as r (r.key)}
  {const cams = $derived(bySite.get(r.key) ?? [])}
  <Row name={r.values.name || r.values[address]} open={openKey === r.key}
    ontoggle={(o) => (openKey = o ? r.key : null)}
    menu={[{ label: t("common.remove"), danger: true, onpick: () => void remove(r.key) }]}>
    {#snippet value()}<span class="text-s text-dida-text-faint">{countOf(adapter, cams.length)}</span>{/snippet}
    <div>
      <RecordForm {adapter} {field} record={r} label={t("adapters.editConn")} onsaved={onchange} onerror={(e) => { toasts.error(errMsg(e)); }} />
    </div>
    {#each cams as g (g.key)}
      <AdapterDevice {adapter} group={g} open={openCamera === g.key} ontoggle={(o) => (openCamera = o ? g.key : null)} />
    {/each}
  </Row>
{/each}
{#each orphans as g (g.key)}
  <AdapterDevice {adapter} group={g} open={openCamera === g.key} ontoggle={(o) => (openCamera = o ? g.key : null)}>
    {#snippet mark()}<State is="attention">{t("adapters.noLocation")}</State>{/snippet}
  </AdapterDevice>
{/each}
<div>
  <RecordForm {adapter} {field} label={t("adapters.addLocation")} onsaved={onchange} onerror={(e) => { toasts.error(errMsg(e)); }} />
</div>
