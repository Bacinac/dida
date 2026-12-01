<script lang="ts">
  // Settings → Data → Logs. Admin-only (guarded by the layout nav): the durable
  // copy of what every service printed. Until Phase D these went to stdout only,
  // where docker's json-file driver rotated them into oblivion — so "what did the
  // engine say at 03:14 last Tuesday" had no answer at all.
  import { onMount } from "svelte";
  import { Button, Card, Tag, type TagTone } from "#lib/kit/index.js";
  import { api, type AppLogLine } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { dateTime } from "#lib/dt.js";

  const LIMIT = 500;
  const WINDOWS = [
    { hours: 1, key: "cmdlog.h1" as const },
    { hours: 6, key: "cmdlog.h6" as const },
    { hours: 24, key: "cmdlog.h24" as const },
    { hours: 72, key: "cmdlog.h72" as const },
    { hours: 168, key: "cmdlog.h168" as const },
  ];
  // At-or-above, which is what the API applies: asking for WARNING and not being
  // shown the ERROR beside it is never what was meant.
  const LEVELS = ["", "DEBUG", "INFO", "WARNING", "ERROR"];

  let rows = $state<AppLogLine[]>([]);
  let services = $state<{ service: string; count: number }[]>([]);
  let service = $state("");
  let level = $state("");
  let q = $state("");
  let hours = $state(6);
  let loading = $state(false);
  let err = $state<string | null>(null);
  let expanded = $state<string | null>(null);

  async function load() {
    loading = true;
    err = null;
    try {
      rows = (await api.appLogs({ service, level, q: q.trim(), hours, limit: LIMIT })).logs;
    } catch (e) {
      err = errMsg(e);
    } finally {
      loading = false;
    }
  }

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
    await load();
  });
</script>

<p class="mb-3 text-m text-dida-text-faint">{t("logs.help")}</p>

<Card>
  <div class="mb-3 flex flex-wrap items-end gap-2">
    <input class="w-full min-w-[14rem] flex-1" placeholder={t("logs.filterText")}
           bind:value={q} onkeydown={(e) => e.key === "Enter" && load()} />
    <select class="w-44" bind:value={service} onchange={load}>
      <option value="">{t("logs.allServices")}</option>
      {#each services as s (s.service)}<option value={s.service}>{s.service}</option>{/each}
    </select>
    <select class="w-32" bind:value={level} onchange={load}>
      {#each LEVELS as l (l)}<option value={l}>{l || t("logs.allLevels")}</option>{/each}
    </select>
    <label class="flex items-center gap-1.5 text-m text-dida-text-faint">
      {t("cmdlog.window")}
      <select class="w-full" bind:value={hours} onchange={load}>
        {#each WINDOWS as w (w.hours)}<option value={w.hours}>{t(w.key)}</option>{/each}
      </select>
    </label>
    <Button disabled={loading} onclick={load}>{t("cmdlog.refresh")}</Button>
  </div>

  {#if err}
    <p class="text-m text-dida-danger">{err}</p>
  {:else if !rows.length && !loading}
    <p class="text-m text-dida-text-faint">{t("logs.empty")}</p>
  {:else}
    <div class="overflow-x-auto">
      <table class="w-full text-m">
        <thead>
          <tr class="border-b border-dida-border text-left text-s text-dida-text-faint">
            <th class="py-1.5 pr-3 font-normal">{t("cmdlog.time")}</th>
            <th class="py-1.5 pr-3 font-normal">{t("logs.level")}</th>
            <th class="py-1.5 pr-3 font-normal">{t("logs.service")}</th>
            <th class="py-1.5 font-normal">{t("logs.message")}</th>
          </tr>
        </thead>
        <tbody>
          {#each rows as r, i (r.ts + r.service + r.logger + i)}
            {@const key = `${r.ts}:${i}`}
            <tr class="border-b border-dida-border/40 align-top">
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
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
    {#if rows.length >= LIMIT}
      <p class="mt-2 text-s text-dida-text-faint">{t("cmdlog.truncated", { n: LIMIT })}</p>
    {/if}
  {/if}
</Card>
