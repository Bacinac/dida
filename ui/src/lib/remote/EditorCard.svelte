<script lang="ts">
  // One editor for everything the Elite shows: the activities screen, an activity's or a
  // device's keys and screen buttons, or Home. The preview beside it shows the same screen.
  import { Card, SaveButton, Select, toasts, type Option } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t, type MessageKey } from "#lib/i18n/index.js";
  import type { HubPage } from "./hub.svelte.js";
  import ActivitiesEditor from "./ActivitiesEditor.svelte";
  import ButtonsEditor from "./ButtonsEditor.svelte";
  import HomeEditor from "./HomeEditor.svelte";

  let { hub, target = $bindable("activities") }: {
    hub: HubPage;
    /** "activities", "house", "activities/<id>" or "devices/<id>" */
    target?: string;
  } = $props();

  let saving = $state(false);
  let open = $state(false);

  const LAYOUTS: { v: string; k: MessageKey }[] = [
    { v: "grid", k: "remote.scr.grid" }, { v: "list", k: "remote.scr.list" }, { v: "carousel", k: "remote.scr.carousel" },
  ];

  const devices = $derived([...hub.devices].sort((a, b) => a.name.localeCompare(b.name, "hr", { sensitivity: "base" })));
  // Activities keep the hub's display order: that is the order the remote shows them in.
  const targets = $derived<Option[]>([
    { value: "activities", label: t("remote.screen.activities") },
    { value: "house", label: t("remote.screen.house") },
    ...hub.kept.map((a) => ({ value: `activities/${a.id}`, label: a.name, group: t("remote.screen.commands") })),
    ...devices.map((d) => ({ value: `devices/${d.id}`, label: d.name, group: t("remote.keys.devices") })),
  ]);
  const layouts = $derived<Option[]>(LAYOUTS.map((l) => ({ value: l.v, label: t(l.k) })));
  const blocked = $derived(
    hub.activities.some((a) => !a.name.trim())
      || (hub.mappingEdit?.house ?? []).some((x) => !x.label.trim() || !x.entity)
      || Object.values(hub.mappingEdit?.activities ?? {}).concat(Object.values(hub.mappingEdit?.devices ?? {}))
        .some((b) => (b.screen_buttons ?? []).some((s) => !s.label.trim())),
  );

  async function save() {
    saving = true;
    try {
      await hub.saveAll();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      saving = false;
    }
  }
</script>

<Card title={t("remote.editor.title")} collapsible ontoggle={(o) => (open = o)}>
  {#snippet actions()}
    {#if open || hub.dirty}<SaveButton size="small" dirty={hub.dirty} {saving} {blocked} onclick={save} />{/if}
  {/snippet}
  <div class="grid gap-4">
    <div class="flex flex-wrap items-center gap-2">
      <Select bind:value={target} options={targets} label={t("remote.editor.target")} />
      {#if (target === "activities" || target === "house") && hub.screenEdit}
        <Select bind:value={hub.screenEdit.layout} options={layouts} label={t("remote.scr.layout")} />
      {/if}
    </div>

    {#if target === "activities"}
      <ActivitiesEditor {hub} />
    {:else if target === "house"}
      {#if hub.mappingEdit}<HomeEditor {hub} />{/if}
    {:else if hub.mappingEdit}
      <ButtonsEditor {hub} {target} />
    {/if}
  </div>
</Card>
