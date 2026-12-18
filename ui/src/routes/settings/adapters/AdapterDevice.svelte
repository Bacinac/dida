<script lang="ts">
  // One thing an adapter reports, on one line: its name and, when something is
  // wrong, its state. Pressed, it shows what is set once — its name, type and
  // room — and its fields. A thing that is not a device (a calendar, a route)
  // has fields only: no type, no room, and no Remove, since the adapter would
  // publish it again.
  import type { Snippet } from "svelte";
  import { Input, OpenForm, Row, Select, State, Toggle, toasts, type MenuItem } from "#lib/kit/index.js";
  import { api } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { DEVICE_TYPES, typeLabel } from "#lib/capabilities.js";
  import { devices } from "#lib/store.svelte.js";
  import { t } from "#lib/i18n/index.js";
  import FieldRows from "./FieldRows.svelte";
  import { deviceArea, deviceKind, isDevice, type DeviceGroup } from "./adapterDevices.js";

  let {
    adapter,
    group,
    open = false,
    ontoggle,
    restore,
    onrestore,
    onremove,
    mark,
    inside,
  }: {
    adapter: string;
    group: DeviceGroup;
    open?: boolean;
    ontoggle?: (open: boolean) => void;
    /** Tuya's power-loss restore, when the adapter keeps one for this device */
    restore?: boolean;
    onrestore?: () => void;
    /** how this adapter removes the device; without it the device is deleted */
    onremove?: () => Promise<void>;
    /** the device's state as its adapter tells it, in place of reachability */
    mark?: Snippet;
    /** what this adapter adds inside the row, after the name, type and room */
    inside?: Snippet;
  } = $props();

  const cmp = (a: string, b: string) => a.localeCompare(b, "hr", { sensitivity: "base" });
  const types = DEVICE_TYPES.map((ty) => ({ value: ty, label: typeLabel(ty) })).sort((a, b) => cmp(a.label, b.label));
  const rooms = $derived(devices.sortedAreas.map((a) => ({ value: String(a.id), label: devices.roomLabel(a) })));
  const down = $derived(group.fields.some((f) => f.reachable === false));

  let name = $state("");
  let renaming = $state(false);
  $effect(() => {
    if (renaming) name = devices.deviceLabel(group.key) ?? group.name;
  });

  async function remove() {
    try {
      if (onremove) await onremove();
      else if (adapter === "tuya") await api.tuyaRemoveDevice(group.key);
      else await api.deleteDevice(group.key);
    } catch (e) {
      toasts.error(errMsg(e));
      return;
    }
    for (const id of Object.keys(devices.byId)) {
      const d = devices.byId[id];
      if (d.deviceKey === group.key || d.entityId === group.key) delete devices.byId[id];
    }
  }
  const menu = $derived<MenuItem[]>(
    isDevice(adapter) ? [{ label: t("common.remove"), danger: true, onpick: remove }] : [],
  );
</script>

<Row name={group.name} {menu} {open} {ontoggle}>
  {#snippet state()}
    {#if mark}{@render mark()}{:else if down}<State is="off">{t("card.unreachable")}</State>{/if}
  {/snippet}
  <div class="flex flex-wrap items-end gap-2">
    <OpenForm label={t("common.rename")} size="small" bind:open={renaming}
      dirty={name.trim() !== (devices.deviceLabel(group.key) ?? group.name)}
      onsave={() => devices.renameDevice(group.key, name.trim())}>
      <Input id="name-{group.key}" bind:value={name} placeholder={devices.deviceRawName(group.key) ?? group.name} />
    </OpenForm>
    {#if isDevice(adapter) && !renaming}
      <Select id="kind-{group.key}" value={deviceKind(group.key)} options={types} placeholder={t("adapters.deviceType")}
        onchange={(v) => devices.setDeviceType(group.key, v)} />
      <Select id="room-{group.key}" value={String(deviceArea(group.key) ?? "")} options={rooms} none={t("adapters.noRoom")}
        onchange={(v) => devices.setDeviceArea(group.key, v ? Number(v) : null)} />
    {/if}
    {#if restore !== undefined && !renaming}
      <span class="flex items-center gap-2 text-s">
        <Toggle size="small" checked={restore} label={t("tuya.restore")} onclick={onrestore} />{t("tuya.restore")}
      </span>
    {/if}
  </div>
  {@render inside?.()}
  <FieldRows fields={group.fields} />
</Row>
