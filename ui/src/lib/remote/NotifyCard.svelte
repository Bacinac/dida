<script lang="ts">
  // The remote's screen as a notification recipient: what became of the last one,
  // and a test send through the same notify target alerts and rules use.
  import { Button, Card, State, toasts, type Condition } from "#lib/kit/index.js";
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

  // Why the last one failed, by the code in `notify_error` (dida_core capabilities).
  // A remote asleep or out of range is where a remote usually is, not a fault.
  const REASON = {
    asleep: { is: "off", label: "remote.notify.reason.asleep" },
    out_of_range: { is: "off", label: "remote.notify.reason.out_of_range" },
    busy: { is: "attention", label: "remote.notify.reason.busy" },
    remote: { is: "fault", label: "remote.notify.reason.remote" },
    hub: { is: "fault", label: "remote.notify.reason.hub" },
  } as const satisfies Record<string, { is: Condition; label: string }>;
  // undefined for a value that is no code, as a reason stored before codes is.
  const reason = $derived(
    last === "failed"
      ? (REASON as Partial<typeof REASON>)[remote?.caps.notify_error?.value as keyof typeof REASON]
      : undefined,
  );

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
  <Card title={t("remote.notify.title")} collapsible>
    {#snippet actions()}
      {#if reason}
        <State is={reason.is}>{t(reason.label)}</State>
      {:else if last === "failed"}
        <State is="fault">{t("remote.notify.failed")}</State>
      {:else if last === "sending"}
        <State is="attention">{t("remote.notify.sending")}</State>
      {/if}
    {/snippet}
    <div><Button disabled={busy} onclick={test}>{t("remote.notify.test")}</Button></div>
  </Card>
{/if}
