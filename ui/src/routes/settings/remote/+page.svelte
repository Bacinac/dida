<script lang="ts">
  // Settings → Remote: everything the Elite shows, edited as drafts DIDA keeps and
  // sent to the hub in one step. What a press does beyond the hub's own commands is
  // DIDA rules.
  import { onMount } from "svelte";
  import { Button, Notice } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import { HubPage } from "#lib/remote/hub.svelte.js";
  import StatusCard from "#lib/remote/StatusCard.svelte";
  import NotifyCard from "#lib/remote/NotifyCard.svelte";
  import SoftwareCard from "#lib/remote/SoftwareCard.svelte";
  import LoginCard from "#lib/remote/LoginCard.svelte";
  import CopiesCard from "#lib/remote/CopiesCard.svelte";
  import EditorCard from "#lib/remote/EditorCard.svelte";
  import ScreenCard from "#lib/remote/ScreenCard.svelte";
  import DevicesCard from "#lib/remote/DevicesCard.svelte";
  import EliteScreen from "#lib/remote/EliteScreen.svelte";

  const hub = new HubPage();

  let target = $state("activities");

  const battery = $derived(hub.slots.find((s) => s.slot === hub.slot)?.battery.percent ?? 100);

  onMount(() => hub.load());
</script>

{#if hub.loading && !hub.status}
  <p class="text-m text-dida-text-faint">{t("remote.loading")}</p>
{:else if hub.error}
  <div class="grid max-w-3xl gap-3">
    <Notice tone="err"><p>{t("remote.unavailable", { error: hub.error })}</p></Notice>
    <div><Button onclick={() => hub.load()}>{t("remote.retry")}</Button></div>
    <LoginCard {hub} />
    <CopiesCard {hub} />
  </div>
{:else}
  <div class="grid max-w-6xl gap-4 lg:grid-cols-[minmax(0,1fr)_auto]">
    <div class="grid min-w-0 content-start gap-4">
      <StatusCard {hub} />
      <NotifyCard {hub} />
      <SoftwareCard {hub} />
      <LoginCard {hub} />
      <CopiesCard {hub} />
      <EditorCard {hub} bind:target />
      {#if hub.screenEdit}<ScreenCard {hub} />{/if}
      <DevicesCard {hub} />
    </div>
    {#if hub.preview}
      <aside class="lg:sticky lg:top-4 lg:self-start" aria-label={t("remote.preview")}>
        <EliteScreen config={hub.preview} bind:target {battery} />
      </aside>
    {/if}
  </div>
{/if}
