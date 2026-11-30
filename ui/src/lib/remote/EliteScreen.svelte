<script lang="ts">
  // What the Elite will show, drawn by the remote's own firmware code from the hub's
  // config, before anything is sent. A tap on the screen does what it does on the
  // remote: an activity opens its buttons, a device its commands.
  import { Notice, Picks, type Pick } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { loadRenderer, type EliteView, type HubScreenConfig, type Renderer } from "./renderer.js";

  let { config, view = $bindable("activities"), active = $bindable(""), battery = 100 }: {
    config: HubScreenConfig;
    view?: EliteView;
    /** the hub's activity id whose buttons the commands view shows */
    active?: string;
    battery?: number;
  } = $props();

  let canvas = $state<HTMLCanvasElement>();
  let renderer = $state<Renderer | null>(null);
  let loadErr = $state<string | null>(null);
  let themeMissing = $state<string | null>(null);
  let device = $state(0);

  $effect(() => {
    loadRenderer().then((r) => (renderer = r), (e) => (loadErr = errMsg(e)));
  });

  const activities = $derived(config.activities.filter((a) => String(a.id) !== "-1"));

  $effect(() => {
    if (!renderer || !canvas) return;
    const r = renderer;
    const now = new Date();
    const state = {
      view,
      select: view === "device" ? device : 0,
      active: view === "commands" && active ? r.remoteActivityId(active) : "",
      battery,
      minutes: now.getHours() * 60 + now.getMinutes(),
    };
    // A snapshot reads the whole config, so an edit anywhere in it redraws.
    r.draw(canvas, $state.snapshot(config) as HubScreenConfig, state).then(
      (res) => { themeMissing = res.themeMissing; loadErr = null; },
      (e) => (loadErr = errMsg(e)),
    );
  });

  const picks: Pick[] = [
    { key: "activities", label: t("remote.screen.activities") },
    { key: "commands", label: t("remote.screen.commands") },
    { key: "devices", label: t("remote.screen.devices") },
    { key: "settings", label: t("remote.screen.settings") },
  ];
  const chosen = $derived([view === "device" ? "devices" : view]);

  function pick(key: string) {
    if (key === "commands" && !activities.some((a) => a.id === active)) active = activities[0]?.id ?? "";
    view = key as EliteView;
  }

  function tap(e: MouseEvent) {
    if (!renderer || !canvas) return;
    const box = canvas.getBoundingClientRect();
    const hit = renderer.hit(((e.clientX - box.left) * canvas.width) / box.width, ((e.clientY - box.top) * canvas.height) / box.height);
    if (!hit) return;
    if ("activity" in hit) {
      const r = renderer;
      const a = activities.find((x) => r.remoteActivityId(x.id) === hit.activity);
      if (a) { active = a.id; view = "commands"; }
    } else {
      device = hit.device;
      view = "device";
    }
  }
</script>

<div class="grid justify-items-center gap-3">
  <Picks {picks} {chosen} onpick={pick} />
  {#if loadErr}
    <Notice tone="err"><p>{t("remote.screen.failed", { error: loadErr })}</p></Notice>
  {:else if themeMissing}
    <Notice tone="warn"><p>{t("remote.screen.noTheme", { theme: themeMissing })}</p></Notice>
  {/if}
  <div class="rounded-[1.75rem] border border-dida-border bg-black p-4 shadow-lg">
    <!-- 240×320 is the Elite's panel; CSS keeps it at its own pixels, sharp at 2× -->
    <canvas
      bind:this={canvas} width="240" height="320" onclick={tap}
      class="block h-[320px] w-[240px] cursor-pointer [image-rendering:pixelated]"
      aria-label={t("remote.screen.label")}
    ></canvas>
  </div>
  <p class="text-s text-dida-text-faint">{t("remote.screen.noStock")}</p>
</div>
