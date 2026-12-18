<script lang="ts">
  // The hub's software: the version it runs, the package this host serves, and the
  // install. The hub fetches and checks the package itself; DIDA gives it the URL and
  // follows the state it reports until the update has ended.
  import { onDestroy, onMount } from "svelte";
  import { Button, Card, Notice, Pairs, State, dialog, toasts, type Pair } from "#lib/kit/index.js";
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
  // Shown only when there is something to do or to watch: a newer package, an
  // update under way or failed, a hub that cannot boot, a package or a read gone wrong.
  const wanted = $derived(
    !!error || following || (!!info && (!info.blocked || phase !== "idle" || info.hub.kernel_incomplete || !!info.package_error)),
  );
  const pairs = $derived.by((): Pair[] => {
    if (!info) return [];
    const p: Pair[] = [
      { label: t("remote.sw.running"), value: info.hub.current_version ?? "—" },
      { label: t("remote.sw.package"), value: info.package?.version ?? "—" },
    ];
    if (phase === "running" && info.hub.update_step) p.push({ label: t("remote.sw.step"), value: info.hub.update_step });
    if (phase === "restarting" && info.hub.update_target) p.push({ label: t("remote.sw.target"), value: info.hub.update_target });
    return p;
  });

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

{#if wanted}
<Card title={t("remote.sw.title")}>
  {#snippet actions()}
    {#if phase === "running"}<State is="attention">{t("remote.sw.state.running")}</State>
    {:else if phase === "restarting"}<State is="attention">{t("remote.sw.state.restarting")}</State>
    {:else if phase === "failed"}<State is="fault">{t("remote.sw.state.failed")}</State>{/if}
  {/snippet}
  {#if error}
    <Notice tone="err"><p>{error}</p></Notice>
  {:else if info}
    <div class="grid gap-3">
      <Pairs {pairs} />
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
  {/if}
</Card>
{/if}
