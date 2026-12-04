<script lang="ts">
  // One editor for everything the Elite shows: the activities screen, an activity's or a
  // device's keys and screen buttons, or Home. The preview beside it shows the same screen.
  import { Card, SaveButton, toasts } from "#lib/kit/index.js";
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

  const LAYOUTS: { v: string; k: MessageKey }[] = [
    { v: "grid", k: "remote.scr.grid" }, { v: "list", k: "remote.scr.list" }, { v: "carousel", k: "remote.scr.carousel" },
  ];

  const devices = $derived([...hub.devices].sort((a, b) => a.name.localeCompare(b.name, "hr")));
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

<Card title={t("remote.editor.title")}>
  {#snippet actions()}
    <SaveButton size="small" dirty={hub.dirty} {saving} {blocked} onclick={save} />
  {/snippet}
  <div class="grid gap-4">
    <div class="flex flex-wrap items-center gap-2">
      <select bind:value={target} class="w-full max-w-xs" aria-label={t("remote.editor.target")}>
        <option value="activities">{t("remote.screen.activities")}</option>
        <option value="house">{t("remote.screen.house")}</option>
        <optgroup label={t("remote.screen.commands")}>
          {#each hub.kept as a (a.id)}<option value={`activities/${a.id}`}>{a.name}</option>{/each}
        </optgroup>
        <optgroup label={t("remote.keys.devices")}>
          {#each devices as d (d.id)}<option value={`devices/${d.id}`}>{d.name}</option>{/each}
        </optgroup>
      </select>
      {#if (target === "activities" || target === "house") && hub.screenEdit}
        <select bind:value={hub.screenEdit.layout} aria-label={t("remote.scr.layout")}>
          {#each LAYOUTS as l (l.v)}<option value={l.v}>{t(l.k)}</option>{/each}
        </select>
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
