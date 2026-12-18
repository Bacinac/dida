<script lang="ts">
  // Spoken announcements: the language they are spoken in, and a test on every
  // speaker the announce adapter found. The voice service has one voice per
  // language, so the language is the only thing to set.
  import { onMount } from "svelte";
  import { Button, Select, SaveButton, dialog, toasts } from "#lib/kit/index.js";
  import { api } from "#lib/api.js";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { SUBSECTION_TITLE_CLASS } from "#lib/ui/index.js";
  import AdapterDevice from "./AdapterDevice.svelte";
  import { adapterDevices } from "./adapterDevices.js";

  const LANGS = ["de", "en", "es", "fr", "hr", "it", "sl"].map((l) => ({ value: l, label: l }));
  let saved = $state("hr");
  let lang = $state("hr");
  let saving = $state(false);
  let testing = $state<string | null>(null);
  const speakers = $derived(adapterDevices("announce"));
  let openKey = $state<string | null>(null);

  onMount(async () => {
    try {
      saved = (await api.getSettings())?.announce_lang ?? "hr";
      lang = saved;
    } catch (e) {
      toasts.error(errMsg(e));
    }
  });
  async function save() {
    saving = true;
    try {
      await api.updateSettings({ announce_lang: lang });
      saved = lang;
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      saving = false;
    }
  }
  async function test(fields: { entityId: string }[]) {
    const entityId = fields.find((f) => f.entityId.startsWith("announce:"))?.entityId;
    if (!entityId) return;
    if (!(await dialog.confirm({ title: t("tts.testTitle"), message: t("tts.testBody"), confirmLabel: t("tts.test") }))) return;
    testing = entityId;
    try {
      await api.sendCommand({ entity_id: entityId, capability: "announce", command: "say",
        args: { value: t("tts.testPhrase"), language: lang } });
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      testing = null;
    }
  }
</script>

<div class="flex flex-wrap items-end gap-2">
  <Select id="announce-lang" label={t("tts.defaultLang")} bind:value={lang} options={LANGS} />
  <SaveButton size="small" dirty={lang !== saved} {saving} onclick={save} />
</div>
<span class={SUBSECTION_TITLE_CLASS}>{t("tts.targets")}</span>
{#each speakers as g (g.key)}
  <AdapterDevice adapter="announce" group={g} open={openKey === g.key} ontoggle={(o) => (openKey = o ? g.key : null)}>
    {#snippet inside()}
      <div>
        <Button size="small" onclick={() => test(g.fields)} disabled={testing !== null}>{t("tts.test")}</Button>
      </div>
    {/snippet}
  </AdapterDevice>
{:else}
  <p class="text-s text-dida-text-faint">{t("tts.noTargets")}</p>
{/each}
