<script lang="ts">
  import { goto } from "$app/navigation";
  import { Button, Field, Notice } from "#lib/kit/index.js";
  import { page } from "$app/state";
  import { auth } from "#lib/auth.svelte.js";
  import { Unauthorized } from "#lib/api.js";
  import { t } from "#lib/i18n/index.js";
  import Brand from "#lib/Brand.svelte";

  let username = $state("");
  let password = $state("");
  let busy = $state(false);
  let err = $state<string | null>(null);

  async function submit(e: Event) {
    e.preventDefault();
    busy = true;
    err = null;
    try {
      await auth.login(username, password);
      // Same-origin relative paths only — mirrors /auth/link's open-redirect guard.
      // Lets the companion app's onboarding send someone through login and back
      // (/login?next=/onboard) instead of stranding them on the floorplan.
      const next = page.url.searchParams.get("next");
      await goto(next && next.startsWith("/") && !next.startsWith("//") ? next : "/").catch(() => goto("/"));
    } catch (e) {
      err = e instanceof Unauthorized
        ? t("login.invalid")
        : e instanceof Error
          ? e.message
          : t("login.failed");
    } finally {
      busy = false;
    }
  }
</script>

<div class="flex min-h-full items-center justify-center px-4">
  <form onsubmit={submit} class="w-full max-w-sm rounded-xl border border-dida-border bg-dida-panel p-6">
    <div class="mb-5 flex justify-center">
      <Brand size="md" />
    </div>

    <div class="mb-4 flex flex-col gap-3">
      <Field id="u" label={t("login.username")} bind:value={username} autocomplete="username" />
      <Field id="p" label={t("login.password")} type="password" bind:value={password} autocomplete="current-password" />
    </div>

    {#if err}
      <Notice tone="err">{err}</Notice>
    {/if}

    <div class="grid"><Button tone="primary" type="submit" disabled={busy || !username || !password}
    >{busy ? t("login.submitting") : t("login.title")}</Button></div>
  </form>
</div>
