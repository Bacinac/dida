<script lang="ts">
  // The hub and its remotes as they are, what DIDA holds to send them, and Send.
  import { Button, Card, Tag, dialog, formatNumber, toasts } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import type { HubDiffItem } from "#lib/api.js";
  import type { HubPage } from "./hub.svelte.js";

  let { hub }: { hub: HubPage } = $props();

  let busy = $state(false);

  const status = $derived(hub.status!);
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

  async function discardAll() {
    const ok = await dialog.confirm({
      title: t("remote.status.discardTitle"),
      message: t("remote.status.discardMsg", { n: formatNumber(items.length) }),
      confirmLabel: t("remote.status.discard"),
      danger: true,
    });
    if (ok) await run(() => hub.discardAll());
  }
</script>

<Card title={t("remote.status.title")}>
  {#snippet actions()}
    <Tag tone={status.hub.ok ? "ok" : "err"}>{status.hub.ok ? t("remote.status.online") : t("remote.status.offline")}</Tag>
  {/snippet}
  <div class="grid gap-3">
    <dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-m">
      <dt class="text-dida-text-faint">{t("remote.status.hub")}</dt>
      <dd>{status.hub.hub_name} · {status.hub.ip}</dd>
      <dt class="text-dida-text-faint">{t("remote.status.version")}</dt>
      <dd>{status.hub.version} · {status.hub.firmware}</dd>
    </dl>

    {#each hub.slots as s (s.slot)}
      <div class="flex flex-wrap items-center gap-2 border-t border-dida-border pt-2 text-m">
        <span class="font-semibold">{s.name || s.model_name || t("remote.status.slot", { n: formatNumber(s.slot) })}</span>
        <span class="text-dida-text-faint">{s.sw_version}</span>
        <Tag tone={s.battery.percent < 20 ? "warn" : "fact"}>
          {t("remote.status.battery", { n: formatNumber(s.battery.percent) })}{s.battery.charging ? ` · ${t("remote.status.charging")}` : ""}
        </Tag>
        <Tag tone={s.in_sync ? "ok" : "warn"}>{s.in_sync ? t("remote.status.inSync") : t("remote.status.outOfSync")}</Tag>
      </div>
    {:else}
      <p class="text-m text-dida-text-faint">{t("remote.status.noRemote")}</p>
    {/each}

    <div class="grid gap-2 border-t border-dida-border pt-2">
      {#if items.length}
        <p class="text-m">{t("remote.status.changes", { n: formatNumber(items.length) })}</p>
        <ul class="grid gap-1">
          {#each items as i (`${i.kind}/${i.ref}`)}
            <li class="flex flex-wrap items-center gap-2 text-m">
              <span>{i.label}</span>
              {#if i.status === "conflict"}
                <Tag tone="err" title={t("remote.status.conflictHint")}>{t("remote.status.conflict")}</Tag>
                <Button size="small" disabled={busy} onclick={() => run(() => hub.discard(i.kind, i.ref))}>{t("remote.status.discardOne")}</Button>
              {:else if i.kind === "activity_delete"}
                <Tag tone="warn">{t("remote.acts.toDelete")}</Tag>
              {:else if i.fields.length}
                <span class="text-s text-dida-text-faint">{i.fields.join(", ")}</span>
              {/if}
              {#if stillNamed(i).length}
                <span class="w-full text-s text-dida-warn">{t("remote.status.stillNamed", { rules: stillNamed(i).join(", ") })}</span>
              {/if}
            </li>
          {/each}
        </ul>
      {:else}
        <p class="text-m text-dida-text-faint">{hub.diff?.sync_pending ? t("remote.status.syncPending") : t("remote.status.noChanges")}</p>
      {/if}
      {#if hub.dirty}
        <p class="text-s text-dida-text-faint">{t("remote.status.unsaved")}</p>
      {/if}
      <div class="flex flex-wrap gap-2">
        <Button tone="primary" disabled={busy || !hub.canSend || hub.dirty} onclick={send}>{t("remote.status.send")}</Button>
        {#if items.length}
          <Button tone="danger" disabled={busy} onclick={discardAll}>{t("remote.status.discard")}</Button>
        {/if}
      </div>
    </div>
  </div>
</Card>
