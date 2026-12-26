<script lang="ts">
  // The remote's own settings: how its screen looks, when it sleeps, what wakes it.
  import { onMount } from "svelte";
  import { Card, Field, SaveButton, Select, Toggle, formatNumber, toasts, type Option } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { text } from "#lib/json.js";
  import { need } from "#lib/need.js";
  import { t, type MessageKey } from "#lib/i18n/index.js";
  import type { HubPage } from "./hub.svelte.js";
  import { RENDER_BUILD } from "./renderer.js";

  let { hub }: { hub: HubPage } = $props();

  let themes = $state<{ id: string; name: string }[]>([]);
  let saving = $state(false);
  let open = $state(false);

  onMount(async () => {
    try {
      const r = await fetch(`/remote-render/themes/index.json?v=${RENDER_BUILD}`);
      if (!r.ok) throw new Error(`themes/index.json: HTTP ${r.status}`);
      themes = (await r.json()) as typeof themes;
    } catch (e) {
      toasts.error(errMsg(e));
    }
  });

  const cfg = $derived(need(hub.screenEdit, "the screen under edit"));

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
    { f: "confirmOff", k: "remote.scr.confirmOff" },
    { f: "capButtonsEnabled", k: "remote.scr.capButtons" },
  ];

  const hour = (h: number) => `${String(h).padStart(2, "0")}:00`;
  const opts = <T,>(list: T[], v: (x: T) => number | string, l: (x: T) => string): Option[] =>
    list.map((x) => ({ value: String(v(x)), label: l(x) }));

  const themeOptions = $derived(opts(themes, (x) => x.id, (x) => x.name));
  const languageOptions = opts(LANGUAGES, (l) => l.v, (l) => l.n);
  const levelOptions = opts([1, 2, 3, 4, 5], (b) => b, (b) => t("remote.scr.level", { n: formatNumber(b) }));
  const timeoutOptions = opts(TIMEOUTS, (s) => s, (s) => t("remote.scr.seconds", { n: formatNumber(s) }));
  const backlightOptions = opts(BACKLIGHT, (b) => b.v, (b) => t(b.k));
  const hourOptions = opts(HOURS, (h) => h, hour);
  const touchOptions = opts(TOUCH, (s) => s.v, (s) => t(s.k));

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

<Card title={t("remote.scr.title")} collapsible ontoggle={(o) => (open = o)}>
  {#snippet actions()}
    {#if open || hub.screenDirty}<SaveButton size="small" dirty={hub.screenDirty} {saving} onclick={save} />{/if}
  {/snippet}
  <div class="grid gap-3 text-m sm:grid-cols-2">
    <Field id="scr-theme" label={t("remote.scr.theme")}>
      <Select id="scr-theme" bind:value={cfg.theme} options={themeOptions} wide />
    </Field>
    <Field id="scr-language" label={t("remote.scr.language")}>
      <Select id="scr-language" bind:value={() => text(cfg.language), (v) => (cfg.language = v)} options={languageOptions} wide />
    </Field>
    <Field id="scr-brightness" label={t("remote.scr.brightness")}>
      <Select id="scr-brightness" value={String(cfg.brightness)} options={levelOptions} wide onchange={(v) => (cfg.brightness = Number(v))} />
    </Field>
    <Field id="scr-timeout" label={t("remote.scr.timeout")}>
      <Select id="scr-timeout" value={String(cfg.timeout)} options={timeoutOptions} wide onchange={(v) => (cfg.timeout = Number(v))} />
    </Field>
    <Field id="scr-backlight" label={t("remote.scr.backlight")}>
      <Select id="scr-backlight" value={String(cfg.btnBacklight)} options={backlightOptions} wide onchange={(v) => (cfg.btnBacklight = Number(v))} />
    </Field>
    <Field label={t("remote.scr.night")}>
      <div class="flex items-center gap-2">
        <Select value={String(cfg.nightStart)} options={hourOptions} label={t("remote.scr.nightStart")} onchange={(v) => (cfg.nightStart = Number(v))} />
        <span>–</span>
        <Select value={String(cfg.nightEnd)} options={hourOptions} label={t("remote.scr.nightEnd")} onchange={(v) => (cfg.nightEnd = Number(v))} />
      </div>
    </Field>
    <Field id="scr-touch" label={t("remote.scr.touchSens")}>
      <Select id="scr-touch" value={String(cfg.touchSensitivity)} options={touchOptions} wide disabled={!cfg.touchEnabled}
        onchange={(v) => (cfg.touchSensitivity = Number(v))} />
    </Field>
    {#each TOGGLES as tg (tg.f)}
      <span class="flex items-center gap-2">
        <Toggle size="small" checked={!!cfg[tg.f]} label={t(tg.k)} onclick={() => (cfg[tg.f] = !cfg[tg.f])} />
        {t(tg.k)}
      </span>
    {/each}
  </div>
</Card>
