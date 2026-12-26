<script lang="ts">
  // The copies of the hub's setup DIDA keeps, newest first, and putting one back:
  // its icons, then its bundle, the hub's network as it is now.
  import { onMount } from "svelte";
  import { Card, Notice, Row, dialog, formatDateTime, formatNumber, toasts } from "#lib/kit/index.js";
  import { api, type HubCopy, type HubToCheck } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import type { HubPage } from "./hub.svelte.js";
  import ToCheck from "./ToCheck.svelte";

  let { hub }: { hub: HubPage } = $props();

  let copies = $state<HubCopy[] | null>(null);
  let error = $state<string | null>(null);
  let busy = $state(false);
  let toCheck = $state<HubToCheck | null>(null);

  async function read(): Promise<void> {
    try {
      copies = (await api.hubCopies()).copies;
      error = null;
    } catch (e) {
      error = errMsg(e);
    }
  }

  onMount(read);

  async function restore(c: HubCopy) {
    const ok = await dialog.confirm({
      title: t("remote.copies.restoreTitle"),
      message: t("remote.copies.restoreMsg", { when: formatDateTime(c.confirmed_at) }),
      confirmLabel: t("remote.copies.restore"),
      danger: true,
    });
    if (!ok) return;
    busy = true;
    try {
      const r = await api.restoreHubCopy(c.id);
      toCheck = r.to_check;
      if (r.reachable) toasts.success(t("remote.copies.restored", { n: formatNumber(r.icons) }));
      else toasts.error(t("remote.copies.lostHub"));
      await hub.load();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }
</script>

<Card title={t("remote.copies.title")}>
  {#if error}
    <Notice tone="err"><p>{error}</p></Notice>
  {:else if copies}
    <div class="grid gap-3">
      {#if toCheck}<ToCheck list={toCheck} />{/if}
      <div>
        {#each copies as c (c.id)}
          <Row name={formatDateTime(c.confirmed_at)}
            menu={[{ label: t("remote.copies.restore"), disabled: busy, onpick: () => void restore(c) }]}>
            {#snippet value()}
              {#if c.taken_at !== c.confirmed_at}
                <span class="text-s text-dida-text-faint">{t("remote.copies.since", { when: formatDateTime(c.taken_at) })}</span>
              {/if}
            {/snippet}
          </Row>
        {:else}
          <p class="text-m text-dida-text-faint">{t("remote.copies.none")}</p>
        {/each}
      </div>
    </div>
  {/if}
</Card>
