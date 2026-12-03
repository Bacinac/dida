<script lang="ts">
  // An activity's icon: a keyword, which the remote draws in its theme, or a PNG of
  // its own, sent to the hub with the next Send.
  import { Button, Dialog, Picks, formatNumber, toasts, type Pick } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t, type MessageKey } from "#lib/i18n/index.js";
  import { activityIcon, type HubPage } from "./hub.svelte.js";

  const ICON_MAX = 16 * 1024;

  let { hub, id, name, keywords, images, onclose }: {
    hub: HubPage;
    id: string;
    name: string;
    /** the remote's icon keywords and their images in the screen's theme */
    keywords: string[];
    images: Record<string, string>;
    onclose: () => void;
  } = $props();

  let busy = $state(false);
  let fileInput = $state<HTMLInputElement>();

  const picks = $derived<Pick[]>(keywords.map((k) => ({ key: k, label: t(`remote.icon.${k}` as MessageKey) })));
  const pending = $derived(hub.iconDrafts.includes(activityIcon(id)));
  const current = $derived(hub.activities.find((a) => String(a.id) === id)?.icon ?? "");
  const chosen = $derived(!pending && keywords.includes(current) ? [current] : []);

  async function pick(keyword: string) {
    busy = true;
    try {
      if (pending) await hub.discardIcon(activityIcon(id));
      hub.activityEdit(id).icon = keyword;
      onclose();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }

  async function upload(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    input.value = "";
    if (!file) return;
    if (file.type !== "image/png") return toasts.error(t("remote.acts.notPng"));
    if (file.size > ICON_MAX) return toasts.error(t("remote.acts.tooBig", { kb: formatNumber(Math.ceil(file.size / 1024)) }));
    busy = true;
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      let bin = "";
      for (const b of bytes) bin += String.fromCharCode(b);
      await hub.saveIcon(activityIcon(id), btoa(bin));
      onclose();
    } catch (err) {
      toasts.error(errMsg(err));
    } finally {
      busy = false;
    }
  }
</script>

<Dialog title={t("remote.acts.iconTitle", { name })} size="wide" {onclose}>
  {#snippet actions()}
    <Button size="small" disabled={busy} title={t("remote.acts.iconHint")} onclick={() => fileInput?.click()}>
      {busy ? t("remote.acts.uploading") : t("remote.acts.upload")}
    </Button>
  {/snippet}
  <input bind:this={fileInput} type="file" accept="image/png" class="hidden" onchange={upload} />
  <Picks {picks} {chosen} disabled={busy} onpick={pick}>
    {#snippet face(p)}
      <span class="inline-flex items-center gap-2">
        {#if images[p.key]}<img src={images[p.key]} alt="" class="size-8 rounded bg-black object-contain" />{/if}
        {p.label}
      </span>
    {/snippet}
  </Picks>
</Dialog>
