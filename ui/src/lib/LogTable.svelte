<script lang="ts" generics="T">
  import { onMount, type Snippet } from "svelte";
  import { Button, Card, Select, type Option } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";

  const WINDOWS = [
    { hours: 1, key: "cmdlog.h1" as const },
    { hours: 6, key: "cmdlog.h6" as const },
    { hours: 24, key: "cmdlog.h24" as const },
    { hours: 72, key: "cmdlog.h72" as const },
    { hours: 168, key: "cmdlog.h168" as const },
  ];

  const windowOptions = $derived<Option[]>(WINDOWS.map((w) => ({ value: String(w.hours), label: t(w.key) })));

  let {
    help,
    empty,
    limit,
    hours = $bindable(),
    query,
    key,
    filters,
    head,
    row,
  }: {
    help: string;
    empty: string;
    limit: number;
    hours: number;
    query: () => Promise<T[]>;
    key: (r: T, i: number) => string;
    filters: Snippet<[() => void]>;
    head: Snippet;
    row: Snippet<[T, number]>;
  } = $props();

  let rows = $state<T[]>([]);
  let loading = $state(false);
  let err = $state<string | null>(null);

  async function load() {
    loading = true;
    err = null;
    try {
      rows = await query();
    } catch (e) {
      err = errMsg(e);
    } finally {
      loading = false;
    }
  }

  onMount(load);
</script>

<p class="mb-3 text-m text-dida-text-faint">{help}</p>

<Card>
  <div class="mb-3 flex flex-wrap items-end gap-2">
    {@render filters(() => void load())}
    <label class="flex items-center gap-1.5 text-m text-dida-text-faint">
      {t("cmdlog.window")}
      <Select
        value={String(hours)}
        options={windowOptions}
        onchange={(v) => {
          hours = Number(v);
          void load();
        }}
      />
    </label>
    <Button disabled={loading} onclick={load}>{t("cmdlog.refresh")}</Button>
  </div>

  {#if err}
    <p class="text-m text-dida-danger">{err}</p>
  {:else if !rows.length && !loading}
    <p class="text-m text-dida-text-faint">{empty}</p>
  {:else}
    <div class="overflow-x-auto">
      <table class="w-full text-m">
        <thead>
          <tr class="border-b border-dida-border text-left text-s text-dida-text-faint">
            {@render head()}
          </tr>
        </thead>
        <tbody>
          {#each rows as r, i (key(r, i))}
            <tr class="border-b border-dida-border/40 align-top">
              {@render row(r, i)}
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
    {#if rows.length >= limit}
      <p class="mt-2 text-s text-dida-text-faint">{t("cmdlog.truncated", { n: limit })}</p>
    {/if}
  {/if}
</Card>
