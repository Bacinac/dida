<script lang="ts">
  // The hub's activities: their names and icons as the remote shows them, and the
  // DIDA rules that start when one goes on or off, or that switch it on.
  import type { HubActivityRules, HubRule } from "#lib/api.js";
  import { Button, Card, SaveButton, Tag, dialog, formatNumber, toasts } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { activityIcon, isNewActivity, type HubPage } from "./hub.svelte.js";
  import { activityRuleLink } from "./links.js";

  const ICON_MAX = 16 * 1024;

  let { hub }: { hub: HubPage } = $props();

  let busy = $state(false);
  let uploading = $state<string | null>(null);
  let picked = $state<Record<string, string>>({});
  let fileInput = $state<HTMLInputElement>();
  let iconFor = "";
  let newName = $state("");

  const ruleHref = (r: HubRule) => `/automations?q=${encodeURIComponent(r.name)}`;

  async function run(job: () => Promise<unknown>) {
    busy = true;
    try {
      await job();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }

  function create() {
    const name = newName.trim();
    run(async () => {
      await hub.createActivity(name);
      newName = "";
    });
  }

  function ruleList(r: HubActivityRules): string {
    return [...r.triggered, ...r.requires, ...r.starts].map((x) => `• ${x.name}`).join("\n");
  }

  async function remove(id: string, name: string) {
    const r = hub.rules(id);
    const n = r.triggered.length + r.requires.length + r.starts.length;
    const ok = await dialog.confirm({
      title: t("remote.acts.deleteTitle", { name }),
      message: n ? t("remote.acts.deleteRules", { list: ruleList(r) }) : t("remote.acts.deleteMsg"),
      confirmLabel: t("common.delete"),
      danger: true,
    });
    if (ok) await run(() => hub.deleteActivity(id));
  }

  function chooseIcon(id: string) {
    iconFor = id;
    fileInput?.click();
  }

  async function upload(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    const id = iconFor;
    input.value = "";
    if (!file || !id) return;
    if (file.type !== "image/png") return toasts.error(t("remote.acts.notPng"));
    if (file.size > ICON_MAX) return toasts.error(t("remote.acts.tooBig", { kb: formatNumber(Math.ceil(file.size / 1024)) }));
    uploading = id;
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      let bin = "";
      for (const b of bytes) bin += String.fromCharCode(b);
      await hub.saveIcon(activityIcon(id), btoa(bin));
      picked[id] = URL.createObjectURL(file);
    } catch (err) {
      toasts.error(errMsg(err));
    } finally {
      uploading = null;
    }
  }
</script>

<Card title={t("remote.acts.title")}>
  {#snippet actions()}
    <SaveButton size="small" dirty={hub.activitiesDirty} saving={busy}
      blocked={hub.activities.some((a) => !a.name.trim())} onclick={() => run(() => hub.saveActivities())} />
  {/snippet}
  <input bind:this={fileInput} type="file" accept="image/png" class="hidden" onchange={upload} />
  <div class="grid gap-3">
    {#each hub.activities as a (a.id)}
      {@const id = String(a.id)}
      {@const rules = hub.rules(id)}
      {@const gone = hub.deleted.has(id)}
      <div class="grid gap-2 border-t border-dida-border pt-3 first:border-0 first:pt-0">
        <div class="flex flex-wrap items-center gap-2">
          {#if picked[id]}
            <img src={picked[id]} alt="" class="size-8 rounded bg-black object-contain" />
          {/if}
          {#if gone}
            <span class="font-semibold line-through">{a.name}</span>
            <Tag tone="warn">{t("remote.acts.toDelete")}</Tag>
            <Button size="small" disabled={busy} onclick={() => run(() => hub.undeleteActivity(id))}>{t("remote.acts.undelete")}</Button>
          {:else}
            <input
              class="w-full max-w-xs flex-1" value={a.name} aria-label={t("remote.acts.name")}
              oninput={(e) => (hub.activityEdit(id).name = (e.currentTarget as HTMLInputElement).value)}
            />
            {#if isNewActivity(id)}<Tag tone="busy">{t("remote.acts.new")}</Tag>{/if}
            {#if hub.iconDrafts.includes(activityIcon(id))}<Tag tone="busy">{t("remote.acts.iconWaiting")}</Tag>{/if}
            <Button size="small" disabled={uploading !== null} title={t("remote.acts.iconHint")} onclick={() => chooseIcon(id)}>
              {uploading === id ? t("remote.acts.uploading") : t("remote.acts.icon")}
            </Button>
            <Button size="small" tone="danger" disabled={busy} onclick={() => remove(id, a.name)}>{t("common.delete")}</Button>
          {/if}
        </div>
        {#if !gone}
          <div class="grid gap-2 text-m sm:grid-cols-4">
            {#each [
              { side: "on" as const, list: rules.triggered.filter((r) => r.on === "to"), title: t("remote.acts.whenOn") },
              { side: "off" as const, list: rules.triggered.filter((r) => r.on === "from"), title: t("remote.acts.whenOff") },
            ] as g (g.side)}
              <div class="grid content-start gap-1">
                <span class="text-s text-dida-text-faint">{g.title}</span>
                {#each g.list as r (r.id)}
                  <a class="tap truncate text-dida-accent hover:underline {r.enabled ? '' : 'opacity-60'}" href={ruleHref(r)}>{r.name}</a>
                {:else}
                  <span class="text-s text-dida-text-faint">{t("remote.acts.noRules")}</span>
                {/each}
                {#if !isNewActivity(id)}
                  <div><Button size="small" href={activityRuleLink(id, a.name, g.side)}>{t("remote.acts.newRule")}</Button></div>
                {/if}
              </div>
            {/each}
            {#each [
              { side: "requires", list: rules.requires, title: t("remote.acts.requiredBy") },
              { side: "starts", list: rules.starts, title: t("remote.acts.startedBy") },
            ] as g (g.side)}
              <div class="grid content-start gap-1">
                <span class="text-s text-dida-text-faint">{g.title}</span>
                {#each g.list as r (r.id)}
                  <a class="tap truncate text-dida-accent hover:underline {r.enabled ? '' : 'opacity-60'}" href={ruleHref(r)}>{r.name}</a>
                {:else}
                  <span class="text-s text-dida-text-faint">{t("remote.acts.noRules")}</span>
                {/each}
              </div>
            {/each}
          </div>
          {#if isNewActivity(id)}<p class="text-s text-dida-text-faint">{t("remote.acts.newHint")}</p>{/if}
        {/if}
      </div>
    {/each}
    <div class="flex flex-wrap items-center gap-2 border-t border-dida-border pt-3">
      <input bind:value={newName} class="w-full max-w-xs flex-1" placeholder={t("remote.acts.newName")} aria-label={t("remote.acts.newName")}
        onkeydown={(e) => { if (e.key === "Enter" && newName.trim()) create(); }} />
      <Button disabled={busy || !newName.trim()} onclick={create}>{t("remote.acts.add")}</Button>
    </div>
  </div>
</Card>
