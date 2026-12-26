<script lang="ts">
  // Inline history popover, on the plan. For one reading it is a chart with a range
  // picker, the same TimeChart as /history. For a room it is the room's readings one
  // under another, each on a line, and the chart of the one that is pressed opens
  // under it; nothing is charted until then. A reading can be backed by
  // several sensors (a two-thermometer room): we plot the room MEAN over time,
  // bucket-aligned across those sensors (one sensor → its own series, exactly).
  import { Button, Picks, Row } from "#lib/kit/index.js";
  import { api, type HistorySeries, type HistoryNumPoint, type HistoryStrPoint } from "#lib/api.js";
  import {
    MOWER_STATE_ORDER, capLabel, capMeta, mowerStateLabel, parkedVehicleLane, parkedVehicleLaneLabel,
  } from "#lib/capabilities.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import TimeChart from "#lib/TimeChart.svelte";

  interface Reading { entityId: string; cap: string }
  let { readings: one = [], cap: oneCap = "", name, rows = [], ondetail }: {
    // one reading's history …
    readings?: Reading[]; cap?: string; name: string;
    // … or a room's readings, each with what backs it
    rows?: { cap: string; value: string; tone?: string; readings: Reading[] }[];
    ondetail?: (entityId: string) => void;   // open the device-detail panel
  } = $props();

  let open = $state<string | null>(null);   // the room reading whose chart is open
  const row = $derived(rows.find((r) => r.cap === open) ?? null);
  const cap = $derived(rows.length ? (row?.cap ?? "") : oneCap);
  const readings = $derived(rows.length ? (row?.readings ?? []) : one);
  const lead = $derived(readings[0]);

  // Short on purpose: the ranges share the heading's row.
  const RANGES = [{ hours: 6, label: "6h" }, { hours: 24, label: "24h" }, { hours: 168, label: "7d" }, { hours: 720, label: "30d" }];

  let hours = $state(24);
  // Boolean channels (on_off, occupancy, contact …) are stored as 0/1 — render
  // them as an on/off step timeline, not a floating-point line.
  const step = $derived(["toggle", "binary"].includes(capMeta(cap).control));
  let series = $state<HistorySeries | null>(null);
  // Categorical lane labels (mower docked/mowing/…) when the channel is a string
  // state: the series carries lane indices, this carries their display names.
  let states = $state<string[] | null>(null);
  let stateKeys = $state<string[] | null>(null);   // the raw names behind the labels
  let loading = $state(false);
  let err = $state<string | null>(null);
  let reqSeq = 0; // guards against a slow earlier range overwriting a newer one

  const stateLabel = (s: string): string =>
    cap === "mower" || cap === "vacuum" ? mowerStateLabel(s)
    : cap === "parked_vehicle" ? parkedVehicleLaneLabel(s)
    : s;

  // A string-state series (raw change points) → index-valued step series + lane
  // labels. States sit in canonical order when we know one (mower), else in
  // first-seen order; the last state is extended to "now" so the step reaches
  // the right edge of the chart instead of dying at the last transition.
  function toLanes(pts: HistoryStrPoint[], bucket: number): { s: HistorySeries; labels: string[]; order: string[] } {
    const seen: string[] = [];
    for (const p of pts) if (!seen.includes(p.s)) seen.push(p.s);
    const canon = MOWER_STATE_ORDER.filter((x) => seen.includes(x));
    const order = cap === "mower" || cap === "vacuum" ? [...canon, ...seen.filter((x) => !canon.includes(x))] : seen;
    const num: HistoryNumPoint[] = pts.map((p) => {
      const v = order.indexOf(p.s);
      return { ts: p.ts, v, min: v, max: v, last: v };
    });
    const lastV = num.at(-1)?.v;
    if (lastV !== undefined) num.push({ ts: Date.now(), v: lastV, min: lastV, max: lastV, last: lastV });
    return { s: { capability: cap, numeric: true, bucket_seconds: bucket, points: num },
             labels: order.map(stateLabel), order };
  }

  // A reading mirrored from another installation is LIVE here and archived THERE,
  // so this house has no series to draw. Say that instead of asking for one and
  // rendering "no data", which reads as a broken sensor.
  const remote = $derived(readings.length > 0 && readings.every((r) => r.entityId.startsWith("peer:")));

  $effect(() => {
    if (!readings.length) { reqSeq++; series = null; return; }
    if (!remote) void load($state.snapshot(readings), hours);
  });

  async function load(rs: { entityId: string; cap: string }[], h: number) {
    const seq = ++reqSeq;
    loading = true;
    err = null;
    try {
      const all = (await Promise.all(
        rs.map((r) => api.history(r.entityId, [r.cap], h).then((res) => res.series[0] ?? null).catch(() => null)),
      )).filter((s): s is HistorySeries => s != null);
      if (seq !== reqSeq) return; // a newer range was requested — drop this stale result
      const got = all.filter((s) => s.numeric);
      const [first] = got;
      const strs = all.find((s) => !s.numeric && s.points.length);
      if (!got.some((s) => s.points.length) && strs) {
        // A string-state channel (mower run-state, enum): categorical timeline.
        const pts = strs.points as HistoryStrPoint[];
        const lanes = toLanes(
          cap === "parked_vehicle" ? pts.map((p) => ({ ...p, s: parkedVehicleLane(p.s) })) : pts,
          strs.bucket_seconds,
        );
        series = lanes.s;
        states = lanes.labels;
        stateKeys = lanes.order;
      } else if (!first || got.length === 1) {
        states = null;
        stateKeys = null;
        series = first ?? null;
      } else {
        // Mean across sensors, aligned by bucket timestamp.
        states = null;
        stateKeys = null;
        const byTs = new Map<number, number[]>();
        for (const s of got) for (const p of s.points as HistoryNumPoint[]) {
          const arr = byTs.get(p.ts) ?? []; arr.push(p.v); byTs.set(p.ts, arr);
        }
        const points: HistoryNumPoint[] = [...byTs.entries()].sort((a, b) => a[0] - b[0]).map(([ts, vs]) => {
          const v = vs.reduce((s, x) => s + x, 0) / vs.length;
          return { ts, v, min: Math.min(...vs), max: Math.max(...vs), last: v };
        });
        series = { capability: cap, numeric: true, bucket_seconds: first.bucket_seconds, points };
      }
    } catch (e) {
      if (seq !== reqSeq) return;
      err = errMsg(e);
      series = null;
      states = null;
      stateKeys = null;
    } finally {
      if (seq === reqSeq) loading = false;
    }
  }
