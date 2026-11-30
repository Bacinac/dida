<script lang="ts">
  // A hub device command: which device, which of its commands. The device list puts
  // the activity's own devices first.
  import { t } from "#lib/i18n/index.js";
  import type { HubAction, HubDevice } from "./renderer.js";
  import { commandNames } from "./keys.js";

  let { action, devices, own = [] }: { action: HubAction; devices: HubDevice[]; own?: string[] } = $props();

  const byName = (a: HubDevice, b: HubDevice) => a.name.localeCompare(b.name, "hr");
  const ordered = $derived([
    ...devices.filter((d) => own.includes(String(d.id))).sort(byName),
    ...devices.filter((d) => !own.includes(String(d.id))).sort(byName),
  ]);
  const device = $derived(devices.find((d) => String(d.id) === String(action.deviceId)));
  const commands = $derived(commandNames(device));

  function pickDevice(id: string) {
    action.deviceId = id;
    const names = commandNames(devices.find((d) => String(d.id) === id));
    if (!names.includes(action.command ?? "")) action.command = names[0] ?? "";
  }
</script>

<select class="max-w-40" value={String(action.deviceId ?? "")} onchange={(e) => pickDevice(e.currentTarget.value)} aria-label={t("remote.keys.device")}>
  {#each ordered as d (d.id)}<option value={String(d.id)}>{d.name}</option>{/each}
</select>
<select class="max-w-40" bind:value={action.command} aria-label={t("remote.keys.command")}>
  {#if action.command && !commands.includes(action.command)}<option value={action.command}>{action.command}</option>{/if}
  {#each commands as c (c)}<option value={c}>{c}</option>{/each}
</select>
