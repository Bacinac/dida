<script lang="ts">
  // Settings → Data → Commands. Admin-only (guarded by the layout nav): the
  // command audit trail — who told which entity to do what (user / automation /
  // assistant / Matter). States say what happened; this says who asked for it.
  import { Input, Tag } from "#lib/kit/index.js";
  import LogTable from "#lib/LogTable.svelte";
  import { api, type CommandLogEntry } from "#lib/api.js";
  import { t } from "#lib/i18n/index.js";
  import { dateTime } from "#lib/dt.js";

  const LIMIT = 500;

  let entityId = $state("");
  let source = $state("");
  let hours = $state(24);

  const query = async (): Promise<CommandLogEntry[]> =>
    (await api.commandHistory({
      entityId: entityId.trim() || undefined,
      source: source.trim() || undefined,
      hours,
      limit: LIMIT,
    })).commands;

  const fmtTs = (ms: number) => dateTime(ms, true);

  // "user:alex" → chip-friendly [kind, rest]; keeps raw source visible in title.
  const srcKind = (s: string) => (s.includes(":") ? s.slice(0, s.indexOf(":")) : s);
  const srcRest = (s: string) => (s.includes(":") ? s.slice(s.indexOf(":") + 1) : "");
  const SOURCE_KINDS = new Set(["user", "automation", "assistant", "matter", "heating"]);
</script>

<LogTable help={t("cmdlog.help")} empty={t("cmdlog.empty")} limit={LIMIT} bind:hours {query}
          key={(r: CommandLogEntry) => `${r.ts}${r.entity_id}${r.command}${r.source}`}>
  {#snippet filters(load)}
    <div class="min-w-[14rem] flex-1">
      <Input wide placeholder={t("cmdlog.filterEntity")} label={t("cmdlog.filterEntity")}
             bind:value={entityId} onkeydown={(e) => { if (e.key === "Enter") load(); }} />
    </div>
    <Input chars={16} placeholder={t("cmdlog.filterSource")} label={t("cmdlog.filterSource")}
           bind:value={source} onkeydown={(e) => { if (e.key === "Enter") load(); }} />
  {/snippet}
  {#snippet head()}
    <th class="py-1.5 pr-3 font-normal">{t("cmdlog.time")}</th>
    <th class="py-1.5 pr-3 font-normal">{t("cmdlog.source")}</th>
    <th class="py-1.5 pr-3 font-normal">{t("cmdlog.entity")}</th>
    <th class="py-1.5 pr-3 font-normal">{t("cmdlog.commandCol")}</th>
    <th class="py-1.5 font-normal">{t("cmdlog.args")}</th>
  {/snippet}
  {#snippet row(r: CommandLogEntry)}
    <td class="whitespace-nowrap py-1.5 pr-3 tabular-nums text-dida-text-faint">{fmtTs(r.ts)}</td>
    <td class="py-1.5 pr-3">
      <Tag tone="quiet" kind={SOURCE_KINDS.has(srcKind(r.source)) ? srcKind(r.source) : undefined} title={r.source}>
        {srcKind(r.source)}{#if srcRest(r.source)}<span class="text-dida-text opacity-80">{srcRest(r.source)}</span>{/if}
      </Tag>
    </td>
    <td class="py-1.5 pr-3 font-mono text-s">{r.entity_id}</td>
    <td class="whitespace-nowrap py-1.5 pr-3 font-mono text-s">{r.capability} / {r.command}</td>
    <td class="max-w-[18rem] truncate py-1.5 font-mono text-s text-dida-text-faint" title={r.args}>{r.args}</td>
  {/snippet}
</LogTable>
