<script lang="ts">
  // The hub's login: whether it is on and takes DIDA's token, and the one action
  // that turns it on (or signs DIDA in again) with the hub's admin account. The
  // password goes to the api once and is not kept.
  import { onMount } from "svelte";
  import { Card, Field, Notice, OpenForm, Pairs, State, dialog, toasts } from "#lib/kit/index.js";
  import { api, type HubLogin, type HubToCheck } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import type { HubPage } from "./hub.svelte.js";
  import ToCheck from "./ToCheck.svelte";

  let { hub }: { hub: HubPage } = $props();

  let info = $state<HubLogin | null>(null);
  let error = $state<string | null>(null);
  let username = $state("");
  let password = $state("");
  let toCheck = $state<HubToCheck | null>(null);

  const locked = $derived(!!info && info.auth_enabled && !info.authenticated);

  async function read(): Promise<void> {
    try {
      info = await api.hubLogin();
      error = null;
    } catch (e) {
      error = errMsg(e);
    }
  }

  onMount(read);

  function clear() {
    username = "";
    password = "";
  }

  async function turnOn(): Promise<boolean> {
    if (!info?.auth_enabled) {
      const ok = await dialog.confirm({
        title: t("remote.login.turnOnTitle"),
        message: t("remote.login.turnOnMsg", { user: username.trim() }),
        confirmLabel: t("remote.login.turnOn"),
      });
      if (!ok) return false;
    }
    try {
      const r = await api.turnOnHubLogin(username.trim(), password);
      toCheck = r.to_check;
      clear();
      toasts.success(t("remote.login.done"));
    } catch (e) {
      toasts.error(errMsg(e));
      return false;
    }
    await read();
    await hub.load();
    return true;
  }
</script>

<Card title={t("remote.login.title")}>
  {#snippet actions()}
    {#if locked}<State is="fault">{t("remote.login.locked")}</State>{/if}
  {/snippet}
  {#if error}
    <Notice tone="err"><p>{error}</p></Notice>
  {:else if info}
    <div class="grid gap-3">
      <Pairs pairs={[{ label: t("remote.login.state"), value: info.auth_enabled ? t("remote.login.on") : t("remote.login.off") }]} />
      {#if toCheck}<ToCheck list={toCheck} />{/if}
      {#if !info.auth_enabled || locked}
        <div>
          <OpenForm label={info.auth_enabled ? t("remote.login.signIn") : t("remote.login.turnOn")} tone="primary"
            saveLabel={info.auth_enabled ? t("remote.login.signIn") : t("remote.login.turnOn")}
            dirty={!!username.trim() && !!password} onsave={turnOn} oncancel={clear}>
            <Field id="hub-login-user" label={t("remote.login.username")} bind:value={username} autocomplete="username" />
            <Field id="hub-login-password" label={t("remote.login.password")} type="password" bind:value={password}
              autocomplete={info.auth_enabled ? "current-password" : "new-password"} />
          </OpenForm>
        </div>
      {/if}
    </div>
  {/if}
</Card>
