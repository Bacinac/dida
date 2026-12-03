<script lang="ts">
  // The devices the hub drives by IR or Bluetooth and the commands it holds for each.
  // Trying a command sends it at once; a learned one waits for Send like any draft.
  import { api } from "#lib/api.js";
  import { Button, Card, Notice, Tag, formatNumber, toasts } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import type { HubPage } from "./hub.svelte.js";
  import { commandNames } from "./keys.js";

  const NAME = /^[A-Za-z0-9 _+.-]+$/;
  const WAITS = [5, 10, 20, 30];
  // As harmony_hub._NOT_IR: a device imported from stock firmware keeps its own type.
  const NOT_IR = new Set(["BT", "HTTP", "TCP", "Combined"]);

  let { hub }: { hub: HubPage } = $props();

  let open = $state<string | null>(null);
  let trying = $state<string | null>(null);
  let learning = $state<string | null>(null);
  let learnName = $state("");
  let wait = $state(10);

  const devices = $derived([...hub.devices].sort((a, b) => a.name.localeCompare(b.name, "hr")));
  const nameOk = $derived(NAME.test(learnName.trim()));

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

  async function learn(deviceId: string) {
    learning = deviceId;
    try {
      await hub.learn(deviceId, learnName.trim(), wait);
      toasts.success(t("remote.devs.learned", { name: learnName.trim() }));
      learnName = "";
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      learning = null;
    }
  }
</script>

<Card title={t("remote.devs.title")}>
  <div class="grid gap-1">
    {#each devices as d (d.id)}
      {@const id = String(d.id)}
      {@const cmds = commandNames(d)}
      {@const learned = hub.learned.filter((l) => String(l.deviceId) === id)}
      {@const ir = !NOT_IR.has(d.type ?? "")}
      <div class="border-t border-dida-border py-2 first:border-0">
        <button class="tap flex w-full flex-wrap items-center gap-2 text-left" aria-expanded={open === id} onclick={() => (open = open === id ? null : id)}>
          <span class="font-semibold">{d.name}</span>
          {#if d.manufacturer || d.model}<span class="text-s text-dida-text-faint">{[d.manufacturer, d.model].filter(Boolean).join(" ")}</span>{/if}
          {#if d.type}<Tag>{d.type}</Tag>{/if}
          <span class="ml-auto text-s text-dida-text-faint">{t("remote.devs.commands", { n: formatNumber(cmds.length) })}</span>
        </button>
        {#if open === id}
          <div class="mt-2 grid gap-3">
            <p class="text-s text-dida-text-faint">{t("remote.devs.tryHint")}</p>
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
                <input bind:value={learnName} class="w-40" placeholder={t("remote.devs.learnName")} aria-label={t("remote.devs.learnName")}
                  disabled={learning !== null} />
                <select bind:value={wait} aria-label={t("remote.devs.wait")} disabled={learning !== null}>
                  {#each WAITS as s (s)}<option value={s}>{t("remote.scr.seconds", { n: formatNumber(s) })}</option>{/each}
                </select>
                <Button disabled={learning !== null || !nameOk} onclick={() => learn(id)}>{t("remote.devs.learn")}</Button>
                {#if learnName.trim() && !nameOk}<Tag tone="err">{t("remote.devs.badName")}</Tag>{/if}
                {#if cmds.includes(learnName.trim())}<Tag tone="warn">{t("remote.devs.replaces")}</Tag>{/if}
              </div>
              {#if learning === id}
                <Notice tone="info"><p>{t("remote.devs.pointRemote", { n: formatNumber(wait) })}</p></Notice>
              {/if}
            {/if}
          </div>
        {/if}
      </div>
    {:else}
      <p class="text-m text-dida-text-faint">{t("remote.devs.none")}</p>
    {/each}
  </div>
</Card>
