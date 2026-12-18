<script lang="ts">
  // The Android TV box over ADB: the link (the box asks once to allow
  // debugging) and the apps pulled off it, each renamed or hidden from the
  // source picker here.
  import { onMount } from "svelte";
  import { Button, Input, SaveButton, State, Toggle, toasts } from "#lib/kit/index.js";
  import { api } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { SUBSECTION_TITLE_CLASS } from "#lib/ui/index.js";

  let { apps: stored, onsaved }: { apps: string; onsaved: () => Promise<void> } = $props();

  type App = { name: string; link: string; hidden: boolean };
  function parse(raw: string): App[] {
    try {
      const d = JSON.parse(raw || "[]");
      return Array.isArray(d)
        ? d.filter((a) => a?.name && a?.link).map((a) => ({ name: String(a.name), link: String(a.link), hidden: !!a.hidden }))
        : [];
    } catch {
      return [];
    }
  }
  let apps = $state<App[]>([]);
  $effect(() => {
    apps = parse(stored);
  });
  const dirty = $derived(JSON.stringify(apps) !== JSON.stringify(parse(stored)));
  let saving = $state(false);

  let status = $state<{ connected: boolean; host: string; apps: number } | null>(null);
  let busy = $state(false);
  export async function load() {
    try { status = await api.androidtvStatus(); } catch { status = null; }
  }
  onMount(load);

  async function connect() {
    busy = true;
    try {
      await api.androidtvConnect();
      // the link completes on the box once the prompt there is accepted
      for (const ms of [2500, 6000, 10000]) setTimeout(load, ms);
      setTimeout(onsaved, 10500);
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }
  async function save() {
    saving = true;
    try {
      await api.updateAdapterConfig("androidtv", { apps: JSON.stringify(apps) });
      await onsaved();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      saving = false;
    }
  }
</script>

<div class="flex flex-wrap items-center gap-2">
  {#if status?.connected}
    <State is="active">{t("androidtv.connected")}</State>
    <Button size="small" onclick={connect} disabled={busy}>{t("androidtv.reconnect")}</Button>
  {:else}
    <Button size="small" onclick={connect} disabled={busy || !status?.host}
      title={status?.host ? "" : t("androidtv.saveHostFirst")}>{busy ? t("androidtv.connecting") : t("androidtv.connect")}</Button>
  {/if}
</div>
<div class="flex flex-col gap-1.5">
  <span class={SUBSECTION_TITLE_CLASS}>{t("androidtv.apps")}</span>
  {#each apps as app, i (i)}
    <div class="flex flex-wrap items-center gap-2">
      <Input id="atv-name-{i}" bind:value={app.name} placeholder={t("androidtv.appName")} />
      <Input id="atv-link-{i}" bind:value={app.link} placeholder="com.netflix.ninja" />
      <Toggle size="small" checked={!app.hidden} label={t("androidtv.showInUi")} title={t("androidtv.showInUi")}
        onclick={() => (app.hidden = !app.hidden)} />
      <Button size="small" square label={t("common.delete")} title={t("common.delete")}
        onclick={() => (apps = apps.filter((_, j) => j !== i))}>✕</Button>
    </div>
  {:else}
    <p class="text-s text-dida-text-faint">{t("androidtv.noApps")}</p>
  {/each}
  <div class="flex flex-wrap items-center gap-2">
    <Button size="small" onclick={() => (apps = [...apps, { name: "", link: "", hidden: false }])}>{t("androidtv.addApp")}</Button>
    <SaveButton size="small" {dirty} {saving} onclick={save} />
  </div>
</div>
