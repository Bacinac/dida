<script lang="ts">
  // The remote's screen as a notification recipient: what became of the last one,
  // and a test send through the same notify target alerts and rules use.
  import { Button, Card, Tag, toasts } from "#lib/kit/index.js";
  import { api } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { devices } from "#lib/store.svelte.js";
  import type { HubPage } from "./hub.svelte.js";

  let { hub }: { hub: HubPage } = $props();

  let busy = $state(false);

  // dida_adapter_harmony.mapping.remote_entity and the notify target that follows its id.
  const remote = $derived(devices.byId[`harmony:hub_remote${hub.slot}`]);
  const target = $derived(`notify:harmony_hub_remote${hub.slot}`);
  const last = $derived(remote?.caps.notify_state?.value as "sending" | "shown" | "failed" | undefined);
  const error = $derived(String(remote?.caps.notify_error?.value ?? ""));
  const TONE = { sending: "warn", shown: "ok", failed: "err" } as const;
  const LABEL = { sending: "remote.notify.sending", shown: "remote.notify.shown", failed: "remote.notify.failed" } as const;

  async function test() {
    busy = true;
    try {
      await api.sendCommand({
        entity_id: target, capability: "notify", command: "notify",
        args: { title: "DIDA", message: t("remote.notify.testMessage") },
      });
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }
</script>

{#if remote?.capabilities.includes("notify_state")}
  <Card title={t("remote.notify.title")}>
    {#snippet actions()}
      {#if last}
        <Tag tone={TONE[last]}>{t(LABEL[last])}</Tag>
      {:else}
        <Tag>{t("remote.notify.none")}</Tag>
      {/if}
    {/snippet}
    <div class="grid gap-3">
      {#if last === "failed" && error}<p class="text-m text-dida-danger">{error}</p>{/if}
      <div><Button disabled={busy} onclick={test}>{t("remote.notify.test")}</Button></div>
    </div>
  </Card>
{/if}
