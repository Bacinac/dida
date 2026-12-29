<script lang="ts">
  // One record of a list field — a location, a node — as a form that is a
  // button until it is wanted. Its parts come from the schema; a secret is
  // never shown back, so its box says whether one is kept and a blank one
  // keeps it.
  import { Field, Input, OpenForm, Select, type Option } from "#lib/kit/index.js";
  import { api, type AdapterField, type AdapterRecord } from "#lib/api.js";
  import { t } from "#lib/i18n/index.js";
  import { tr } from "#lib/translations.svelte.js";

  let {
    adapter,
    field,
    record,
    label,
    onsaved,
    onerror,
  }: {
    adapter: string;
    field: AdapterField;
    /** the record to edit; without it the form adds a new one */
    record?: AdapterRecord;
    label: string;
    onsaved: (key: string) => void | Promise<void>;
    onerror: (e: unknown) => void;
  } = $props();

  const items = $derived(field.items ?? []);
  const blank = () =>
    Object.fromEntries(items.map((i) => [i.key, i.secret ? "" : (record?.values[i.key] ?? "")]));
  let values = $state<Record<string, string>>({});
  let open = $state(false);
  let zones = $state<Option[]>([]);
  $effect(() => {
    if (open) values = blank();
  });
  $effect(() => {
    if (open && items.some((i) => i.type === "zone")) void loadZones();
  });

  async function loadZones() {
    try {
      zones = (await api.listZones())
        .map((z) => ({ value: String(z.id), label: z.name }))
        .sort((a, b) => a.label.localeCompare(b.label, "hr", { sensitivity: "base" }));
    } catch (e) {
      onerror(e);
    }
  }

  const saved = $derived(blank());
  const dirty = $derived(items.some((i) => (values[i.key] ?? "").trim() !== (saved[i.key] ?? "").trim()));
  const missing = $derived(items.some((i) => i.required && !(values[i.key] ?? "").trim()));

  // A key the api never derives, so a new record is always appended.
  const NEW = "+";

  async function save(): Promise<boolean> {
    try {
      const r = await api.saveRecord(adapter, field.key, record?.key ?? NEW, values);
      await onsaved(r.key);
      return true;
    } catch (e) {
      onerror(e);
      return false;
    }
  }
</script>

<OpenForm {label} size="small" bind:open {dirty} blocked={missing} onsave={save}>
  {#each items as i (i.key)}
    <div class="min-w-36 flex-1">
      <Field id="{adapter}-{field.key}-{i.key}" label={tr(i.label)}>
        {#if i.type === "zone"}
          <Select id="{adapter}-{field.key}-{i.key}" bind:value={values[i.key]} options={zones} none={t("adapters.noZone")} wide />
        {:else}
          <Input id="{adapter}-{field.key}-{i.key}" bind:value={values[i.key]} wide
            type={i.secret ? "password" : "text"} autocomplete={i.secret ? "new-password" : "off"}
            placeholder={i.secret ? (record?.set.includes(i.key) ? t("adapters.secretKept") : "") : i.placeholder} />
        {/if}
      </Field>
    </div>
  {/each}
</OpenForm>
