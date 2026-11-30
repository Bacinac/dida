<script lang="ts">
  // What each key and on-screen button does in one activity (or on one device's own
  // page of the remote). A key the hub sends nothing for still reaches DIDA as a
  // press, so a rule can do the work instead.
  import { Button, Card, SaveButton, Tag, toasts } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import type { HubPage } from "./hub.svelte.js";
  import { HUB_ENTITY, ruleLink } from "./links.js";
  import { KEY_GROUPS, blankScreenButton, commandNames, deviceCommand, keyAction, keyFace } from "./keys.js";
  import type { HubButtons } from "./renderer.js";
  import ActionFields from "./ActionFields.svelte";

  let { hub, target = $bindable("") }: {
    hub: HubPage;
    /** "activities/<id>" or "devices/<id>" */
    target?: string;
  } = $props();

  let key = $state("");
  let saving = $state(false);
  let dragFrom = $state<number | null>(null);

  const section = $derived(target.split("/")[0] as "activities" | "devices");
  const ref = $derived(target.split("/")[1] ?? "");
  const activity = $derived(section === "activities" ? hub.kept.find((a) => String(a.id) === ref) : undefined);
  const device = $derived(section === "devices" ? hub.devices.find((d) => String(d.id) === ref) : undefined);
  const title = $derived(activity?.name ?? device?.name ?? "");
  const own = $derived(activity ? (activity.deviceIds ?? []).map(String) : device ? [String(device.id)] : []);
  const buttons = $derived.by((): HubButtons | undefined => hub.mappingEdit?.[section]?.[ref]);
  const screenButtons = $derived(buttons?.screen_buttons ?? []);
  const chosen = $derived(keyAction(buttons, key));
  const firstDevice = $derived(own[0] ?? String(hub.devices[0]?.id ?? ""));

  $effect(() => {
    if (!target && hub.kept.length) target = `activities/${hub.kept[0].id}`;
  });

  /** The keys of the open target, made on first edit (the hub omits a page with none). */
  function edit(): HubButtons {
    const m = hub.mappingEdit!;
    m[section] ??= {};
    return (m[section]![ref] ??= {});
  }

  function setKey(kind: string) {
    const b = edit();
    if (kind === "") delete b[key];
    else if (kind === "device_cmd") {
      const dev = firstDevice;
      b[key] = deviceCommand(dev, commandNames(hub.devices.find((d) => String(d.id) === dev))[0] ?? "");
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
    (edit().screen_buttons ??= []).push(blankScreenButton(dev, commandNames(hub.devices.find((d) => String(d.id) === dev))[0] ?? ""));
  }
  function moveScreenButton(from: number, to: number) {
    const list = edit().screen_buttons!;
    if (to < 0 || to >= list.length || from === to) return;
    const [b] = list.splice(from, 1);
    list.splice(to, 0, b);
  }
  function removeScreenButton(i: number) {
    edit().screen_buttons!.splice(i, 1);
  }

  async function save() {
    saving = true;
    try {
      await hub.saveMapping();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      saving = false;
    }
  }

  /** Icon names the remote already uses, offered when naming a new one. */
  const knownIcons = $derived.by(() => {
    const names = new Set<string>();
    for (const part of [hub.mappingEdit?.activities, hub.mappingEdit?.devices])
      for (const b of Object.values(part ?? {}))
        for (const s of b.screen_buttons ?? []) if (s.icon) names.add(s.icon);
    return [...names].sort((a, b) => a.localeCompare(b, "hr"));
  });
</script>

<Card title={t("remote.keys.title")}>
  {#snippet actions()}
    <SaveButton size="small" dirty={hub.mappingDirty} {saving}
      blocked={Object.values(hub.mappingEdit?.activities ?? {}).concat(Object.values(hub.mappingEdit?.devices ?? {}))
        .some((b) => (b.screen_buttons ?? []).some((s) => !s.label.trim()))}
      onclick={save} />
  {/snippet}
  <div class="grid gap-4">
    <select bind:value={target} onchange={() => (key = "")} class="w-full max-w-xs" aria-label={t("remote.keys.target")}>
      <optgroup label={t("remote.keys.activities")}>
        {#each hub.kept as a (a.id)}<option value={`activities/${a.id}`}>{a.name}</option>{/each}
      </optgroup>
      <optgroup label={t("remote.keys.devices")}>
        {#each [...hub.devices].sort((a, b) => a.name.localeCompare(b.name, "hr")) as d (d.id)}<option value={`devices/${d.id}`}>{d.name}</option>{/each}
      </optgroup>
    </select>

    <div class="grid gap-4 md:grid-cols-[auto_1fr]">
      <!-- the keys laid out roughly as on the Elite, top to bottom -->
      <div class="grid w-fit content-start gap-3 rounded-[1.5rem] border border-dida-border bg-dida-panel-2 p-4">
        {#each KEY_GROUPS as g (g.key)}
          <div class="grid gap-1">
            <span class="text-s text-dida-text-faint">{t(g.key)}</span>
            <div class="grid gap-1" style:grid-template-columns={`repeat(${g.cols}, minmax(3.5rem, 1fr))`}>
              {#each g.keys as k, i (`${k}-${i}`)}
                {#if k}
                  <Button size="small" selected={key === k} title={k} onclick={() => (key = k)}>
                    <span class={keyAction(buttons, k) ? "" : "opacity-50"}>{keyFace(k)}</span>
                  </Button>
                {:else}<span></span>{/if}
              {/each}
            </div>
          </div>
        {/each}
      </div>

      <div class="grid content-start gap-3">
        {#if key}
          <div class="grid gap-2 rounded border border-dida-border p-3">
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-semibold">{keyFace(key)}</span>
              <span class="font-mono text-s text-dida-text-faint">{key}</span>
            </div>
            <select
              value={chosen ? (chosen.action === "device_cmd" ? "device_cmd" : chosen.action) : ""}
              onchange={(e) => setKey(e.currentTarget.value)} class="w-full max-w-xs" aria-label={t("remote.keys.does")}
            >
              <option value="">{t("remote.keys.toDida")}</option>
              <option value="device_cmd">{t("remote.keys.hubCommand")}</option>
              {#if chosen && chosen.action !== "device_cmd"}<option value={chosen.action}>{chosen.action}</option>{/if}
            </select>
            {#if chosen?.action === "device_cmd"}
              <div class="flex flex-wrap gap-2"><ActionFields action={chosen} devices={hub.devices} {own} /></div>
            {:else if !chosen}
              <p class="text-s text-dida-text-faint">{t("remote.keys.toDidaHint")}</p>
            {/if}
            <div class="flex flex-wrap gap-2">
              <Button size="small" href={keyRule(key)}>{t("remote.keys.pressRule")}</Button>
              <Button size="small" href={`/automations?q=${encodeURIComponent(key)}`}>{t("remote.keys.findRules")}</Button>
            </div>
          </div>
        {:else}
          <p class="text-m text-dida-text-faint">{t("remote.keys.pick")}</p>
        {/if}

        <div class="grid gap-2">
          <div class="flex items-center justify-between gap-2">
            <span class="font-semibold">{t("remote.keys.screen")}</span>
            <Button size="small" disabled={!hub.devices.length} onclick={addScreenButton}>{t("remote.keys.addScreen")}</Button>
          </div>
          {#each screenButtons as s, i (i)}
            <div
              role="listitem" draggable="true"
              class="rounded border border-dida-border p-2 {dragFrom === i ? 'opacity-50' : ''}"
              ondragstart={() => (dragFrom = i)}
              ondragend={() => (dragFrom = null)}
              ondragover={(e) => e.preventDefault()}
              ondrop={(e) => { e.preventDefault(); if (dragFrom !== null) moveScreenButton(dragFrom, i); dragFrom = null; }}
            >
              <div class="flex flex-wrap items-center gap-2">
                <span class="cursor-grab text-dida-text-faint" aria-hidden="true">☰</span>
                <input bind:value={s.label} class="w-28" placeholder={t("remote.keys.label")} aria-label={t("remote.keys.label")} />
                <input bind:value={s.icon} list="remote-icons" class="w-24" placeholder={t("remote.keys.iconName")} aria-label={t("remote.keys.iconName")} />
                {#if !s.label.trim()}<Tag tone="err">{t("remote.keys.needsLabel")}</Tag>{/if}
                {#if s.action === "device_cmd"}
                  <ActionFields action={s} devices={hub.devices} {own} />
                {:else}
                  <span class="text-s text-dida-text-faint">{s.action}</span>
                {/if}
                <div class="ml-auto flex gap-1">
                  <Button size="small" disabled={i === 0} label={t("remote.keys.up")} title={t("remote.keys.up")} onclick={() => moveScreenButton(i, i - 1)}>↑</Button>
                  <Button size="small" disabled={i === screenButtons.length - 1} label={t("remote.keys.down")} title={t("remote.keys.down")} onclick={() => moveScreenButton(i, i + 1)}>↓</Button>
                  <Button size="small" tone="danger" label={t("common.delete")} title={t("common.delete")} onclick={() => removeScreenButton(i)}>✕</Button>
                </div>
              </div>
            </div>
          {:else}
            <p class="text-s text-dida-text-faint">{t("remote.keys.noScreen")}</p>
          {/each}
          <datalist id="remote-icons">{#each knownIcons as n (n)}<option value={n}></option>{/each}</datalist>
        </div>
      </div>
    </div>
  </div>
</Card>
