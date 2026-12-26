<script lang="ts">
  import { onMount } from "svelte";
  import {
    Button, Card, Input, Notice, OpenForm, PageHead, Row, State, dialog, toasts,
    type MenuItem, type Option,
  } from "#lib/kit/index.js";
  import { api, type AdapterCfg, type AdapterField, type DiscoveredDevice, type RuntimeState } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { devices } from "#lib/store.svelte.js";
  import { groupDevices } from "#lib/devices.js";
  import CloudflareRoutes from "#lib/CloudflareRoutes.svelte";
  import { t } from "#lib/i18n/index.js";
  import { tr } from "#lib/translations.svelte.js";
  import { auth } from "#lib/auth.svelte.js";
  import AdapterDevice from "./AdapterDevice.svelte";
  import AdapterFields from "./AdapterFields.svelte";
  import AndroidTvPanel from "./AndroidTvPanel.svelte";
  import AnnouncePanel from "./AnnouncePanel.svelte";
  import ContactsPanel from "./ContactsPanel.svelte";
  import EsphomeNodes from "./EsphomeNodes.svelte";
  import HomekitPairing from "./HomekitPairing.svelte";
  import Locations from "./Locations.svelte";
  import TuyaPanel from "./TuyaPanel.svelte";
  import ZigbeeBridge from "./ZigbeeBridge.svelte";
  import { adapterDevices, adapterName, countOf, counted } from "./adapterDevices.js";

  let cfgs = $state<AdapterCfg[]>([]);
  let form = $state<Record<string, Record<string, string>>>({});
  let saved = $state<Record<string, Record<string, string>>>({});
  let names = $state<Record<string, string>>({});
  let loadErr = $state<string | null>(null);

  // A person is not a device, and a device is the unit the Devices page shows,
  // not each of its entities (one ESPHome node alone exposes a dozen).
  const isPerson = (d: (typeof devices.list)[number]) => d.capabilities.includes("location");
  const totalPeople = $derived(devices.list.filter(isPerson).length);
  const totalDevices = $derived(groupDevices(devices.list.filter((d) => !isPerson(d))).length);
  const totalAdapters = $derived(new Set(devices.list.map((d) => d.adapter)).size);

  // Fields with a form of their own elsewhere in the card: a list edited record
  // by record, Tuya's device blob (filled by the cloud pull), the Android TV
  // apps (pulled off the box), and the contacts fields of the source not chosen.
  function settingsOf(c: AdapterCfg): AdapterField[] {
    return c.fields.filter((f) =>
      f.type !== "records"
      && !(c.adapter === "tuya" && f.key === "config")
      && !(c.adapter === "androidtv" && f.key === "apps")
      && !(c.adapter === "contacts" && f.group && f.group.toLowerCase() !== (form.contacts?.source || "google")));
  }
  const recordsOf = (c: AdapterCfg) => c.fields.find((f) => f.type === "records");

  async function load() {
    try {
      cfgs = await api.listAdapters();
      const f: Record<string, Record<string, string>> = {};
      for (const c of cfgs) {
        const values: Record<string, string> = {};
        for (const fld of c.fields) if (fld.type !== "records") values[fld.key] = fld.secret ? "" : fld.value;
        f[c.adapter] = values;
      }
      form = f;
      saved = structuredClone(f);
      names = Object.fromEntries(cfgs.map((c) => [c.adapter, c.label]));
      loadErr = null;
    } catch (e) {
      loadErr = errMsg(e);
    }
  }
  const dirty = (c: AdapterCfg) => settingsOf(c).some((f) => form[c.adapter]?.[f.key] !== saved[c.adapter]?.[f.key]);
  async function save(c: AdapterCfg): Promise<boolean> {
    try {
      const values = form[c.adapter] ?? {};
      await api.updateAdapterConfig(c.adapter, Object.fromEntries(settingsOf(c).flatMap((f): [string, string][] => {
        const v = values[f.key];
        return v === undefined ? [] : [[f.key, v]];
      })));
      await load();
      if (c.adapter === "smartthings") void loadSt();
      // the adapter reconnects on its own poll; catch where it lands
      setTimeout(() => void refreshStatuses(), 2500);
      setTimeout(() => void refreshStatuses(), 7000);
      return true;
    } catch (e) {
      toasts.error(errMsg(e));
      return false;
    }
  }
  // States and records only, never the drafts: safe while a form is open.
  async function refreshStatuses() {
    try {
      const fresh = new Map((await api.listAdapters()).map((c) => [c.adapter, c]));
      cfgs = cfgs.map((c) => {
        const n = fresh.get(c.adapter);
        return { ...c, status: n?.status ?? null, fields: c.fields.map((f) => (f.type === "records" ? (n?.fields.find((x) => x.key === f.key) ?? f) : f)) };
      });
    } catch { /* the next tick tries again */ }
  }

  let expandedKey = $state<string | null>(null);
  $effect(() => {
    if (expandedKey === null) return;
    const id = setInterval(() => void refreshStatuses(), 8000);
    return () => { clearInterval(id); };
  });
  const toggle = (key: string) => (open: boolean) => (expandedKey = open ? key : null);

  // --- one sweep across every adapter that can look for its devices ---
  let found = $state<Record<string, DiscoveredDevice[]>>({});
  let failed = $state<Record<string, string>>({});
  let scanning = $state<string | null>(null);
  let scanned = $state(false);
  const foundCount = $derived(Object.values(found).reduce((n, a) => n + a.length, 0));
  async function scanAll() {
    scanning = "*";
    try {
      const r = await api.discoverAll();
      found = r.found;
      failed = r.failed;
      scanned = true;
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      scanning = null;
    }
  }
  async function rescan(adapter: string) {
    scanning = adapter;
    expandedKey = adapter;
    try {
      const r = await api.discoverAdapter(adapter);
      found = { ...found, [adapter]: r.error ? [] : (r.devices ?? []) };
      if (r.error) toasts.error(r.error);
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      scanning = null;
    }
  }
  let adding = $state<string | null>(null);
  async function add(adapter: string, d: DiscoveredDevice) {
    adding = adapter + d.label;
    try {
      // appended on the server, so adds in a row never overwrite each other
      await api.applyDiscovered(adapter, d);
      found = { ...found, [adapter]: (found[adapter] ?? []).filter((x) => x !== d) };
      if (adapter === "esphome") await refreshStatuses();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      adding = null;
    }
  }
  async function addAll(adapter: string) {
    for (const d of [...(found[adapter] ?? [])]) await add(adapter, d);
  }

  // --- SmartThings: an OAuth link to the account, and the home it reads ---
  let st = $state<{ configured: boolean; connected: boolean } | null>(null);
  let stLocations = $state<{ id: string; name: string }[]>([]);
  let stBusy = $state(false);
  const ST_GUIDE = "https://github.com/Bacinac/dida/blob/main/adapters/smartthings/README.md";
  async function loadSt() {
    try {
      st = await api.smartthingsStatus();
      stLocations = st.connected ? (await api.smartthingsLocations()).locations : [];
    } catch {
      st = null;
    }
  }
  async function stConnect() {
    stBusy = true;
    try {
      window.location.href = (await api.smartthingsLogin()).url;
    } catch (e) {
      toasts.error(errMsg(e));
      stBusy = false;
    }
  }
  async function stDisconnect() {
    if (!(await dialog.confirm({ title: t("smartthings.disconnect"), message: t("smartthings.disconnectConfirm"), danger: true }))) return;
    stBusy = true;
    try {
      await api.smartthingsDisconnect();
      await loadSt();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      stBusy = false;
    }
  }

  // What a field picks from when the schema names no options: an entity field
  // the adapter's own exposed devices (narrowed to the capability it needs),
  // SmartThings' location the account's homes.
  const byLabel = (a: Option, b: Option) => a.label.localeCompare(b.label, "hr", { sensitivity: "base" });
  function choicesOf(c: AdapterCfg): Record<string, { options: Option[]; none: string }> {
    const out: Record<string, { options: Option[]; none: string }> = {};
    for (const f of c.fields) {
      if (f.type === "entity") {
        out[f.key] = {
          none: t("adapters.entityNone"),
          options: adapterDevices(c.adapter)
            .filter((g) => g.fields.some((x) => x.exposed) && (!f.entity_cap || g.fields.some((x) => x.capabilities.includes(f.entity_cap))))
            .map((g) => ({ value: g.key, label: g.name })).sort(byLabel),
        };
      } else if (c.adapter === "smartthings" && f.key === "location") {
        out[f.key] = { none: t("smartthings.allLocations"), options: stLocations.map((l) => ({ value: l.id, label: l.name })).sort(byLabel) };
      }
    }
    return out;
  }

  // --- what this installation runs: an adapter is a compose profile ---
  let runtime = $state<RuntimeState | null>(null);
  let switching = $state<string | null>(null);
  async function loadRuntime() {
    try { runtime = await api.adapterRuntime(); } catch { runtime = null; }
  }
  const profileOf = (name: string) => runtime?.profiles[name] ?? null;
  const zigbee = $derived(profileOf("zigbee"));
  // No profile is always on (astro, notify, announce and the core services).
  const isOff = (name: string) => profileOf(name)?.enabled === false;
  async function run(profile: string, enabled: boolean) {
    switching = profile;
    try {
      await api.setAdapterRuntime(profile, enabled);
      // the containers come up in the background: wait for the runner to idle
      for (let i = 0; i < 20; i++) {
        await new Promise((r) => setTimeout(r, 1500));
        await loadRuntime();
        if (!runtime?.applying) break;
      }
      await load();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      switching = null;
    }
  }

  async function rename(adapter: string): Promise<boolean> {
    try {
      const label = (names[adapter] ?? "").trim();
      await api.setAdapterName(adapter, label);
      cfgs = cfgs.map((c) => (c.adapter === adapter ? { ...c, label } : c));
      return true;
    } catch (e) {
      toasts.error(errMsg(e));
      return false;
    }
  }

  onMount(() => {
    void load();
    void loadRuntime();
    void loadSt();
    // the OAuth callbacks come back here with ?<adapter>=connected|error
    const q = new URLSearchParams(window.location.search);
    const words = {
      smartthings: { ok: t("smartthings.connected"), err: t("smartthings.errConnect") },
      contacts: { ok: t("contacts.connected"), err: t("contacts.errConnect") },
    };
    for (const adapter of ["smartthings", "contacts"] as const) {
      const r = q.get(adapter);
      if (!r) continue;
      const reason = q.get("reason");
      if (r === "connected") toasts.success(words[adapter].ok);
      // "offline" is Google returning no refresh token: an hour-long grant
      else if (adapter === "contacts" && reason === "offline") toasts.error(t("contacts.errOffline"));
      else toasts.error(`${words[adapter].err}${reason ? ` (${reason})` : ""}`);
      expandedKey = adapter;
      history.replaceState(null, "", window.location.pathname);
      if (adapter === "smartthings") setTimeout(() => void loadSt(), 1500);
    }
  });

  // --- grouped by kind; an adapter switched off stays in its group ---
  const svcLabel = (name: string): string =>
    name === "zigbee" ? t("runtime.svc.zigbee")
      : name === "esphome-dashboard" ? t("runtime.svc.esphomeDashboard")
        : name === "matter" ? t("runtime.svc.matter")
          : name === "cloudflare-tunnel" ? t("runtime.svc.cloudflareTunnel")
            : adapterName(name);
  let query = $state("");
  const fq = $derived(query.trim().toLowerCase());
  const nameOf = (c: AdapterCfg) => adapterName(c.adapter, c.label);
  const matches = (label: string, id: string) => !fq || label.toLowerCase().includes(fq) || id.toLowerCase().includes(fq);
  const sorted = (cs: AdapterCfg[]) => [...cs].sort((a, b) => nameOf(a).localeCompare(nameOf(b), "hr", { sensitivity: "base" }));
  const groups = $derived([
    { key: "devices", title: t("adapters.devicesTitle"), cfgs: sorted(cfgs.filter((c) => c.category !== "account")) },
    { key: "accounts", title: t("adapters.accountsTitle"), cfgs: sorted(cfgs.filter((c) => c.category === "account")) },
  ].map((g) => ({ ...g, cfgs: g.cfgs.filter((c) => matches(nameOf(c), c.adapter)) })));
  // Profiles that are not adapters but are switched the same way. The z2m
  // container is Zigbee: it lives in the Zigbee / MQTT card.
  const serviceNames = $derived(
    Object.keys(runtime?.profiles ?? {}).filter((name) => name !== "zigbee" && !cfgs.some((c) => c.adapter === name)),
  );
  const services = $derived(
    serviceNames.filter((name) => matches(svcLabel(name), name))
      .sort((a, b) => svcLabel(a).localeCompare(svcLabel(b), "hr", { sensitivity: "base" }))
      .flatMap((name) => {
        const p = profileOf(name);
        return p ? [[name, p] as const] : [];
      }),
  );
  const total = $derived(cfgs.length + serviceNames.length);
  const visible = $derived(groups.reduce((n, g) => n + g.cfgs.length, 0) + services.length);

  function menuOf(c: AdapterCfg): MenuItem[] {
    const m: MenuItem[] = [];
    if (c.discoverable) m.push({ label: t("adapters.rescan"), disabled: scanning !== null, onpick: () => void rescan(c.adapter) });
    if (profileOf(c.adapter)) m.push({ label: t("runtime.stop"), danger: true, disabled: switching !== null, onpick: () => void run(c.adapter, false) });
    return m;
  }
  const svcMenu = (name: string, enabled: boolean): MenuItem[] =>
    enabled ? [{ label: t("runtime.stop"), danger: true, disabled: switching !== null, onpick: () => void run(name, false) }] : [];
  // Adapters whose devices are drawn by their own panel, with what only they add.
  const OWN_ROWS = new Set(["announce", "tuya"]);
  let openDevice = $state<string | null>(null);
