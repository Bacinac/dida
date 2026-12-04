<script lang="ts">
  // What the Elite will show, drawn by the remote's own firmware code from the hub's
  // config, before anything is sent: the screen of what the editor has open. A tap picks
  // what to edit as the remote would open it: an activity its buttons, a device its commands.
  import { Notice } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { devices } from "#lib/store.svelte.js";
  import { loadRenderer, type EliteView, type HubScreenConfig, type Renderer } from "./renderer.js";

  let { config, target = $bindable("activities"), battery = 100 }: {
    config: HubScreenConfig;
    /** what the editor has open: "activities", "house", "activities/<id>" or "devices/<id>" */
    target?: string;
    battery?: number;
  } = $props();

  let canvas = $state<HTMLCanvasElement>();
  let renderer = $state<Renderer | null>(null);
  let loadErr = $state<string | null>(null);
  let themeMissing = $state<string | null>(null);

  $effect(() => {
    loadRenderer().then((r) => (renderer = r), (e) => (loadErr = errMsg(e)));
  });

  const activities = $derived(config.activities.filter((a) => String(a.id) !== "-1"));
  // The devices as the hub pushes them to the remote, which the renderer indexes.
  const pushed = $derived(config.devices.filter((d) => d.id != null && d.name).slice(0, 16));

  const section = $derived(target.split("/")[0]);
  const ref = $derived(target.split("/")[1] ?? "");
  const view = $derived<EliteView>(
    target === "house" ? "house" : !ref ? "activities" : section === "devices" ? "device" : "commands",
  );
  const houseOn = $derived((config.mapping.house ?? [])
    .filter((x) => devices.list.find((d) => d.entityId === x.entity)?.caps["on_off"]?.value === true)
    .map((x) => x.item));
  const device = $derived(Math.max(0, pushed.findIndex((d) => String(d.id) === ref)));

  $effect(() => {
    if (!renderer || !canvas) return;
    const r = renderer;
    const now = new Date();
    const state = {
      view,
      select: view === "device" ? device : 0,
      active: view === "commands" ? r.remoteActivityId(ref) : "",
      battery,
      houseOn,
      minutes: now.getHours() * 60 + now.getMinutes(),
    };
    // A snapshot reads the whole config, so an edit anywhere in it redraws.
    r.draw(canvas, $state.snapshot(config) as HubScreenConfig, state).then(
      (res) => { themeMissing = res.themeMissing; loadErr = null; },
      (e) => (loadErr = errMsg(e)),
    );
  });

  function tap(e: MouseEvent) {
    if (!renderer || !canvas) return;
    const box = canvas.getBoundingClientRect();
    const hit = renderer.hit(((e.clientX - box.left) * canvas.width) / box.width, ((e.clientY - box.top) * canvas.height) / box.height);
    if (!hit) return;
    if ("activity" in hit) {
      const r = renderer;
      const a = activities.find((x) => r.remoteActivityId(x.id) === hit.activity);
      if (a) target = `activities/${a.id}`;
    } else if (pushed[hit.device]) {
      target = `devices/${pushed[hit.device].id}`;
    }
  }
</script>

<div class="grid justify-items-center gap-3">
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
</div>
