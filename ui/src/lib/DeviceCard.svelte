<script lang="ts">
  // The inside of a device's row: ONE physical device (all entities sharing a
  // device_key, or the derived adapter:node group). Its facets are split by role
  // — HERO controls (actuators / climate / media), READINGS one under another
  // (each opens its graph), and folded SETTINGS and DIAGNOSTICS (technical fields the
  // user opted back in). One shared shell; the hero adapts to the device type.
  import CapabilityControl from "#lib/CapabilityControl.svelte";
  import MediaPlayer from "#lib/MediaPlayer.svelte";
  import ClimateCard from "#lib/ClimateCard.svelte";
  import Remote from "#lib/Remote.svelte";
  import Sparkline from "#lib/Sparkline.svelte";
  import { adapterLabel, capRank, capLabel, capMeta, isActuator, deviceType, formatValue, DEVICE_TYPES, OPTION_CAPS, typeLabel, type DeviceType } from "#lib/capabilities.js";
  import { isMediaPlayer, MEDIA_CAPS } from "#lib/media.js";
  import { isRemote, remoteButtonIds } from "#lib/remote.js";
  import { isClimate, CLIMATE_CAPS } from "#lib/climate.js";
  import { t } from "#lib/i18n/index.js";
  import { Button, Input, OpenForm, Pairs, Row, Select } from "#lib/kit/index.js";
  import { devices, type CapState, type Device } from "#lib/store.svelte.js";
  import { areaExempt } from "#lib/devices.js";
  import { auth } from "#lib/auth.svelte.js";
  import type { Area } from "#lib/api.js";

  let { members, name, deviceKey, areas = [], onassign, ondetail, spark, type: unitType }: {
    members: Device[];
    name: string;
    deviceKey: string;   // group key (device_key, or the entity_id for ungrouped) — the rename target
    areas?: Area[];
    onassign?: (entityId: string, areaId: number | null) => void;
    ondetail?: (entityId: string) => void;   // open the per-device detail panel
    spark?: number[];    // shape of this device's main reading over the last day
    type?: DeviceType;   // resolved device type (respects the user's type override); falls back to caps-derived
  } = $props();

  // The option blobs (OPTION_CAPS) plus what the media/AVR hero renders itself and
  // the identity_presence footnote, which is never its own field.
  const META_CAPS = new Set([...OPTION_CAPS, "source", "channel", "identity_since"]);

  // A composed hero exists for climate/media devices — those caps render as one
  // block, so they're pulled out of the generic field list (only for that member).
  const climateMember = $derived(members.find(isClimate) ?? null);
  const mediaMember = $derived(members.find(isMediaPlayer) ?? null);
  // A universal-remote device: its own hero (source picker + D-pad). The head's
  // source is already hidden (META_CAPS); its press-button siblings are pulled
  // into the Remote widget, so they're excluded from the generic field list.
  const remoteMode = $derived(mediaMember ? false : isRemote(members));
  const remoteBtnIds = $derived(remoteMode ? remoteButtonIds(members) : new Set<string>());

  interface Field { entity: Device; cap: string; cs: CapState; }
  const fields = $derived.by<Field[]>(() => {
    const out: Field[] = [];
    for (const m of members) {
      if (remoteBtnIds.has(m.entityId)) continue; // a remote key → shown in the Remote hero
      for (const cap of Object.keys(m.caps)) {
        if (META_CAPS.has(cap)) continue;
        if (m.hiddenCaps.includes(cap)) continue; // user hid this capability
        if (m === climateMember && CLIMATE_CAPS.has(cap)) continue;
        if (m === mediaMember && MEDIA_CAPS.has(cap)) continue;
        out.push({ entity: m, cap, cs: m.caps[cap] });
      }
    }
    return out;
  });

  const byRank = (a: Field, b: Field) => capRank(a.cap) - capRank(b.cap);
  // Each facet's display zone. The adapter tags a field "control" (primary,
  // shown), "config" (a setting) or "diagnostic" (technical); the legacy
  // `diagnostic` flag still folds an untagged technical entity into diagnostics.
  function zoneOf(f: Field): "control" | "config" | "diagnostic" {
    const c = f.entity.category;
    if (c === "config") return "config";
    if (c === "diagnostic" || f.entity.diagnostic) return "diagnostic";
    return "control";
  }
  // Control-zone facets split by role: actuators → hero, numeric sensors →
  // readings chips, other read-only fields → their own rows. Config and
  // diagnostic zones each get a collapsed section of their own.
  const controlFields = $derived(fields.filter((f) => zoneOf(f) === "control"));
  const controls = $derived(controlFields.filter((f) => isActuator(f.cap)).sort(byRank));
  const metrics = $derived(
    controlFields.filter((f) => !isActuator(f.cap) && capMeta(f.cap).control === "sensor").sort(byRank),
  );
  const otherReadings = $derived(
    controlFields.filter((f) => !isActuator(f.cap) && capMeta(f.cap).control !== "sensor").sort(byRank),
  );
  const settings = $derived(fields.filter((f) => zoneOf(f) === "config").sort(byRank));
  const diagnostics = $derived(fields.filter((f) => zoneOf(f) === "diagnostic").sort(byRank));

  const allCaps = $derived(Object.assign({}, ...members.map((m) => m.caps)) as Record<string, CapState>);
  const type = $derived(unitType ?? deviceType(allCaps));
  const adapters = $derived([...new Set(members.map((m) => m.adapter))]);
  // Non-spatial devices (presence/calendar/notify/astro) get no room picker.
  const roomExempt = $derived(areaExempt({ type, adapters, site: devices.deviceSite(deviceKey) }));
  const areaId = $derived(members.find((m) => m.areaId != null)?.areaId ?? null);
  const lastSeen = $derived(Math.max(0, ...members.map((m) => m.lastSeen)));

  // Reachability is device-level; what is last-known while it is away dims.
  const unreachable = $derived(members.length > 0 && members.some((m) => !m.reachable));

  // When a card groups several entities that each carry their OWN name — a heating
  // controller's per-room facets, an ESPHome node's many sensors — the capability
  // label alone repeats ("Target temperature" eight times, one per room, with
  // nothing to say which). Prefix the row with the entity's name so the rooms are
  // distinguishable. The card is already titled `name`, so strip a redundant
  // leading copy: "Heating living" under "Heating" reads as "living". Returns null
  // for an entity with no name of its own (a one-relay Shelly) or whose name IS the
  // card title (the system entity), where the plain capability label is right.
  function facetPrefix(entity: Device): string | null {
    if (!entity.hasOwnName) return null;
    const n = entity.name.trim();
    if (!n || n === name) return null;
    const pre = name + " ";
    return n.toLowerCase().startsWith(pre.toLowerCase()) ? n.slice(pre.length) : n;
  }
  function facetLabel(entity: Device, cap: string): string {
    const p = facetPrefix(entity);
    return p ? `${p} · ${capLabel(cap)}` : capLabel(cap);
  }

  // Selectable values / device range for an actuator field, from the *_options
  // metadata published on that same entity.
  function jsonList(entity: Device, cap: string): string[] {
    const v = entity.caps[cap]?.value;
    if (typeof v !== "string") return [];
    try {
      const a = JSON.parse(v);
      return Array.isArray(a) ? a.map(String) : [];
    } catch {
      return [];
    }
  }
  function optionsFor(f: Field): string[] {
    if (f.cap === "enum") return jsonList(f.entity, "enum_options");
    if (f.cap === "vacuum_mode") return jsonList(f.entity, "vacuum_mode_options");
    if (f.cap === "effect") return jsonList(f.entity, "effect_options");
    return [];
  }
  function rangeFor(f: Field): { min?: number; max?: number; step?: number } | undefined {
    if (f.cap !== "number") return undefined;
    const v = f.entity.caps["number_options"]?.value;
    if (typeof v !== "string") return undefined;
    try { const o = JSON.parse(v); return { min: o.min, max: o.max, step: o.step }; } catch { return undefined; }
  }
  function unitOf(f: Field): string {
    return f.cs.unit ?? capMeta(f.cap).unit ?? "";
  }

  function ago(ms: number): string {
    if (!ms) return t("ago.never");
    const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
    if (s < 60) return t("ago.s", { n: s });
    const m = Math.round(s / 60);
    if (m < 60) return t("ago.min", { n: m });
    const h = Math.round(m / 60);
    if (h < 24) return t("ago.h", { n: h });
    return t("ago.d", { n: Math.round(h / 24) });
  }

  const assignAll = (a: number | null) => { for (const m of members) onassign?.(m.entityId, a); };
  const cmp = (a: string, b: string) => a.localeCompare(b, "hr", { sensitivity: "base" });
  const typeOptions = DEVICE_TYPES.map((ty) => ({ value: ty, label: typeLabel(ty) })).sort((a, b) => cmp(a.label, b.label));
  const roomOptions = $derived(areas.map((a) => ({ value: String(a.id), label: devices.roomLabel(a) })).sort((a, b) => cmp(a.label, b.label)));
  const kind = $derived.by(() => {
    const kinds = new Set(members.map((m) => m.deviceType).filter(Boolean));
    return kinds.size === 1 ? [...kinds][0] as string : "";
  });

  // A blank name clears the label back to the adapter's own.
  let renaming = $state(false);
  let draft = $state("");
  $effect(() => {
    if (renaming) draft = name;
  });
