<script lang="ts">
  // A device's fields, one line per capability, under the bucket they belong
  // to: what a person controls first, then settings, readings, diagnostics.
  // Each line carries what decides where the field shows: on the Devices page,
  // to the voice assistant, and — for one gang of a multi-gang device — as
  // which type.
  import { Button, Input, Row, Select, State, Toggle, type MenuItem } from "#lib/kit/index.js";
  import CapabilityControl from "#lib/CapabilityControl.svelte";
  import { capLabel, DEVICE_TYPES, numberRange, typeLabel } from "#lib/capabilities.js";
  import { parsedList } from "#lib/json.js";
  import { devices, type Device } from "#lib/store.svelte.js";
  import { t } from "#lib/i18n/index.js";
  import { SUBSECTION_TITLE_CLASS } from "#lib/ui/index.js";
  import { fieldRank, isGang, realCaps } from "./adapterDevices.js";

  let { fields }: { fields: Device[] } = $props();

  // Commandable capabilities make a field a control; the rest are readings.
  const CONTROL_CAPS = new Set([
    "on_off", "brightness", "color_temp", "color_rgb", "effect", "open_close", "lock",
    "boolean", "enum", "number", "hvac_mode", "target_temperature", "fan_mode", "fan_speed",
    "press", "source", "volume", "mute", "media_transport", "announce", "mower", "vacuum",
  ]);
  // The Matter bridge exposes what switches (on_off) or heats (hvac_mode).
  const VOICE_CAPS = new Set(["on_off", "hvac_mode"]);
  const EMPTY = { value: false, unit: null, updatedAt: 0 };
  const OPTION_CAP: Record<string, string> = {
    enum: "enum_options", effect: "effect_options", source: "source_options",
    hvac_mode: "hvac_mode_options", fan_mode: "fan_mode_options", vacuum_mode: "vacuum_mode_options",
  };
  const cmp = (a: Device, b: Device) => a.name.localeCompare(b.name, "hr", { sensitivity: "base" });

  function options(f: Device, cap: string): string[] {
    const from = OPTION_CAP[cap];
    return from ? parsedList(f.caps[from]?.value).map(String) : [];
  }
  const range = (f: Device, cap: string) =>
    cap === "number" ? numberRange(f.caps.number_options?.value) : undefined;

  const buckets = $derived.by(() => {
    const b = { controls: [] as Device[], settings: [] as Device[], sensors: [] as Device[], diagnostic: [] as Device[], unsupported: [] as Device[] };
    for (const f of fields) {
      if (f.capabilities.length === 0) b.unsupported.push(f);
      else if (f.category === "config") b.settings.push(f);
      else if (f.category === "diagnostic" || f.diagnostic) b.diagnostic.push(f);
      else if (realCaps(f.capabilities).some((c) => CONTROL_CAPS.has(c))) b.controls.push(f);
      else b.sensors.push(f);
    }
    b.controls.sort((p, q) => fieldRank(p) - fieldRank(q) || cmp(p, q));
    for (const k of ["settings", "sensors", "diagnostic", "unsupported"] as const) b[k].sort(cmp);
    return (["controls", "settings", "sensors", "diagnostic", "unsupported"] as const)
      .map((k) => ({ key: k, label: t(`fields.${k}`), fields: b[k] }))
      .filter((g) => g.fields.length);
  });
  // Separate relays only when more than one exposed field drives a load; a
  // single-gang device is typed once, on its own row.
  const perGang = $derived(fields.filter((f) => f.exposed && isGang(f)).length > 1);
  const multiEntity = $derived(fields.length > 1);

  const shown = (f: Device, c: string) => f.exposed && !f.hiddenCaps.includes(c);
  const switchable = (fs: Device[]) => fs.filter((f) => f.capabilities.length > 0);
  const allOn = (fs: Device[]) => switchable(fs).length > 0 && switchable(fs).every((f) => f.exposed);
  async function setAll(fs: Device[], on: boolean) {
    await Promise.all(switchable(fs).filter((f) => f.exposed !== on).map((f) => devices.setExposed(f.entityId, on)));
  }

  const types = DEVICE_TYPES.map((ty) => ({ value: ty, label: typeLabel(ty) }))
    .sort((a, b) => a.label.localeCompare(b.label, "hr", { sensitivity: "base" }));

  let renaming = $state<string | null>(null);
  let draft = $state("");
  function rename(f: Device) { renaming = f.entityId; draft = f.label ?? ""; }
  async function saveName(entityId: string) {
    if (renaming !== entityId) return;
    renaming = null;
    await devices.renameEntity(entityId, draft);
  }
  // A field is named on its own line when it stands alone there: one zone of
  // a presence sensor, one relay of several. A single-field device is named
  // on the device's line instead.
  const menuOf = (f: Device, caps: string[], gang: boolean): MenuItem[] =>
    gang || (caps.length === 1 && multiEntity) ? [{ label: t("common.rename"), onpick: () => { rename(f); } }] : [];
