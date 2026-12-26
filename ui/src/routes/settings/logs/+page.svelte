<script lang="ts">
  // Settings → Data → Logs. Admin-only (guarded by the layout nav): the durable
  // copy of what every service printed. Until Phase D these went to stdout only,
  // where docker's json-file driver rotated them into oblivion — so "what did the
  // engine say at 03:14 last Tuesday" had no answer at all.
  import { onMount } from "svelte";
  import { Input, Select, Tag, type Option, type TagTone } from "#lib/kit/index.js";
  import LogTable from "#lib/LogTable.svelte";
  import { api, type AppLogLine } from "#lib/api.js";
  import { t } from "#lib/i18n/index.js";
  import { dateTime } from "#lib/dt.js";

  const LIMIT = 500;
  // At-or-above, which is what the API applies: asking for WARNING and not being
  // shown the ERROR beside it is never what was meant.
  const LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR"];
  const levelOptions: Option[] = LEVELS.map((l) => ({ value: l, label: l }));

  let services = $state<{ service: string; count: number }[]>([]);
  let service = $state("");
  let level = $state("");
  let q = $state("");
  let hours = $state(6);
  let expanded = $state<string | null>(null);
  const serviceOptions = $derived<Option[]>(
    services
      .map((s) => ({ value: s.service, label: s.service }))
      .sort((a, b) => a.label.localeCompare(b.label, "hr", { sensitivity: "base" })),
  );

  const query = async (): Promise<AppLogLine[]> =>
    (await api.appLogs({ service, level, q: q.trim(), hours, limit: LIMIT })).logs;

  const fmtTs = (ms: number) => dateTime(ms, true);

  const LEVEL_TONE: Record<string, TagTone> = {
    CRITICAL: "err",
    ERROR: "err",
    WARNING: "warn",
    INFO: "quiet",
    DEBUG: "quiet",
  };

  onMount(async () => {
    // Read the service list from the data, so a newly-enabled adapter appears in
    // the filter by itself rather than waiting for someone to hardcode it.
    try { services = (await api.appLogServices()).services; } catch { /* filter stays free-form */ }
  });
</script>

<LogTable help={t("logs.help")} empty={t("logs.empty")} limit={LIMIT} bind:hours {query}
          key={(r: AppLogLine, i) => `${r.ts}${r.service}${r.logger}${i}`}>
  {#snippet filters(load)}
    <div class="min-w-[14rem] flex-1">
      <Input wide placeholder={t("logs.filterText")} label={t("logs.filterText")}
             bind:value={q} onkeydown={(e) => { if (e.key === "Enter") load(); }} />
    </div>
    <Select bind:value={service} options={serviceOptions} none={t("logs.allServices")} label={t("logs.service")} onchange={load} />
    <Select bind:value={level} options={levelOptions} none={t("logs.allLevels")} label={t("logs.level")} onchange={load} />
  {/snippet}
  {#snippet head()}
    <th class="py-1.5 pr-3 font-normal">{t("cmdlog.time")}</th>
    <th class="py-1.5 pr-3 font-normal">{t("logs.level")}</th>
    <th class="py-1.5 pr-3 font-normal">{t("logs.service")}</th>
    <th class="py-1.5 font-normal">{t("logs.message")}</th>
  {/snippet}
  {#snippet row(r: AppLogLine, i)}
    {const key = $derived(`${r.ts}:${i}`)}
    <td class="whitespace-nowrap py-1.5 pr-3 tabular-nums text-dida-text-faint">{fmtTs(r.ts)}</td>
    <td class="py-1.5 pr-3">
      <Tag tone={LEVEL_TONE[r.level] ?? "quiet"}>{r.level}</Tag>
    </td>
    <td class="whitespace-nowrap py-1.5 pr-3 font-mono text-s" title={r.logger}>{r.service}</td>
    <td class="py-1.5 font-mono text-s">
      <!-- A traceback is the reason you came here, so it is one click
           away rather than truncated into uselessness. -->
      {#if r.exc}
        <button type="button" class="tap text-left hover:text-dida-accent"
          onclick={() => (expanded = expanded === key ? null : key)}>
          {r.message} <span class="text-dida-text-faint">{expanded === key ? "▾" : "▸"}</span>
        </button>
        {#if expanded === key}
          <pre class="mt-1 max-h-64 overflow-auto whitespace-pre-wrap rounded bg-dida-panel-2 p-2 text-xs text-dida-text-faint">{r.exc}</pre>
        {/if}
      {:else}
        {r.message}
      {/if}
      {#if r.entity_id}
        <span class="ml-1 text-xs text-dida-text-faint">· {r.entity_id}</span>
      {/if}
    </td>
  {/snippet}
</LogTable>
