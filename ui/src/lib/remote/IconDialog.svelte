<script lang="ts">
  // An icon for the remote: one of the remote's keywords, which it draws in its theme,
  // an icon from the Phosphor or Material Symbols set, or (for an activity) a PNG of
  // its own. A set icon's image waits as an icon draft until Send, like an upload.
  import { Button, Dialog, Input, Picks, formatNumber, toasts, type Pick } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t, type MessageKey } from "#lib/i18n/index.js";
  import type { HubPage } from "./hub.svelte.js";
  import { loadSetIcons, searchSetIcons, setIconFile, setIconPng, type SetIcon } from "./iconSets.js";

  const ICON_MAX = 16 * 1024;

  let { hub, title, current, keywords = [], images = {}, uploadAs, onpick, onclose }: {
    hub: HubPage;
    title: string;
    current: string;
    /** the remote's icon keywords and their images in the screen's theme */
    keywords?: string[];
    images?: Record<string, string>;
    /** the hub file an uploaded PNG becomes; without it there is no upload */
    uploadAs?: string;
    onpick: (icon: string) => void | Promise<void>;
    onclose: () => void;
  } = $props();

  let busy = $state(false);
  let fileInput = $state<HTMLInputElement>();
  let query = $state("");
  let sets = $state<SetIcon[]>([]);

  loadSetIcons().then((all) => (sets = all), (e: unknown) => { toasts.error(errMsg(e)); });

  const picks = $derived<Pick[]>(keywords.map((k) => ({ key: k, label: t(`remote.icon.${k}` as MessageKey) })));
  const found = $derived(searchSetIcons(sets, query));

  async function run(job: () => Promise<unknown>) {
    busy = true;
    try {
      await job();
      onclose();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }

  function pickSet(icon: SetIcon) {
    void run(async () => {
      const file = setIconFile(icon.ref);
      if (!hub.iconImages[file]) await hub.saveIcon(file, await setIconPng(icon));
      await onpick(icon.ref);
    });
  }

  function upload(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    input.value = "";
    if (!file || !uploadAs) return;
    if (file.type !== "image/png") { toasts.error(t("remote.acts.notPng")); return; }
    if (file.size > ICON_MAX) { toasts.error(t("remote.acts.tooBig", { kb: formatNumber(Math.ceil(file.size / 1024)) })); return; }
    const name = uploadAs;
    void run(async () => {
      let bin = "";
      for (const b of new Uint8Array(await file.arrayBuffer())) bin += String.fromCharCode(b);
      await hub.saveIcon(name, btoa(bin));
    });
  }
</script>

<Dialog {title} size="wide" {onclose}>
  {#snippet actions()}
    {#if current}
      <Button size="small" disabled={busy} onclick={() => run(async () => onpick(""))}>{t("remote.iconPick.clear")}</Button>
    {/if}
    {#if uploadAs}
      <Button size="small" disabled={busy} title={t("remote.acts.iconHint")} onclick={() => fileInput?.click()}>
        {busy ? t("remote.acts.uploading") : t("remote.acts.upload")}
      </Button>
    {/if}
  {/snippet}
  {#if uploadAs}<input bind:this={fileInput} type="file" accept="image/png" class="hidden" onchange={upload} />{/if}
  {#if picks.length}
    <Picks {picks} chosen={keywords.includes(current) ? [current] : []} disabled={busy} onpick={(k) => run(async () => onpick(k))}>
      {#snippet face(p)}
        <span class="inline-flex items-center gap-2">
          {#if images[p.key]}<img src={images[p.key]} alt="" class="size-8 rounded bg-black object-contain" />{/if}
          {p.label}
        </span>
      {/snippet}
    </Picks>
  {/if}
  <div class="mt-3"><Input type="search" bind:value={query} wide placeholder={t("remote.iconPick.search")} label={t("remote.iconPick.search")} autocomplete="off" /></div>
  {#if found.length}
    <div class="mt-2 grid grid-cols-[repeat(auto-fill,minmax(4.5rem,1fr))] gap-1">
      {#each found as icon (icon.ref)}
        <button type="button" disabled={busy} title={icon.ref} onclick={() => { pickSet(icon); }}
          class="flex flex-col items-center gap-1 rounded border p-1 text-xs {icon.ref === current ? 'border-dida-accent' : 'border-dida-border'}">
          <img src="data:image/svg+xml;base64,{btoa(icon.svg)}" alt="" class="size-8 rounded bg-white p-0.5" />
          <span class="w-full truncate text-dida-text-faint">{icon.ref.slice(3)}</span>
        </button>
      {/each}
    </div>
  {:else if query.trim() && sets.length}
    <p class="mt-2 text-s text-dida-text-faint">{t("remote.iconPick.noneFound")}</p>
  {/if}
</Dialog>