</script>

{#if auth.isAdmin}
  <div class="flex flex-wrap items-end gap-2">
    <OpenForm label={t("common.rename")} size="small" bind:open={renaming} dirty={draft.trim() !== name}
      onsave={() => devices.renameDevice(deviceKey, draft.trim() || null)}>
      <Input id="device-name-{deviceKey}" bind:value={draft} />
    </OpenForm>
    {#if !renaming}
      <Select id="device-kind-{deviceKey}" value={kind} options={typeOptions} placeholder={t("adapters.deviceType")}
        onchange={(v) => devices.setDeviceType(deviceKey, v)} />
      {#if !roomExempt}
        <Select id="device-room-{deviceKey}" value={String(areaId ?? "")} options={roomOptions} none={t("adapters.noRoom")}
          onchange={(v) => assignAll(v ? Number(v) : null)} />
      {/if}
    {/if}
    {#if spark && spark.length > 1}<Sparkline values={spark} />{/if}
  </div>
{/if}

<!-- every value below is last-known while the device is unreachable -->
<div class={unreachable ? "flex flex-col gap-2 opacity-45" : "flex flex-col gap-2"}>
  {#if climateMember}<ClimateCard device={climateMember} />{/if}
  {#if mediaMember}<MediaPlayer device={mediaMember} compact />{/if}
  {#if remoteMode}<Remote {members} />{/if}
  {#if controls.length}
    <div class="divide-y divide-dida-border/60">
      {#each controls as f (f.entity.entityId + f.cap)}
        <CapabilityControl
          entityId={f.entity.entityId}
          capability={f.cap}
          cs={f.cs}
          name={facetPrefix(f.entity) ? facetLabel(f.entity, f.cap) : undefined}
          options={optionsFor(f)}
          range={rangeFor(f)}
          sinceIso={f.cap === "identity_presence"
            ? String(f.entity.caps["identity_since"]?.value ?? "")
            : undefined}
        />
      {/each}
    </div>
  {/if}

  {#if metrics.length}
    <div class="flex flex-col">
      {#each metrics as f (f.entity.entityId + f.cap)}
        <Row name={facetLabel(f.entity, f.cap)}>
          {#snippet value()}
            <Button tone="quiet" size="small" label={`${t("detail.title")}: ${facetLabel(f.entity, f.cap)}`}
              onclick={() => ondetail?.(f.entity.entityId)}
            ><span class="tabular-nums">{typeof f.cs.value === "number" ? formatValue(f.cap, f.cs.value) : f.cs.value}{unitOf(f)}</span></Button>
          {/snippet}
        </Row>
      {/each}
    </div>
  {/if}

  {#if otherReadings.length}
    <div class="divide-y divide-dida-border/60">
      {#each otherReadings as f (f.entity.entityId + f.cap)}
        <CapabilityControl entityId={f.entity.entityId} capability={f.cap} cs={f.cs}
          name={facetPrefix(f.entity) ? facetLabel(f.entity, f.cap) : undefined} />
      {/each}
    </div>
  {/if}

  {#if !controls.length && !metrics.length && !otherReadings.length && !settings.length && !diagnostics.length && !climateMember && !mediaMember && !remoteMode}
    <p class="text-s text-dida-text-faint">{t("card.noReadings")}</p>
  {/if}

  {#if settings.length}
    <Row name={t("devices.settings")}>
      {#snippet value()}<span class="text-s text-dida-text-faint">{settings.length}</span>{/snippet}
      <div class="divide-y divide-dida-border/60">
        {#each settings as f (f.entity.entityId + f.cap)}
          <CapabilityControl entityId={f.entity.entityId} capability={f.cap} cs={f.cs}
            name={facetPrefix(f.entity) ? facetLabel(f.entity, f.cap) : undefined}
            options={optionsFor(f)} range={rangeFor(f)} />
        {/each}
      </div>
    </Row>
  {/if}
  {#if diagnostics.length}
    <Row name={t("devices.diagnostics")}>
      {#snippet value()}<span class="text-s text-dida-text-faint">{diagnostics.length}</span>{/snippet}
      <div class="divide-y divide-dida-border/60">
        {#each diagnostics as f (f.entity.entityId + f.cap)}
          <CapabilityControl entityId={f.entity.entityId} capability={f.cap} cs={f.cs}
            name={facetPrefix(f.entity) ? facetLabel(f.entity, f.cap) : undefined} />
        {/each}
      </div>
    </Row>
  {/if}
</div>

<Pairs pairs={[
  { label: t("devices.adapter"), value: adapters.map(adapterLabel).join(", ") },
  { label: t("devices.seen"), value: ago(lastSeen) },
]} />
