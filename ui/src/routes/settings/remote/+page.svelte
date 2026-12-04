<script lang="ts">
  // Settings → Remote: everything the Elite shows, edited as drafts DIDA keeps and
  // sent to the hub in one step. What a press does beyond the hub's own commands is
  // DIDA rules.
  import { onMount } from "svelte";
  import { Button, Notice } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import { HubPage } from "#lib/remote/hub.svelte.js";
  import type { EliteView } from "#lib/remote/renderer.js";
  import StatusCard from "#lib/remote/StatusCard.svelte";
  import NotifyCard from "#lib/remote/NotifyCard.svelte";
  import SoftwareCard from "#lib/remote/SoftwareCard.svelte";
  import ActivitiesCard from "#lib/remote/ActivitiesCard.svelte";
  import KeysCard from "#lib/remote/KeysCard.svelte";
  import ScreenCard from "#lib/remote/ScreenCard.svelte";
  import DevicesCard from "#lib/remote/DevicesCard.svelte";
  import HomeCard from "#lib/remote/HomeCard.svelte";
  import EliteScreen from "#lib/remote/EliteScreen.svelte";

  const hub = new HubPage();

  let target = $state("");
  let view = $state<EliteView>("activities");
  let active = $state("");

  const battery = $derived(hub.slots.find((s) => s.slot === hub.slot)?.battery.percent ?? 100);

  onMount(() => hub.load());

  // The preview follows what is being edited: an activity's keys show its buttons.
  $effect(() => {
    const [section, ref] = target.split("/");
    if (section === "activities" && ref) {
      active = ref;
      view = "commands";
    }
  });
</script>

{#if hub.loading && !hub.status}
  <p class="text-m text-dida-text-faint">{t("remote.loading")}</p>
{:else if hub.error}
  <div class="grid max-w-3xl gap-3">
    <Notice tone="err"><p>{t("remote.unavailable", { error: hub.error })}</p></Notice>
    <div><Button onclick={() => hub.load()}>{t("remote.retry")}</Button></div>
  </div>
{:else}
  <div class="grid max-w-6xl gap-4 lg:grid-cols-[minmax(0,1fr)_auto]">
    <div class="grid min-w-0 content-start gap-4">
      <StatusCard {hub} />
      <NotifyCard {hub} />
      <SoftwareCard {hub} />
      <ActivitiesCard {hub} />
      {#if hub.mappingEdit}<KeysCard {hub} bind:target /><HomeCard {hub} />{/if}
      {#if hub.screenEdit}<ScreenCard {hub} />{/if}
      <DevicesCard {hub} />
    </div>
    {#if hub.preview}
      <aside class="lg:sticky lg:top-4 lg:self-start" aria-label={t("remote.preview")}>
        <EliteScreen config={hub.preview} bind:view bind:active {battery} />
      </aside>
    {/if}
  </div>
{/if}
