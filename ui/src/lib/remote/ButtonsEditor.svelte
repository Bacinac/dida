<script lang="ts">
  // What each key and on-screen button does in one activity (or on one device's own
  // page of the remote): the hard keys on the remote's body, the screen beside it. A key
  // the hub sends nothing for still reaches DIDA as a press, so a rule can do the work.
  import { Button, Input, Menu, Select, State, Toggle, type MenuItem, type Option, follow } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import { need } from "#lib/need.js";
  import type { HubPage } from "./hub.svelte.js";
  import { HUB_ENTITY, ruleLink } from "./links.js";
  import { FIXED_KEYS, blankScreenButton, commandNames, deviceCommand, keyAction, keyFace, keyLayout, type KeySection } from "./keys.js";
  import type { HubButtons } from "./renderer.js";
  import ActionFields from "./ActionFields.svelte";
  import IconField from "./IconField.svelte";

  let { hub, target }: {
    hub: HubPage;
    /** "activities/<id>" or "devices/<id>" */
    target: string;
  } = $props();

  let key = $state("");

  const rowMenu = (i: number): MenuItem[] => [
    { label: t("remote.keys.up"), disabled: i === 0, onpick: () => { moveScreenButton(i, i - 1); } },
    { label: t("remote.keys.down"), disabled: i === screenButtons.length - 1, onpick: () => { moveScreenButton(i, i + 1); } },
    { label: t("common.delete"), danger: true, onpick: () => { removeScreenButton(i); } },
  ];
  const screenLayouts = $derived<Option[]>([
    { value: "list", label: t("remote.scr.list") },
    { value: "grid", label: t("remote.scr.grid") },
  ]);
  let dragFrom = $state<number | null>(null);

  const section = $derived(target.split("/")[0] as "activities" | "devices");
  const ref = $derived(target.split("/")[1] ?? "");
  const activity = $derived(section === "activities" ? hub.kept.find((a) => a.id === ref) : undefined);
  const device = $derived(section === "devices" ? hub.devices.find((d) => d.id === ref) : undefined);
  const title = $derived(activity?.name ?? device?.name ?? "");
  const own = $derived(activity ? (activity.deviceIds ?? []).map(String) : device ? [device.id] : []);
  const buttons = $derived<HubButtons | undefined>(hub.mappingEdit?.[section]?.[ref]);
  const screenButtons = $derived(buttons?.screen_buttons ?? []);
  const chosen = $derived(keyAction(buttons, key));
  const firstDevice = $derived(own[0] ?? hub.devices[0]?.id ?? "");
  const layout = $derived(keyLayout(hub.slots.find((s) => s.slot === hub.slot)?.model));

  $effect(() => {
    follow(target);
    key = "";
  });

  /** The keys of the open target, made on first edit (the hub omits a page with none). */
  function edit(): HubButtons {
    const m = need(hub.mappingEdit, "the key mapping under edit");
    m[section] ??= {};
    return (m[section][ref] ??= {});
  }

  function setKey(kind: string) {
    const b = edit();
    if (kind === "") delete b[key];
    else if (kind === "device_cmd") {
      const dev = firstDevice;
      b[key] = deviceCommand(dev, commandNames(hub.devices.find((d) => d.id === dev))[0] ?? "");
    }
  }

  function keyRule(k: string): string {
    return ruleLink({
      entity_id: `${HUB_ENTITY}_remote${hub.slot}`,
      capability: "button",
      to: k,
      name: `${title} ${k}`,
    });
  }

  function addScreenButton() {
    const dev = firstDevice;
    (edit().screen_buttons ??= []).push(blankScreenButton(dev, commandNames(hub.devices.find((d) => d.id === dev))[0] ?? ""));
  }
  function moveScreenButton(from: number, to: number) {
    const list = (edit().screen_buttons ??= []);
    if (to < 0 || to >= list.length || from === to) return;
    const [b] = list.splice(from, 1);
    if (b) list.splice(to, 0, b);
  }
  function setScreenLayout(v: string) {
    need(hub.screenEdit, "the screen under edit").screenLayout = v as "list" | "grid";
  }
  function removeScreenButton(i: number) {
    edit().screen_buttons?.splice(i, 1);
  }

</script>

