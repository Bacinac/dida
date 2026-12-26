<script lang="ts">
  // The hub's activities: their names and icons as the remote shows them, and the
  // DIDA rules that start when one goes on or off, or that switch it on.
  import { resolve } from "$app/paths";
  import type { HubRule } from "#lib/api.js";
  import { Button, Input, OpenForm, Row, State, toasts } from "#lib/kit/index.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { activityIcon, isNewActivity, type HubPage } from "./hub.svelte.js";
  import { activityRuleLink } from "./links.js";
  import IconDialog from "./IconDialog.svelte";
  import { isSetRef, setIconFile } from "./iconSets.js";
  import { loadRenderer } from "./renderer.js";

  let { hub }: { hub: HubPage } = $props();

  let busy = $state(false);
  let iconFor = $state<{ id: string; name: string } | null>(null);
  let newName = $state("");
  let keywords = $state<string[]>([]);
  let images = $state<Record<string, string>>({});

  const theme = $derived(hub.screenEdit?.theme || "classic");
  $effect(() => {
    const th = theme;
    loadRenderer().then(async (r) => {
      const kws = r.keywords();
      const pairs = await Promise.all(kws.map(async (k) => [k, await r.keywordIcon(k, th)] as const));
      keywords = kws;
      images = Object.fromEntries(pairs);
    }, (e: unknown) => { toasts.error(errMsg(e)); });
  });

  /** The image the activity's icon is: an upload of its own (sent or waiting), a set
   * icon's black line art (`line`, drawn light as the remote recolours it), or a keyword's. */
  function thumb(id: string, icon: string | undefined): { src: string; line?: boolean } | null {
    const own = hub.iconImages[activityIcon(id)];
    if (own && (hub.iconDrafts.includes(activityIcon(id)) || icon === "activity_" + id)) return { src: `data:image/png;base64,${own}` };
    const set = isSetRef(icon) ? hub.iconImages[setIconFile(icon)] : undefined;
    if (set) return { src: `data:image/png;base64,${set}`, line: true };
    return icon && images[icon] ? { src: images[icon] } : null;
  }

  async function pickIcon(id: string, icon: string) {
    if (hub.iconDrafts.includes(activityIcon(id))) await hub.discardIcon(activityIcon(id));
    hub.activityEdit(id).icon = icon;
  }

  const ruleHref = (r: HubRule) => resolve(`/automations?q=${encodeURIComponent(r.name)}`);

  async function run(job: () => Promise<unknown>) {
    busy = true;
    try {
      await job();
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }

  async function create(): Promise<boolean> {
    try {
      await hub.createActivity(newName.trim());
      newName = "";
      return true;
    } catch (e) {
      toasts.error(errMsg(e));
      return false;
    }
  }

</script>

<div class="grid gap-3">
  <div>
    {#each hub.activities as a (a.id)}
      {const id = $derived(a.id)}
      {const rules = $derived(hub.rules(id))}
      {const gone = $derived(hub.deleted.has(id))}
      {const th = $derived(thumb(id, a.icon))}
      {#snippet head()}
        {#if th}
          <span class="flex-none rounded bg-black"><img src={th.src} alt="" class="size-7 object-contain" class:invert={th.line} /></span>
        {/if}
        <span class="truncate font-semibold" class:line-through={gone}>{a.name}</span>
      {/snippet}
      {#if gone}
        <Row name={a.name} {head}>
          {#snippet state()}<State is="attention">{t("remote.acts.toDelete")}</State>{/snippet}
          {#snippet value()}
            <Button size="small" disabled={busy} onclick={() => run(() => hub.undeleteActivity(id))}>{t("remote.acts.undelete")}</Button>
          {/snippet}
        </Row>
      {:else}
        <Row name={a.name} {head}
          menu={[
            { label: t("remote.acts.icon"), onpick: () => (iconFor = { id, name: a.name }) },
            { label: t("common.delete"), danger: true, disabled: busy, onpick: () => void run(() => hub.deleteActivity(id)) },
          ]}>
          {#snippet state()}
            {#if isNewActivity(id)}<State is="attention">{t("remote.acts.new")}</State>{/if}
            {#if hub.iconDrafts.includes(activityIcon(id))}<State is="attention">{t("remote.acts.iconWaiting")}</State>{/if}
            {#if !a.name.trim()}<State is="fault">{t("remote.keys.needsLabel")}</State>{/if}
          {/snippet}
          <Input bind:value={() => a.name, (v) => (hub.activityEdit(id).name = v)}
            label={t("remote.acts.name")} chars={24} />
          <div class="grid gap-2 text-m sm:grid-cols-4">
            {#each [
              { side: "on" as const, list: rules.triggered.filter((r) => r.on === "to"), title: t("remote.acts.whenOn") },
              { side: "off" as const, list: rules.triggered.filter((r) => r.on === "from"), title: t("remote.acts.whenOff") },
            ] as g (g.side)}
              <div class="grid content-start gap-1">
                <span class="text-s text-dida-text-faint">{g.title}</span>
                {#each g.list as r (r.id)}
                  <a class="tap truncate text-dida-accent hover:underline" class:opacity-60={!r.enabled} href={ruleHref(r)}>{r.name}</a>
                {:else}
                  <span class="text-s text-dida-text-faint">{t("remote.acts.noRules")}</span>
                {/each}
                {#if !isNewActivity(id)}
                  <div><Button size="small" href={activityRuleLink(id, a.name, g.side)}>{t("remote.acts.newRule")}</Button></div>
                {/if}
              </div>
            {/each}
            {#each [
              { side: "requires", list: rules.requires, title: t("remote.acts.requiredBy") },
              { side: "starts", list: rules.starts, title: t("remote.acts.startedBy") },
            ] as g (g.side)}
              <div class="grid content-start gap-1">
                <span class="text-s text-dida-text-faint">{g.title}</span>
                {#each g.list as r (r.id)}
                  <a class="tap truncate text-dida-accent hover:underline" class:opacity-60={!r.enabled} href={ruleHref(r)}>{r.name}</a>
                {:else}
                  <span class="text-s text-dida-text-faint">{t("remote.acts.noRules")}</span>
                {/each}
              </div>
            {/each}
          </div>
        </Row>
      {/if}
    {/each}
  </div>
  <div>
    <OpenForm label={t("remote.acts.add")} saveLabel={t("remote.acts.add")} dirty={!!newName.trim()} onsave={create}
      oncancel={() => (newName = "")}>
      <Input bind:value={newName} label={t("remote.acts.newName")} placeholder={t("remote.acts.newName")} chars={24} />
    </OpenForm>
  </div>
</div>
{#if iconFor}
  {const id = $derived(iconFor.id)}
  {const own = $derived(hub.iconDrafts.includes(activityIcon(id)))}
  <IconDialog {hub} title={t("remote.acts.iconTitle", { name: iconFor.name })}
    current={own ? "" : (hub.activities.find((a) => a.id === id)?.icon ?? "")}
    {keywords} {images} uploadAs={activityIcon(id)} onpick={(icon) => pickIcon(id, icon)} onclose={() => (iconFor = null)} />
{/if}
