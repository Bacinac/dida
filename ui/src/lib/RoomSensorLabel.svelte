<script lang="ts">
  // The COLLAPSED room label on the plan: one value — the room's primary reading
  // (temperature by default), the mean across its sensors, comfort-coloured. A tap
  // (handled by the parent) expands it to every reading of the room.
  import { deviceMarks } from "#lib/deviceIcons.js";
  import { Icon } from "#lib/kit/index.js";
  import { capMeta, formatValue, stateColor } from "#lib/capabilities.js";
  import { primaryCap, stripCap, type RoomCap } from "#lib/roomSensors.js";

  // `placing`: while labels are arranged a room without a strip still shows its first
  // value, or there would be nothing to drag.
  let { caps, heating = false, placing = false }: { caps: RoomCap[]; heating?: boolean; placing?: boolean } = $props();
  const prim = $derived(stripCap(caps) ?? (placing ? primaryCap(caps) : null));
  const unit = (cap: string): string => (cap === "temperature" ? "°" : (capMeta(cap).unit ?? ""));
</script>

{#if prim && prim.mean != null}
  <span class="inline-flex items-center gap-0.5 rounded-md bg-black/30 px-1.5 py-0.5 text-s font-semibold tabular-nums shadow-md backdrop-blur-sm {stateColor(prim.cap, prim.mean)}"
    >{#if heating}<span class="inline-flex text-orange-400"><Icon marks={deviceMarks("flame")} size={14} /></span>{/if}{formatValue(prim.cap, prim.mean)}<span class="opacity-60">{unit(prim.cap)}</span></span>
{/if}
