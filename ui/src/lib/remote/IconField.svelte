<script lang="ts">
  // The icon of an on-screen button or a Home item, chosen in the icon dialog.
  import { Button } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import type { HubPage } from "./hub.svelte.js";
  import IconDialog from "./IconDialog.svelte";
  import { isSetRef, setIconFile } from "./iconSets.js";

  let { hub, value = $bindable(), name }: { hub: HubPage; value: string | undefined; name: string } = $props();

  let open = $state(false);
  const image = $derived(isSetRef(value) ? hub.iconImages[setIconFile(value)] : undefined);
</script>

<Button size="small" label={t("remote.keys.iconName")} title={value || t("remote.keys.iconName")} onclick={() => (open = true)}>
  {#if image}
    <img src={`data:image/png;base64,${image}`} alt="" class="size-5 rounded bg-white p-px" />
  {:else}
    <span class="max-w-24 truncate">{value || t("remote.keys.iconName")}</span>
  {/if}
</Button>
{#if open}
  <IconDialog {hub} title={t("remote.acts.iconTitle", { name })} current={value ?? ""}
    onpick={(icon) => { value = icon || undefined; }} onclose={() => (open = false)} />
{/if}
