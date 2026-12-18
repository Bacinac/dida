<script lang="ts">
  // A hub device command: which device, which of its commands. The device list puts
  // the activity's own devices first.
  import { Select, type Option } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import type { HubAction, HubDevice } from "./renderer.js";
  import { commandNames } from "./keys.js";

  let { action, devices, own = [] }: { action: HubAction; devices: HubDevice[]; own?: string[] } = $props();

  const byName = (a: HubDevice, b: HubDevice) => a.name.localeCompare(b.name, "hr", { sensitivity: "base" });
  const ordered = $derived([
    ...devices.filter((d) => own.includes(String(d.id))).sort(byName),
    ...devices.filter((d) => !own.includes(String(d.id))).sort(byName),
  ]);
  const device = $derived(devices.find((d) => String(d.id) === String(action.deviceId)));
  const commands = $derived(commandNames(device));
  const deviceOptions = $derived<Option[]>(ordered.map((d) => ({ value: String(d.id), label: d.name })));
  const commandOptions = $derived<Option[]>(commands.map((c) => ({ value: c, label: c })));

  function pickDevice(id: string) {
    action.deviceId = id;
    const names = commandNames(devices.find((d) => String(d.id) === id));
    if (!names.includes(action.command ?? "")) action.command = names[0] ?? "";
  }
</script>

<Select value={String(action.deviceId ?? "")} options={deviceOptions} label={t("remote.keys.device")} onchange={pickDevice} />
<Select bind:value={() => action.command ?? "", (v) => (action.command = v)} options={commandOptions} label={t("remote.keys.command")} />
