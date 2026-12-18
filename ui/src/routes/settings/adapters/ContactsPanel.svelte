<script lang="ts">
  // The household address book. DIDA is its one reader; who is announced on a
  // birthday is chosen here, person by person, since the book holds everyone
  // and the kitchen speaker is for the household.
  import { onMount } from "svelte";
  import { Button, Input, Pairs, Row, State, Toggle, dialog, toasts } from "#lib/kit/index.js";
  import { api } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { dateTime } from "#lib/dt.js";
  import { t } from "#lib/i18n/index.js";

  let status = $state<Awaited<ReturnType<typeof api.contactsStatus>> | null>(null);
  let people = $state<Awaited<ReturnType<typeof api.contactsPeople>>>([]);
  let filter = $state("");
  let busy = $state(false);
  let file = $state<HTMLInputElement>();

  // Accent- and case-blind like the server's match: "Boskovic" finds "Bošković".
  const flat = (s: string) =>
    s.normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/[đĐ]/g, "d").toLowerCase();
  const shown = $derived(people.filter((p) => !filter.trim() || flat(p.name).includes(flat(filter))));
  const own = $derived(status?.source !== "ponistra");

  export async function load() {
    try {
      status = await api.contactsStatus();
      people = await api.contactsPeople();
    } catch {
      status = null;
    }
  }
  onMount(load);

  async function connect() {
    busy = true;
    try {
      window.location.href = (await api.contactsLogin()).url;
    } catch (e) {
      toasts.error(errMsg(e));
      busy = false;
    }
  }
  async function disconnect() {
    if (!(await dialog.confirm({ title: t("contacts.disconnect"), message: t("contacts.disconnectConfirm"), danger: true }))) return;
    busy = true;
    try {
      await api.contactsDisconnect();
      await load();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }
  async function announce(p: { id: number; announce: boolean }) {
    try {
      await api.contactsSetAnnounce(p.id, !p.announce);
      await load();
    } catch (e) {
      toasts.error(errMsg(e));
    }
  }
  async function upload(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const f = input.files?.[0];
    input.value = "";
    if (!f) return;
    busy = true;
    try {
      const r = await api.contactsImport(await f.text());
      toasts.success(t("contacts.imported", { added: r.added, updated: r.updated }));
      await load();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }
  const sync = $derived(status?.last_sync);
</script>

<div class="flex flex-wrap items-center gap-2">
  {#if own}
    {#if status?.connected}
      <State is="active">{t("contacts.connected")}</State>
      <Button tone="danger" size="small" onclick={disconnect} disabled={busy}>{t("contacts.disconnect")}</Button>
    {:else}
      <Button size="small" onclick={connect} disabled={busy || !status?.configured}
        title={status?.configured ? "" : t("contacts.fillFirst")}>{t("contacts.connect")}</Button>
    {/if}
  {/if}
  <Button size="small" onclick={() => file?.click()} disabled={busy}>{t("contacts.import")}</Button>
  <input bind:this={file} type="file" accept=".vcf,.csv,text/vcard,text/csv" class="hidden" onchange={upload} />
</div>
{#if own && !status?.connected}
  <Pairs pairs={[{ label: t("contacts.redirectUri"), value: status?.redirect_uri || "—" }]} />
{/if}
{#if sync}
  <Pairs pairs={[
    { label: t("contacts.syncAt"), value: sync.at ? dateTime(sync.at) : "—" },
    { label: t("contacts.syncRead"), value: sync.read },
    { label: t("contacts.syncAdded"), value: sync.added },
    { label: t("contacts.syncUpdated"), value: sync.updated },
    { label: t("contacts.syncRemoved"), value: sync.removed },
  ]} />
  {#if sync.kept?.length}
    <State is="attention">{t("contacts.kept", { count: sync.kept.length })} {sync.kept.join(", ")}</State>
  {/if}
  {#if sync.no_year?.length}
    <State is="attention">{t("contacts.noYear", { count: sync.no_year.length })} {sync.no_year.slice(0, 8).map((p) => p.name).join(", ")}</State>
  {/if}
{/if}
<div class="flex flex-wrap items-center gap-2">
  <Input id="contacts-filter" type="search" bind:value={filter} placeholder={t("contacts.search")} />
  <span class="text-s text-dida-text-faint">{t("contacts.counts", { people: status?.people ?? 0, announced: status?.announced ?? 0 })}</span>
</div>
{#if shown.length}
  <div class="flex max-h-96 flex-col overflow-y-auto">
    {#each shown as p (p.id)}
      <Row name={p.name}>
        {#snippet value()}
          <span class="font-mono text-s text-dida-text-faint">{p.born_on}</span>
          <Toggle size="small" checked={p.announce} label={t("contacts.announce")} title={t("contacts.announce")} onclick={() => announce(p)} />
        {/snippet}
      </Row>
    {/each}
  </div>
{:else}
  <p class="text-s text-dida-text-faint">{t("contacts.empty")}</p>
{/if}