{#snippet keys(sec: KeySection)}
  <div class="grid gap-1 rounded-[1.5rem] border border-dida-border bg-dida-panel-2 p-4">
    {#if sec.label}<span class="text-s text-dida-text-faint">{t(sec.label)}</span>{/if}
    {#each sec.rows as row, ri (ri)}
      <div class="grid grid-cols-12 gap-1">
        {#each row as k, i (`${k}-${i}`)}
          <div class="grid min-w-[3.5rem]" style:grid-column={`span ${12 / row.length}`}>
            {#if FIXED_KEYS.has(k)}
              <Button size="small" disabled title={k}>{keyFace(k)}</Button>
            {:else if k}
              <Button size="small" selected={key === k} title={k} onclick={() => (key = k)}>
                <span class:opacity-50={!keyAction(buttons, k)}>{keyFace(k)}</span>
              </Button>
            {/if}
          </div>
        {/each}
      </div>
    {/each}
  </div>
{/snippet}

<div class="grid gap-4 md:grid-cols-[auto_1fr]">
  <div class="grid w-fit content-start gap-4">
    {#each layout.body as sec, si (si)}{@render keys(sec)}{/each}
  </div>

  <div class="grid content-start gap-3">
    {#if key}
      <div class="grid gap-2 rounded border border-dida-border p-3">
        <div class="flex flex-wrap items-center gap-2">
          <span class="font-semibold">{keyFace(key)}</span>
          <span class="font-mono text-s text-dida-text-faint">{key}</span>
        </div>
        <Select value={chosen?.action ?? ""} label={t("remote.keys.does")} onchange={setKey}
          options={[{ value: "", label: t("remote.keys.toDida") }, { value: "device_cmd", label: t("remote.keys.hubCommand") }]} />
        {#if chosen?.action === "device_cmd"}
          <div class="flex flex-wrap gap-2"><ActionFields action={chosen} devices={hub.devices} {own} /></div>
        {/if}
        <div class="flex flex-wrap gap-2">
          <Button size="small" href={keyRule(key)}>{t("remote.keys.pressRule")}</Button>
          <Button size="small" href="/automations?q={encodeURIComponent(key)}">{t("remote.keys.findRules")}</Button>
        </div>
      </div>
    {/if}

    <div class="grid gap-2">
      <div class="flex flex-wrap items-center gap-2">
        <span class="font-semibold">{t("remote.keys.screen")}</span>
        {#if hub.screenEdit}
          <Select value={hub.screenEdit.screenLayout ?? "list"} options={screenLayouts} label={t("remote.scr.screenLayout")}
            onchange={setScreenLayout} />
        {/if}
        <div class="ml-auto">
          <Button size="small" disabled={!hub.devices.length} onclick={addScreenButton}>{t("remote.keys.addScreen")}</Button>
        </div>
      </div>
      {#each screenButtons as s, i (i)}
        <div
          role="listitem" draggable="true"
          class="rounded border border-dida-border p-2" class:opacity-50={dragFrom === i}
          ondragstart={() => (dragFrom = i)}
          ondragend={() => (dragFrom = null)}
          ondragover={(e) => { e.preventDefault(); }}
          ondrop={(e) => { e.preventDefault(); if (dragFrom !== null) moveScreenButton(dragFrom, i); dragFrom = null; }}
        >
          <div class="flex flex-wrap items-center gap-2">
            <span class="cursor-grab text-dida-text-faint" aria-hidden="true">☰</span>
            <Input bind:value={s.label} chars={12} placeholder={t("remote.keys.label")} label={t("remote.keys.label")} />
            <IconField {hub} bind:value={s.icon} name={s.label} />
            <span class="flex items-center gap-1 text-s">
              <Toggle size="small" checked={!!s.hold} label={t("remote.keys.hold")} onclick={() => (s.hold = s.hold ? undefined : true)} />
              {t("remote.keys.hold")}
            </span>
            {#if !s.label.trim()}<State is="fault">{t("remote.keys.needsLabel")}</State>{/if}
            {#if s.action === "device_cmd"}
              <ActionFields action={s} devices={hub.devices} {own} />
            {:else}
              <span class="text-s text-dida-text-faint">{s.action}</span>
            {/if}
            <div class="ml-auto"><Menu items={rowMenu(i)} label={s.label} /></div>
          </div>
        </div>
      {:else}
        <p class="text-s text-dida-text-faint">{t("remote.keys.noScreen")}</p>
      {/each}
    </div>

    {#if layout.pad}<div class="w-fit">{@render keys(layout.pad)}</div>{/if}
  </div>
</div>
