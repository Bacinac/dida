<script lang="ts">
  // The Zigbee bridge (the zigbee2mqtt container) inside the Zigbee / MQTT
  // card: its own on/off, its console, and the tools that drive the mesh.
  import { onMount } from "svelte";
  import { Button, Input, Row, State, toasts } from "#lib/kit/index.js";
  import { api } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import ZigbeeTools from "#lib/ZigbeeTools.svelte";

  let {
    profile,
    busy,
    onrun,
  }: {
    profile: { enabled: boolean; running: number; total: number };
    busy: boolean;
    onrun: (enabled: boolean) => void;
  } = $props();

  // The server knows this host's address and the port the console is
  // published on; the page only follows it.
  let console_ = $state("");
  let token = $state("");
  onMount(async () => {
    try { console_ = (await api.getSettings()).zigbee_console_url; } catch (e) { toasts.error(errMsg(e)); }
  });
  // Shown as well as copied: the clipboard is unavailable over plain http,
  // which is how the console is opened.
  async function copy() {
    try {
      token = (await api.zigbeeToken()).token;
      try {
        await navigator.clipboard.writeText(token);
        toasts.success(t("zigbee.tokenCopied"));
      } catch {
        toasts.info(t("zigbee.tokenShown"));
      }
    } catch (e) {
      toasts.error(errMsg(e));
    }
  }
  let open = $state(false);
</script>

<Row name={t("runtime.svc.zigbee")} bind:open
  menu={profile.enabled ? [{ label: t("runtime.stop"), danger: true, disabled: busy, onpick: () => { onrun(false); } }] : []}>
  {#snippet state()}
    {#if !profile.enabled}
      <State is="off">{t("runtime.off")}</State>
    {:else if profile.running < profile.total}
      <State is="attention">{profile.running}/{profile.total}</State>
    {/if}
  {/snippet}
  {#snippet value()}
    {#if !profile.enabled}
      <Button size="small" onclick={() => { onrun(true); }} disabled={busy}>{busy ? t("runtime.starting") : t("runtime.start")}</Button>
    {/if}
  {/snippet}
  {#if profile.enabled}
    {#if console_}
      <div class="flex flex-wrap items-center gap-2">
        <Button size="small" onclick={() => window.open(console_, "_blank", "noopener,noreferrer")}>{t("zigbee.console")}</Button>
        <Button size="small" onclick={copy}>{t("zigbee.token")}</Button>
        {#if token}<Input id="zigbee-token" value={token} chars={36} />{/if}
      </div>
    {/if}
    <ZigbeeTools />
  {/if}
</Row>