</script>

{#each buckets as b (b.key)}
  <div class="flex flex-col">
    <div class="flex items-center justify-between gap-2">
      <span class={SUBSECTION_TITLE_CLASS}>{b.label}</span>
      {#if switchable(b.fields).length}
        <Toggle size="small" checked={allOn(b.fields)} label={t("fields.toggleGroup")} title={t("fields.toggleGroup")}
          onclick={() => setAll(b.fields, !allOn(b.fields))} />
      {/if}
    </div>
    {#each b.fields as f (f.entityId)}
      {const caps = $derived(realCaps(f.capabilities))}
      {#if caps.length === 0}
        <Row name={f.name}>
          {#snippet state()}<State is="off">{t("adapters.unsupported")}</State>{/snippet}
        </Row>
      {:else}
        {const gang = $derived(perGang && f.exposed && isGang(f))}
        {#each caps as c, ci (c)}
          <Row name={caps.length > 1 ? capLabel(c) : f.name} menu={ci === 0 ? menuOf(f, caps, gang) : []}>
            {#snippet head()}
              {#if ci === 0 && renaming === f.entityId}
                <Input id="rename-{f.entityId}" bind:value={draft} placeholder={f.rawName}
                  onchange={() => saveName(f.entityId)}
                  onkeydown={(e) => { if (e.key === "Enter") void saveName(f.entityId); if (e.key === "Escape") renaming = null; }} />
              {:else}
                <span class="truncate">{caps.length > 1 ? capLabel(c) : f.name}</span>
              {/if}
            {/snippet}
            {#snippet value()}
              <CapabilityControl compact entityId={f.entityId} capability={c}
                cs={f.caps[c] ?? EMPTY} options={options(f, c)} range={range(f, c)} />
              {#if gang && ci === 0}
                <Select id="type-{f.entityId}" value={f.deviceType ?? ""} options={types} placeholder={t("adapters.deviceType")}
                  onchange={(v) => devices.setEntityType(f.entityId, v)} />
              {/if}
              {#if ci === 0 && caps.some((x) => VOICE_CAPS.has(x))}
                <Button size="small" square selected={f.voiceEffective}
                  label={f.voiceExposed === null ? t("fields.voice") : t("fields.voiceOverride")}
                  title={f.voiceExposed === null ? t("fields.voice") : t("fields.voiceOverride")}
                  onclick={() => devices.setVoiceExposed(f.entityId, !f.voiceEffective)}>🎙</Button>
              {/if}
              <Toggle size="small" checked={shown(f, c)} label={t("fields.show")} title={t("fields.show")}
                onclick={() => devices.setCapExposed(f.entityId, c, !shown(f, c))} />
            {/snippet}
          </Row>
        {/each}
      {/if}
    {/each}
  </div>
{/each}
