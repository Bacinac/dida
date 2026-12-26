<script lang="ts">
  // The hub and its remotes as they are, what DIDA holds to send them, and Send.
  import { Button, Card, Menu, Pairs, Row, State, dialog, formatNumber, toasts } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { need } from "#lib/need.js";
  import type { HubDiffItem } from "#lib/api.js";
  import type { HubPage } from "./hub.svelte.js";

  let { hub }: { hub: HubPage } = $props();

  let busy = $state(false);

  const status = $derived(need(hub.status, "the hub status"));
  const items = $derived(hub.diff?.items ?? []);

  const stillNamed = (i: HubDiffItem) =>
    i.rules ? [...i.rules.triggered, ...i.rules.requires, ...i.rules.starts].map((r) => r.name) : [];

  async function run(job: () => Promise<void>) {
    busy = true;
    try {
      await job();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }

  async function send() {
    const list = items.map((i) => {
      const named = stillNamed(i);
      return named.length ? `• ${i.label}\n  ${t("remote.status.stillNamed", { rules: named.join(", ") })}` : `• ${i.label}`;
    }).join("\n");
    const ok = await dialog.confirm({
      title: t("remote.status.sendTitle"),
      message: items.length ? t("remote.status.sendList", { list }) : t("remote.status.sendSync"),
      confirmLabel: t("remote.status.send"),
    });
    if (!ok) return;
    await run(async () => {
      const n = await hub.send();
      toasts.success(t("remote.status.sent", { n: formatNumber(n) }));
    });
  }
</script>

<Card title={t("remote.status.title")}>
  {#snippet actions()}
    {#if !status.hub.ok}<State is="fault">{t("remote.status.offline")}</State>{/if}
  {/snippet}
  <div class="grid gap-3">
    <Pairs pairs={[
      { label: t("remote.status.hub"), value: `${status.hub.hub_name} · ${status.hub.ip}` },
      { label: t("remote.status.version"), value: `${status.hub.version} · ${status.hub.firmware}` },
    ]} />

    <div>
      {#each hub.slots as s (s.slot)}
        {const low = $derived(s.battery.percent < 20 && !s.battery.charging)}
        <Row name={s.name || s.model_name || t("remote.status.slot", { n: formatNumber(s.slot) })}>
          {#snippet state()}
            {#if low}<State is="attention">{t("remote.status.battery", { n: formatNumber(s.battery.percent) })}</State>{/if}
            {#if !s.in_sync}<State is="attention">{t("remote.status.outOfSync")}</State>{/if}
          {/snippet}
          {#snippet value()}
            {#if !low}
              <span class="text-dida-text-faint">
                {t("remote.status.battery", { n: formatNumber(s.battery.percent) })}{s.battery.charging ? ` · ${t("remote.status.charging")}` : ""}
              </span>
            {/if}
          {/snippet}
          <Pairs pairs={[{ label: t("remote.status.software"), value: s.sw_version }]} />
        </Row>
      {:else}
        <p class="text-m text-dida-text-faint">{t("remote.status.noRemote")}</p>
      {/each}
    </div>

    <div class="grid gap-2 border-t border-dida-border pt-2">
      {#if items.length}
        <p class="text-m">{t("remote.status.changes", { n: formatNumber(items.length) })}</p>
        <div>
          {#each items as i (`${i.kind}/${i.ref}`)}
            {const named = $derived(stillNamed(i))}
            <Row name={i.label}
              menu={i.status === "conflict"
                ? [{ label: t("remote.status.discardOne"), danger: true, disabled: busy, onpick: () => void run(() => hub.discard(i.kind, i.ref)) }]
                : undefined}>
              {#snippet state()}
                {#if i.status === "conflict"}
                  <State is="fault">{t("remote.status.conflict")}</State>
                {:else if i.kind === "activity_delete"}
                  <State is="attention">{t("remote.acts.toDelete")}</State>
                {/if}
                {#if named.length}<State is="attention">{t("remote.status.stillNamed", { rules: named.join(", ") })}</State>{/if}
              {/snippet}
              {#snippet value()}
                {#if i.status !== "conflict" && i.kind !== "activity_delete" && i.fields.length}
                  <span class="truncate text-s text-dida-text-faint">{i.fields.join(", ")}</span>
                {/if}
              {/snippet}
            </Row>
          {/each}
        </div>
      {:else}
        <p class="text-m text-dida-text-faint">{hub.diff?.sync_pending ? t("remote.status.syncPending") : t("remote.status.noChanges")}</p>
      {/if}
      {#if hub.dirty}
        <p class="text-s text-dida-text-faint">{t("remote.status.unsaved")}</p>
      {/if}
      <div class="flex items-center gap-2">
        <Button tone="primary" disabled={busy || !hub.canSend || hub.dirty} onclick={send}>{t("remote.status.send")}</Button>
        {#if items.length}
          <Menu label={t("remote.status.title")}
            items={[{ label: t("remote.status.discard"), danger: true, disabled: busy, onpick: () => void run(() => hub.discardAll()) }]} />
        {/if}
      </div>
    </div>
  </div>
</Card>
