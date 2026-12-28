<script lang="ts">
  // What DIDA says in the frame's top bar on every page: the live system signals
  // (API health, bus connection) and the assistant. Help and who is signed in are
  // the frame's own.
  //
  // Theme and language are NOT here. They are set-once preferences that Account
  // already owns and persists to the profile, and the theme's "system" mode covers
  // the one case for flipping it often — so a permanent copy in the chrome was
  // duplication that had to be kept in sync, on every screen, for a yearly action.
  import { onMount } from "svelte";
  import { devices } from "#lib/store.svelte.js";
  import { api, type Health } from "#lib/api.js";
  import { auth } from "#lib/auth.svelte.js";
  import { ui } from "#lib/shell.svelte.js";
  import { t } from "#lib/i18n/index.js";
  import { Icon, Tag, type TagTone } from "#lib/kit/index.js";

  const conn = $derived(devices.conn);
  const connLabel = $derived(
    conn === "live" ? t("conn.live") : conn === "connecting" ? t("conn.connecting") : t("conn.offline"),
  );

  // API health — polled here so the signal is visible app-wide (this was the old
  // Status page's job; that page is gone, its signals live in the header now).
  let apiOk = $state<boolean | null>(null);
  // Set while an emergency install holds the house. An api that stopped answering
  // says nothing either way, so the last answer stands.
  let emergency = $state<Health["emergency"]>(undefined);
  async function pingApi() {
    try {
      const health = await api.health();
      apiOk = health.ok;
      emergency = health.emergency;
    } catch { apiOk = false; }
  }
  // A page that has just opened is still connecting, and so is every healthy
  // start: the bus badge waits this long before it calls that a state. Once the
  // bus has been live, losing it shows at once.
  const CONNECT_GRACE_MS = 4000;
  let settled = $state(false);
  $effect(() => { if (conn === "live") settled = true; });
  onMount(() => {
    void pingApi();
    const timer = setInterval(() => void pingApi(), 5000);
    const grace = setTimeout(() => (settled = true), CONNECT_GRACE_MS);
    return () => { clearInterval(timer); clearTimeout(grace); };
  });

  const busTone: TagTone = $derived(conn === "connecting" ? "warn" : "err");
</script>

<!-- Whoever is signed in sees that the emergency install runs the house: it is
     why some of what the house has stands disabled. -->
{#if emergency}
  <Tag tone={emergency.whole ? "warn" : "err"}>{t("system.emergency")}</Tag>
{/if}
<!-- Connection/health signals are ops info — admin only; a regular user (family)
     doesn't need them (a real outage shows as a stale UI anyway). A healthy
     system shows neither: each badge appears only while its link is not live. -->
{#if auth.isAdmin}
  {#if apiOk === false}
    <Tag tone="err" title="{t('system.api')}: {t('system.unavailable')}">{t("system.api")}</Tag>
  {/if}
  {#if conn !== "live" && settled}
    <Tag tone={busTone} title="{t('system.bus')}: {connLabel}">{t("system.busShort")}</Tag>
  {/if}
{/if}
{#if auth.canSee("assistant")}
  <!-- The assistant opens OVER the page rather than replacing it, so it lives
       here on every surface instead of costing a nav slot. On the LEFT: a primary,
       always-available action (identity/UserMenu stays on the right). -->
  <button
    type="button"
    onclick={() => { ui.toggleAssistant(); }}
    aria-label={t("nav.assistant")}
    title={t("nav.assistant")}
    aria-pressed={ui.assistantOpen}
    class="tap grid place-items-center rounded p-1.5 text-dida-text-muted hover:bg-dida-panel-2 hover:text-dida-text"
    class:text-dida-accent={ui.assistantOpen}
  >
    <Icon name="chat" size={20} />
  </button>
{/if}
