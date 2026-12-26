<script lang="ts">
  // An adapter's settings, drawn from the schema the api serves: one control
  // per field, in the schema's order, under a heading wherever its group
  // changes. Nothing is saved here; the values are the card's draft.
  import { Field, Input, Select, Toggle, type Option } from "#lib/kit/index.js";
  import type { AdapterField } from "#lib/api.js";
  import { t } from "#lib/i18n/index.js";
  import { tr } from "#lib/translations.svelte.js";
  import { SUBSECTION_TITLE_CLASS } from "#lib/ui/index.js";

  let {
    adapter,
    fields,
    values = $bindable(),
    choices = {},
  }: {
    adapter: string;
    fields: AdapterField[];
    values: Record<string, string>;
    /** what a field picks from when the schema names no options: an entity
     *  field's devices, the account's own locations — and the word for none */
    choices?: Record<string, { options: Option[]; none: string }>;
  } = $props();

  const id = (f: AdapterField) => `${adapter}-${f.key}`;
  const options = (f: AdapterField): Option[] => f.options.map((o) => ({ value: o, label: o }));
</script>

<div class="grid grid-cols-1 gap-x-4 gap-y-3 @sm:grid-cols-2 @xl:grid-cols-3 @3xl:grid-cols-4">
  {#each fields as f, i (f.key)}
    {const pick = $derived(choices[f.key])}
    {#if f.group && f.group !== fields[i - 1]?.group}
      <h4 class="col-span-full mt-2 {SUBSECTION_TITLE_CLASS}">{tr(f.group)}</h4>
    {/if}
    <div class:col-span-full={f.type === "textarea"} title={tr(f.help)}>
      <Field id={id(f)} label={tr(f.label)}>
        {#if f.type === "bool"}
          <Toggle checked={values[f.key] === "true"} label={tr(f.label)}
            onclick={() => (values[f.key] = values[f.key] === "true" ? "false" : "true")} />
        {:else if f.type === "textarea"}
          <textarea id={id(f)} bind:value={values[f.key]} rows="3" autocomplete="off" spellcheck="false"
            placeholder={f.secret && f.configured ? t("adapters.secretKept") : f.placeholder}
            class="w-full font-mono"></textarea>
        {:else if pick}
          <Select id={id(f)} bind:value={values[f.key]} options={pick.options} none={pick.none} wide />
        {:else if f.type === "select"}
          <Select id={id(f)} bind:value={values[f.key]} options={options(f)} wide />
        {:else}
          <Input id={id(f)} bind:value={values[f.key]} wide
            type={f.secret ? "password" : f.type === "number" ? "number" : "text"}
            autocomplete={f.secret ? "new-password" : "off"}
            placeholder={f.secret && f.configured ? t("adapters.secretKept") : f.placeholder} />
        {/if}
      </Field>
    </div>
  {/each}
</div>