</script>

{#snippet ranges()}
  <Picks small picks={RANGES.map((r) => ({ key: String(r.hours), label: r.label }))} chosen={[String(hours)]} onpick={(k) => (hours = Number(k))} />
{/snippet}

{#snippet chart()}
  {#if remote}
    <p class="py-6 text-center text-m text-dida-text-faint">{t("history.remote")}</p>
  {:else if err}
    <p class="py-6 text-center text-m text-dida-danger">{err}</p>
  {:else if loading && !series}
    <p class="py-6 text-center text-m text-dida-text-faint">{t("common.loading")}</p>
  {:else if series}
    <TimeChart {series} height={150} {step} states={states ?? undefined} keys={stateKeys ?? undefined} />
  {:else}
    <p class="py-6 text-center text-m text-dida-text-faint">{t("history.noData")}</p>
  {/if}
{/snippet}

<div class="rounded-lg border border-dida-border bg-dida-panel p-3 shadow-xl">
  <div class="mb-2 flex items-center gap-1.5 pr-7">
    <h3 class="min-w-0 flex-1 truncate text-m font-semibold leading-tight">{name}{#if !rows.length}<span
        class="font-normal text-dida-text-muted"> · {capLabel(cap)}{#if readings.length > 1} · ⌀ {readings.length}{/if}</span>{/if}</h3>
    {#if ondetail && lead}
      <Button size="small" label={t("detail.title")} title={t("detail.title")} onclick={() => { ondetail(lead.entityId); }}>ⓘ</Button>
    {/if}
    {#if (!rows.length || row) && !remote}<div class="shrink-0">{@render ranges()}</div>{/if}
  </div>

  {#if rows.length}
    {#each rows as r (r.cap)}
      <Row plain name={capLabel(r.cap)} open={open === r.cap} ontoggle={(o) => (open = o ? r.cap : null)}>
        {#snippet value()}<span class="tabular-nums {r.tone ?? ''}">{r.value}</span>{/snippet}
        {@render chart()}
      </Row>
    {/each}
  {:else}
    {@render chart()}
  {/if}
</div>
