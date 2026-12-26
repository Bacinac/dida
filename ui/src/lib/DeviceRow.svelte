<script lang="ts">
  // A device on the Devices page, on one line: what it is, its state when it
  // has one to tell, its one glanceable value (the one its floor-plan marker
  // shows) and, for a single switch, the switch. Pressed, it opens into the
  // device's card.
  import { deviceMarks } from "#lib/deviceIcons.js";
  import type { Snippet } from "svelte";
  import CapabilityControl from "#lib/CapabilityControl.svelte";
  import { glance, hasPresenceCap, presenceOccupied, type DeviceType } from "#lib/capabilities.js";
  import { Icon, Row, State, type MenuItem } from "#lib/kit/index.js";
  import { t } from "#lib/i18n/index.js";
  import { clock } from "#lib/dt.js";
  import type { CapState, Device } from "#lib/store.svelte.js";

  let { members, name, type, open = false, ontoggle, menu = [], children }: {
    members: Device[];
    name: string;
    type: DeviceType;
    open?: boolean;
    ontoggle?: (open: boolean) => void;
    menu?: MenuItem[];
    children: Snippet;
  } = $props();

  const shown = $derived(members.map((m) =>
    Object.fromEntries(Object.entries(m.caps).filter(([c]) => !m.hiddenCaps.includes(c))) as Record<string, CapState>));
  const caps = $derived(Object.assign({}, ...shown) as Record<string, CapState>);
  const switches = $derived(members.filter((_, i) => "on_off" in (shown[i] ?? {})));
  const single = $derived(switches.length === 1 ? switches[0] : undefined);
  const lit = $derived(switches.filter((m) => m.caps.on_off?.value === true).length);
  const reading = $derived(glance(caps));
  const hasPresence = $derived(hasPresenceCap(shown));
  const occupied = $derived(presenceOccupied(shown));
  const unreachable = $derived(members.some((m) => !m.reachable));
  const downSince = $derived(Math.max(0, ...members.map((m) => (m.reachable ? 0 : m.reachableSince))));
  const heldSince = $derived(Math.max(0, ...members.map((m) => m.manualSince)));
</script>

<Row {name} {open} {ontoggle} {menu}>
  {#snippet head()}
    <span class="inline-flex shrink-0 {lit ? 'text-dida-accent' : 'text-dida-text-muted'}"><Icon marks={deviceMarks(type)} size={16} /></span>
    <span class="truncate font-semibold">{name}</span>
  {/snippet}
  {#snippet state()}
    {#if unreachable}
      <State is="off">{downSince ? t("card.unreachableSince", { t: clock(downSince) }) : t("card.unreachable")}</State>
    {:else if heldSince}
      <State is="attention">{t("card.manual")} · {clock(heldSince)}</State>
    {:else if hasPresence && occupied}
      <State is="active">{t("cap.occupancy.on")}</State>
    {/if}
  {/snippet}
  {#snippet value()}
    {#if reading}<span class="tabular-nums text-dida-text-muted">{reading}</span>{/if}
    {#if switches.length > 1}<span class="text-s tabular-nums text-dida-text-faint">{lit}/{switches.length}</span>{/if}
    {#if single?.caps.on_off}
      <CapabilityControl entityId={single.entityId} capability="on_off" cs={single.caps.on_off} compact />
    {/if}
  {/snippet}
  {@render children()}
</Row>
