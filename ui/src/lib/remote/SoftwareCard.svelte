<script lang="ts">
  // The hub's software: the version it runs, the package this host serves, and the
  // install. The hub fetches and checks the package itself; DIDA gives it the URL and
  // follows the state it reports until the update has ended.
  import { onDestroy, onMount } from "svelte";
  import { Button, Card, Notice, Tag, dialog, toasts } from "#lib/kit/index.js";
  import { api, type HubUpdate, type HubUpdateBlock } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import type { HubPage } from "./hub.svelte.js";

  let { hub }: { hub: HubPage } = $props();

  const POLL_MS = 2000;

  let info = $state<HubUpdate | null>(null);
  let error = $state<string | null>(null);
  let busy = $state(false);
  let timer: ReturnType<typeof setTimeout> | null = null;
  let closed = false;

  const phase = $derived(info?.hub.update_state ?? "idle");
  const following = $derived(busy || !!info?.hub.updating);

  async function read(): Promise<void> {
    const before = info?.hub;
    try {
      info = await api.hubUpdate();
      error = null;
    } catch (e) {
      // While the hub restarts its services it does not answer: keep following.
      if (before?.update_state === "restarting") return;
      error = errMsg(e);
      return;
    }
    if (before?.updating && !info.hub.updating) {
      if (info.hub.update_state === "failed") toasts.error(info.hub.update_error ?? t("remote.sw.failed"));
      else toasts.success(t("remote.sw.done", { version: info.hub.current_version ?? "" }));
      await hub.load();
    }
  }

  function schedule() {
    if (timer) clearTimeout(timer);
    timer = null;
    if (closed || !following) return;
    timer = setTimeout(async () => {
      await read();
      schedule();
    }, POLL_MS);
  }

  $effect(() => {
    if (following) schedule();
  });

  onMount(read);
  onDestroy(() => {
    closed = true;
    if (timer) clearTimeout(timer);
  });

  async function install() {
    if (!info?.package) return;
    const ok = await dialog.confirm({
      title: t("remote.sw.installTitle"),
      message: t("remote.sw.installMsg", { from: info.hub.current_version ?? "?", to: info.package.version }),
      confirmLabel: t("remote.sw.install"),
    });
    if (!ok) return;
    busy = true;
    try {
      await api.applyHubUpdate();
      await read();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }

  const phaseTone = (s: string) => (s === "failed" ? "err" : s === "idle" ? "fact" : "warn");
  const phaseLabel = (p: string) =>
    p === "running" ? t("remote.sw.state.running")
    : p === "restarting" ? t("remote.sw.state.restarting")
    : p === "failed" ? t("remote.sw.state.failed")
    : t("remote.sw.state.idle");
  const blockedLabel = (b: HubUpdateBlock) =>
    ({
      installed: t("remote.sw.blocked.installed"),
      older: t("remote.sw.blocked.older"),
      other_major: t("remote.sw.blocked.other_major"),
      other_platform: t("remote.sw.blocked.other_platform"),
      unknown_version: t("remote.sw.blocked.unknown_version"),
      no_package: t("remote.sw.blocked.no_package"),
      updating: t("remote.sw.blocked.updating"),
    })[b];
</script>

<Card title={t("remote.sw.title")}>
  {#snippet actions()}
    {#if info}<Tag tone={phaseTone(phase)}>{phaseLabel(phase)}</Tag>{/if}
  {/snippet}
  {#if error}
    <Notice tone="err"><p>{error}</p></Notice>
  {:else if info}
    <div class="grid gap-3">
      <dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-m">
        <dt class="text-dida-text-faint">{t("remote.sw.running")}</dt>
        <dd>{info.hub.current_version ?? "—"}</dd>
        <dt class="text-dida-text-faint">{t("remote.sw.package")}</dt>
        <dd>{info.package?.version ?? "—"}</dd>
        {#if phase === "running" && info.hub.update_step}
          <dt class="text-dida-text-faint">{t("remote.sw.step")}</dt>
          <dd class="break-words">{info.hub.update_step}</dd>
        {/if}
        {#if phase === "restarting" && info.hub.update_target}
          <dt class="text-dida-text-faint">{t("remote.sw.target")}</dt>
          <dd>{info.hub.update_target}</dd>
        {/if}
      </dl>
      {#if phase === "failed" && info.hub.update_error}
        <Notice tone="err"><p class="break-words">{info.hub.update_error}</p></Notice>
      {/if}
      {#if info.hub.kernel_incomplete}
        <Notice tone="err"><p>{t("remote.sw.kernelIncomplete")}</p></Notice>
      {/if}
      {#if info.package_error}
        <Notice tone="warn"><p class="break-words">{info.package_error}</p></Notice>
      {/if}
      <div class="flex flex-wrap items-center gap-2">
        <Button tone="primary" disabled={busy || !!info.blocked} onclick={install}>{t("remote.sw.install")}</Button>
        {#if info.blocked && info.blocked !== "no_package" && info.blocked !== "updating"}
          <span class="text-s text-dida-text-faint">{blockedLabel(info.blocked)}</span>
        {/if}
      </div>
    </div>
  {:else}
    <p class="text-m text-dida-text-faint">{t("remote.loading")}</p>
  {/if}
</Card>
