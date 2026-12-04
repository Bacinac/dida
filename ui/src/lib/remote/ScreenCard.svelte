<script lang="ts">
  // The remote's own settings: how its screen looks, when it sleeps, what wakes it.
  import { onMount } from "svelte";
  import { Card, SaveButton, formatNumber, toasts } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t, type MessageKey } from "#lib/i18n/index.js";
  import type { HubPage } from "./hub.svelte.js";

  let { hub }: { hub: HubPage } = $props();

  let themes = $state<{ id: string; name: string }[]>([]);
  let saving = $state(false);

  onMount(async () => {
    try {
      const r = await fetch("/remote-render/themes/index.json");
      if (!r.ok) throw new Error(`themes/index.json: HTTP ${r.status}`);
      themes = await r.json();
    } catch (e) {
      toasts.error(errMsg(e));
    }
  });

  const cfg = $derived(hub.screenEdit!);

  const LAYOUTS: { v: string; k: MessageKey }[] = [
    { v: "grid", k: "remote.scr.grid" }, { v: "list", k: "remote.scr.list" }, { v: "carousel", k: "remote.scr.carousel" },
  ];
  const SCREEN_LAYOUTS: { v: "list" | "grid"; k: MessageKey }[] = [
    { v: "list", k: "remote.scr.list" }, { v: "grid", k: "remote.scr.grid" },
  ];
  const LANGUAGES = [
    { v: "de", n: "Deutsch" }, { v: "en", n: "English" }, { v: "es", n: "Español" },
    { v: "fr", n: "Français" }, { v: "it", n: "Italiano" }, { v: "nl", n: "Nederlands" },
  ];
  const TIMEOUTS = [10, 15, 30, 60, 120];
  const BACKLIGHT: { v: number; k: MessageKey }[] = [
    { v: 0, k: "remote.scr.blOff" }, { v: 1, k: "remote.scr.blAwake" }, { v: 2, k: "remote.scr.blNight" },
  ];
  const TOUCH: { v: number; k: MessageKey }[] = [
    { v: 1, k: "remote.scr.touchLow" }, { v: 2, k: "remote.scr.touchNormal" }, { v: 3, k: "remote.scr.touchHigh" },
  ];
  const HOURS = Array.from({ length: 24 }, (_, h) => h);
  const TOGGLES: { f: string; k: MessageKey }[] = [
    { f: "touchEnabled", k: "remote.scr.touch" },
    { f: "gyroEnabled", k: "remote.scr.gyro" },
    { f: "confirmActivity", k: "remote.scr.confirm" },
    { f: "capButtonsEnabled", k: "remote.scr.capButtons" },
  ];

  const num = (e: Event) => Number((e.currentTarget as HTMLSelectElement).value);
  const hour = (h: number) => `${String(h).padStart(2, "0")}:00`;

  async function save() {
    saving = true;
    try {
      await hub.saveScreen();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      saving = false;
    }
  }
</script>

<Card title={t("remote.scr.title")}>
  {#snippet actions()}
    <SaveButton size="small" dirty={hub.screenDirty} {saving} onclick={save} />
  {/snippet}
  <div class="grid gap-3 text-m sm:grid-cols-2">
      <label class="grid gap-1">
        <span class="text-s text-dida-text-faint">{t("remote.scr.theme")}</span>
        <select bind:value={cfg.theme} class="w-full max-w-xs">
          {#if cfg.theme && !themes.some((x) => x.id === cfg.theme)}<option value={cfg.theme}>{cfg.theme}</option>{/if}
          {#each themes as th (th.id)}<option value={th.id}>{th.name}</option>{/each}
        </select>
      </label>
      <label class="grid gap-1">
        <span class="text-s text-dida-text-faint">{t("remote.scr.layout")}</span>
        <select bind:value={cfg.layout} class="w-full max-w-xs">
          {#each LAYOUTS as l (l.v)}<option value={l.v}>{t(l.k)}</option>{/each}
        </select>
      </label>
      <label class="grid gap-1">
        <span class="text-s text-dida-text-faint">{t("remote.scr.screenLayout")}</span>
        <select value={cfg.screenLayout ?? "list"} onchange={(e) => (cfg.screenLayout = e.currentTarget.value as "list" | "grid")} class="w-full max-w-xs">
          {#each SCREEN_LAYOUTS as l (l.v)}<option value={l.v}>{t(l.k)}</option>{/each}
        </select>
      </label>
      <label class="grid gap-1">
        <span class="text-s text-dida-text-faint">{t("remote.scr.language")}</span>
        <select bind:value={cfg.language} class="w-full max-w-xs">
          {#each LANGUAGES as l (l.v)}<option value={l.v}>{l.n}</option>{/each}
        </select>
      </label>
      <label class="grid gap-1">
        <span class="text-s text-dida-text-faint">{t("remote.scr.brightness")}</span>
        <select value={cfg.brightness} onchange={(e) => (cfg.brightness = num(e))} class="w-full max-w-xs">
          {#each [1, 2, 3, 4, 5] as b (b)}<option value={b}>{t("remote.scr.level", { n: formatNumber(b) })}</option>{/each}
        </select>
      </label>
      <label class="grid gap-1">
        <span class="text-s text-dida-text-faint">{t("remote.scr.timeout")}</span>
        <select value={cfg.timeout} onchange={(e) => (cfg.timeout = num(e))} class="w-full max-w-xs">
          {#each TIMEOUTS as s (s)}<option value={s}>{t("remote.scr.seconds", { n: formatNumber(s) })}</option>{/each}
        </select>
      </label>
      <label class="grid gap-1">
        <span class="text-s text-dida-text-faint">{t("remote.scr.backlight")}</span>
        <select value={cfg.btnBacklight} onchange={(e) => (cfg.btnBacklight = num(e))} class="w-full max-w-xs">
          {#each BACKLIGHT as b (b.v)}<option value={b.v}>{t(b.k)}</option>{/each}
        </select>
      </label>
      <div class="grid gap-1">
        <span class="text-s text-dida-text-faint">{t("remote.scr.night")}</span>
        <div class="flex items-center gap-2">
          <select value={cfg.nightStart} onchange={(e) => (cfg.nightStart = num(e))} aria-label={t("remote.scr.nightStart")}>
            {#each HOURS as h (h)}<option value={h}>{hour(h)}</option>{/each}
          </select>
          <span>–</span>
          <select value={cfg.nightEnd} onchange={(e) => (cfg.nightEnd = num(e))} aria-label={t("remote.scr.nightEnd")}>
            {#each HOURS as h (h)}<option value={h}>{hour(h)}</option>{/each}
          </select>
        </div>
      </div>
      <label class="grid gap-1">
        <span class="text-s text-dida-text-faint">{t("remote.scr.touchSens")}</span>
        <select value={cfg.touchSensitivity} onchange={(e) => (cfg.touchSensitivity = num(e))} disabled={!cfg.touchEnabled} class="w-full max-w-xs">
          {#each TOUCH as s (s.v)}<option value={s.v}>{t(s.k)}</option>{/each}
        </select>
      </label>
      {#each TOGGLES as tg (tg.f)}
        <label class="tap flex items-center gap-2">
          <input type="checkbox" class="size-4 accent-dida-accent" checked={!!cfg[tg.f]} onchange={(e) => (cfg[tg.f] = e.currentTarget.checked)} />
          {t(tg.k)}
        </label>
      {/each}
  </div>
</Card>
