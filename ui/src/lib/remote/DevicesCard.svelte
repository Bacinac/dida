<script lang="ts">
  // The devices the hub drives by IR or Bluetooth and the commands it holds for each.
  // Trying a command sends it at once; a learned one waits for Send like any draft.
  import { api } from "#lib/api.js";
  import { Button, Card, Input, Notice, OpenForm, Pairs, Row, Select, State, formatNumber, toasts, type Option, type Pair } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import type { HubPage } from "./hub.svelte.js";
  import { commandNames } from "./keys.js";
  import type { HubDevice } from "./renderer.js";

  const NAME = /^[A-Za-z0-9 _+.-]+$/;
  const WAITS = [5, 10, 20, 30];
  // As harmony_hub._NOT_IR: a device imported from stock firmware keeps its own type.
  const NOT_IR = new Set(["BT", "HTTP", "TCP", "Combined"]);

  let { hub }: { hub: HubPage } = $props();

  let open = $state<string | null>(null);
  let trying = $state<string | null>(null);
  let learning = $state<string | null>(null);
  let learnName = $state("");
  let wait = $state("10");

  const devices = $derived([...hub.devices].sort((a, b) => a.name.localeCompare(b.name, "hr", { sensitivity: "base" })));
  const nameOk = $derived(NAME.test(learnName.trim()));
  const waits: Option[] = WAITS.map((s) => ({ value: String(s), label: t("remote.scr.seconds", { n: formatNumber(s) }) }));

  const facts = (d: HubDevice): Pair[] => [
    ...(d.manufacturer || d.model ? [{ label: t("remote.devs.model"), value: [d.manufacturer, d.model].filter(Boolean).join(" ") }] : []),
    ...(d.type ? [{ label: t("remote.devs.type"), value: d.type }] : []),
  ];

  async function tryCommand(deviceId: string, command: string, learned: boolean) {
    trying = `${deviceId}:${command}`;
    try {
      await api.tryHubCommand(deviceId, command, learned);
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      trying = null;
    }
  }

  async function learn(deviceId: string): Promise<boolean> {
    learning = deviceId;
    try {
      await hub.learn(deviceId, learnName.trim(), Number(wait));
      toasts.success(t("remote.devs.learned", { name: learnName.trim() }));
      learnName = "";
      return true;
    } catch (e) {
      toasts.error(errMsg(e));
      return false;
    } finally {
      learning = null;
    }
  }
</script>

<Card title={t("remote.devs.title")} collapsible>
  <div>
    {#each devices as d (d.id)}
      {const id = $derived(d.id)}
      {const cmds = $derived(commandNames(d))}
      {const learned = $derived(hub.learned.filter((l) => l.deviceId === id))}
      {const ir = $derived(!NOT_IR.has(d.type ?? ""))}
      <Row name={d.name} open={open === id} ontoggle={(o) => (open = o ? id : null)}>
        {#snippet value()}
          <span class="text-s text-dida-text-faint">{t("remote.devs.commands", { n: formatNumber(cmds.length) })}</span>
        {/snippet}
        {#if facts(d).length}<Pairs pairs={facts(d)} />{/if}
        <div class="flex flex-wrap gap-1">
          {#each cmds as c (c)}
            <Button size="small" disabled={trying !== null || learning !== null} title={t("remote.devs.try")}
              onclick={() => tryCommand(id, c, false)}>{c}</Button>
          {/each}
        </div>
        {#if learned.length}
          <div class="flex flex-wrap items-center gap-1">
            <span class="text-s text-dida-text-faint">{t("remote.devs.learnedList")}</span>
            {#each learned as l (l.ref)}
              <Button size="small" disabled={trying !== null || learning !== null} title={t("remote.devs.try")}
                onclick={() => tryCommand(id, l.name, true)}>{l.name}</Button>
            {/each}
          </div>
        {/if}
        {#if ir}
          <div class="flex flex-wrap items-center gap-2">
            <OpenForm label={t("remote.devs.learn")} saveLabel={t("remote.devs.learn")} size="small"
              dirty={!!learnName.trim()} blocked={!nameOk || learning !== null}
              onsave={() => learn(id)} oncancel={() => (learnName = "")}>
              <Input bind:value={learnName} chars={16} placeholder={t("remote.devs.learnName")} label={t("remote.devs.learnName")}
                disabled={learning !== null} />
              <Select bind:value={wait} options={waits} label={t("remote.devs.wait")} disabled={learning !== null} />
            </OpenForm>
            {#if learnName.trim() && !nameOk}<State is="fault">{t("remote.devs.badName")}</State>{/if}
            {#if cmds.includes(learnName.trim())}<State is="attention">{t("remote.devs.replaces")}</State>{/if}
          </div>
          {#if learning === id}
            <Notice tone="info"><p>{t("remote.devs.pointRemote", { n: formatNumber(Number(wait)) })}</p></Notice>
          {/if}
        {/if}
      </Row>
    {:else}
      <p class="text-m text-dida-text-faint">{t("remote.devs.none")}</p>
    {/each}
  </div>
</Card>
