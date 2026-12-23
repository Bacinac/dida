<script lang="ts">
  import { Heading, Row } from "#lib/kit/index.js";
  import type { HubToCheck } from "#lib/api.js";
  import { t } from "#lib/i18n/index.js";

  let { list }: { list: HubToCheck } = $props();
</script>

{#if list.users.length || list.tokens.length}
  <div>
    <Heading label={t("remote.login.toCheck")} count={list.users.length + list.tokens.length} />
    {#each list.users as u (u.username)}
      <Row name={u.username}>
        {#snippet value()}<span class="text-s text-dida-text-faint">{t("remote.login.account")} · {u.role}</span>{/snippet}
      </Row>
    {/each}
    {#each list.tokens as tk (tk.id)}
      <Row name={tk.name}>
        {#snippet value()}<span class="text-s text-dida-text-faint">{t("remote.login.token")} · {tk.owner ?? "—"} · {tk.role}</span>{/snippet}
      </Row>
    {/each}
  </div>
{/if}