</script>

<PageHead
  sticky={false}
  facts={[
    { text: counted("device", totalDevices) },
    ...(totalPeople ? [{ text: counted("person", totalPeople) }] : []),
    { text: counted("adapter", totalAdapters) },
  ]}
/>

{#if loadErr}
  <Notice tone="err">{loadErr}</Notice>
{/if}

{#snippet adapterState(c: AdapterCfg)}
  {#if isOff(c.adapter)}
    <State is="off">{t("runtime.off")}</State>
  {:else if c.status?.state === "connecting"}
    <State is="attention">{t("adapters.connecting")}</State>
  {:else if c.status?.state === "error"}
    <State is="fault">{tr(c.status.detail) || t("adapters.connError")}</State>
  {/if}
{/snippet}

{#snippet adapterInside(c: AdapterCfg)}
  {const own = $derived(adapterDevices(c.adapter))}
  {const settings = $derived(settingsOf(c))}
  {const records = $derived(recordsOf(c))}
  <div class="flex flex-wrap items-center gap-x-3 gap-y-2 text-s text-dida-text-faint">
    <span class="font-mono">{c.adapter}</span>
    {#if own.length}<span>{countOf(c.adapter, own.length)}</span>{/if}
    <OpenForm label={t("common.rename")} size="small" dirty={(names[c.adapter] ?? "").trim() !== c.label}
      onsave={() => rename(c.adapter)} oncancel={() => (names[c.adapter] = c.label)}>
      <Input id="adapter-name-{c.adapter}" bind:value={names[c.adapter]} placeholder={adapterName(c.adapter)} />
    </OpenForm>
    {#if settings.length}
      <OpenForm label={t("adapters.settings")} size="small" dirty={dirty(c)} onsave={() => save(c)}
        oncancel={() => (form[c.adapter] = { ...saved[c.adapter] })}>
        <div class="@container w-full">
          <AdapterFields adapter={c.adapter} fields={settings} bind:values={() => form[c.adapter] ?? {}, (v) => (form[c.adapter] = v)} choices={choicesOf(c)} />
        </div>
      </OpenForm>
    {/if}
    {#if c.adapter === "smartthings"}
      {#if st?.connected}
        <State is="active">{t("smartthings.connected")}</State>
        <Button tone="danger" size="small" onclick={stDisconnect} disabled={stBusy}>{t("smartthings.disconnect")}</Button>
      {:else}
        <Button size="small" onclick={stConnect} disabled={stBusy || !st?.configured}
          title={st?.configured ? "" : t("smartthings.fillFirst")}>{t("smartthings.connect")}</Button>
        <a href={ST_GUIDE} target="_blank" rel="noopener noreferrer" class="text-dida-accent hover:underline">{t("smartthings.setupGuide")}</a>
      {/if}
    {/if}
  </div>
  {#if found[c.adapter]?.length}
    {const pending = $derived(found[c.adapter] ?? [])}
    <div class="flex flex-col">
      <div class="flex items-center justify-between gap-2">
        <State is="active">{t("discover.pending")}</State>
        {#if pending.length > 1}
          <Button tone="primary" size="small" onclick={() => addAll(c.adapter)} disabled={adding !== null}>{t("discover.addAll")}</Button>
        {/if}
      </div>
      {#each pending as d (d.label)}
        <Row name={d.label}>
          {#snippet value()}
            <Button tone="primary" size="small" onclick={() => add(c.adapter, d)} disabled={adding === c.adapter + d.label}>{t("discover.add")}</Button>
          {/snippet}
        </Row>
      {/each}
    </div>
  {/if}
  {#if c.adapter === "contacts"}<ContactsPanel />{/if}
  {#if c.adapter === "announce"}<AnnouncePanel />{/if}
  {#if c.adapter === "tuya"}<TuyaPanel />{/if}
  {#if c.adapter === "homekit"}<HomekitPairing />{/if}
  {#if c.adapter === "androidtv"}<AndroidTvPanel apps={c.fields.find((f) => f.key === "apps")?.value ?? ""} onsaved={load} />{/if}
  {#if c.adapter === "mqtt" && zigbee}
    <ZigbeeBridge profile={zigbee} busy={switching !== null} onrun={(on) => run("zigbee", on)} />
  {/if}
  {#if records && c.adapter === "esphome"}
    <EsphomeNodes field={records} onchange={refreshStatuses} />
  {:else if records}
    <Locations adapter={c.adapter} field={records} onchange={refreshStatuses} />
  {:else if !OWN_ROWS.has(c.adapter)}
    <div class="flex flex-col">
      {#each own as g (g.key)}
        <AdapterDevice adapter={c.adapter} group={g} open={openDevice === g.key} ontoggle={(o) => (openDevice = o ? g.key : null)} />
      {/each}
    </div>
  {/if}
{/snippet}

{#snippet adapterRow(c: AdapterCfg)}
  {#if isOff(c.adapter)}
    <Row name={nameOf(c)}>
      {#snippet state()}{@render adapterState(c)}{/snippet}
      {#snippet value()}
        <Button size="small" onclick={() => run(c.adapter, true)} disabled={switching !== null}
        >{switching === c.adapter ? t("runtime.starting") : t("runtime.start")}</Button>
      {/snippet}
    </Row>
  {:else}
    <Row name={nameOf(c)} menu={menuOf(c)} open={expandedKey === c.adapter} ontoggle={toggle(c.adapter)}>
      {#snippet state()}{@render adapterState(c)}{/snippet}
      {@render adapterInside(c)}
    </Row>
  {/if}
{/snippet}

{#snippet serviceState(p: { enabled: boolean; running: number; total: number })}
  {#if !p.enabled}
    <State is="off">{t("runtime.off")}</State>
  {:else if p.running < p.total}
    <State is="attention">{p.running}/{p.total}</State>
  {/if}
{/snippet}

{#snippet serviceStart(name: string, enabled: boolean)}
  {#if !enabled}
    <Button size="small" onclick={() => run(name, true)} disabled={switching !== null}
    >{switching === name ? t("runtime.starting") : t("runtime.start")}</Button>
  {/if}
{/snippet}

{#if auth.isAdmin}
  <div class="mb-4 mt-6 flex flex-col gap-4">
    <div class="flex flex-wrap items-center gap-2">
      <Input id="adapters-filter" type="search" bind:value={query} placeholder={t("adapters.filter")} wide />
      {#if fq}<span class="text-m text-dida-text-faint">{visible} / {total}</span>{/if}
    </div>

    <Card title={t("discover.findTitle")}>
      {#snippet actions()}
        <Button tone={scanned ? "quiet" : "primary"} size="small" onclick={scanAll} disabled={scanning !== null}
        >{scanning === "*" ? t("discover.scanning") : scanned ? t("discover.rescan") : t("discover.scan")}</Button>
      {/snippet}
      {#if scanned && scanning === null}
        <p class="text-s text-dida-text-muted">{foundCount ? `${t("discover.found")}: ${foundCount}` : t("discover.noneAll")}</p>
        {#each Object.entries(failed) as [adapter, reason] (adapter)}
          <State is="fault">{t("discover.failed", { name: adapterName(adapter) })}: {reason}</State>
        {/each}
      {/if}
    </Card>

    {#each groups as g (g.key)}
      {#if g.cfgs.length}
        <Card title={g.title}>
          <div class="flex flex-col">
            {#each g.cfgs as c (c.adapter)}{@render adapterRow(c)}{/each}
          </div>
        </Card>
      {/if}
    {/each}

    {#if services.length}
      <Card title={t("adapters.servicesTitle")}>
        <div class="flex flex-col">
          {#each services as [name, p] (name)}
            {#if p.enabled && name === "cloudflare-tunnel"}
              <Row name={svcLabel(name)} menu={svcMenu(name, p.enabled)} open={expandedKey === name} ontoggle={toggle(name)}>
                {#snippet state()}{@render serviceState(p)}{/snippet}
                <CloudflareRoutes />
              </Row>
            {:else}
              <Row name={svcLabel(name)} menu={svcMenu(name, p.enabled)}>
                {#snippet state()}{@render serviceState(p)}{/snippet}
                {#snippet value()}{@render serviceStart(name, p.enabled)}{/snippet}
              </Row>
            {/if}
          {/each}
        </div>
      </Card>
    {/if}

    {#if fq && !visible}
      <p class="py-6 text-center text-m text-dida-text-faint">{t("adapters.filterNone")}</p>
    {/if}
  </div>
{/if}
