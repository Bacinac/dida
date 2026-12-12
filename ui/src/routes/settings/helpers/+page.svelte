<script lang="ts">
  import { onMount } from "svelte";
  import { Button, Card, Field, Input, Pairs, Picks, Row, SaveButton, Select, State, Tag, type MenuItem } from "#lib/kit/index.js";
  import { api, type Automation, type Condition, type ComputedHelper, type Scalar, type VirtualEntity } from "#lib/api.js";
  import { devices } from "#lib/store.svelte.js";
  import { capLabel as deviceCapLabel } from "#lib/capabilities.js";
  import EntityPicker, { pickerItem } from "#lib/EntityPicker.svelte";
  import { errMsg } from "#lib/errors.js";
  import { t } from "#lib/i18n/index.js";
  import { auth } from "#lib/auth.svelte.js";

  const cmp = (a: string, b: string) => a.localeCompare(b, "hr");

  // A helper is one of two KINDS, unified into a single list and a single builder:
  //   manual   — a value YOU set by hand (virtual entity, `virtual:*`).
  //   computed — a value a RULE derives from statuses (computed helper, `helper:*`).
  type Row = { kind: "manual"; v: VirtualEntity } | { kind: "computed"; c: ComputedHelper };

  let virtuals = $state<VirtualEntity[]>([]);
  let computed = $state<ComputedHelper[]>([]);
  let autos = $state<Automation[]>([]);
  // A virtual helper deliberately grouped under a real device (its device_key
  // points elsewhere — e.g. the mower's intensity slider) is already surfaced on
  // that device's card; listing it here too is just noise. Keep only standalone
  // helpers (no device_key, or one that IS the helper itself).
  const standaloneVirtual = (v: VirtualEntity): boolean =>
    (devices.byId[v.entity_id]?.deviceKey ?? v.entity_id) === v.entity_id;
  const rows = $derived<Row[]>(
    [
      ...virtuals.filter(standaloneVirtual).map((v): Row => ({ kind: "manual", v })),
      ...computed.map((c): Row => ({ kind: "computed", c })),
    ].sort((a, b) => cmp(rowName(a), rowName(b))),
  );
  const rowName = (r: Row): string => (r.kind === "manual" ? r.v.name : r.c.name);
  const rowId = (r: Row): string => (r.kind === "manual" ? r.v.entity_id : r.c.entity_id);

  async function load() {
    try { [virtuals, computed, autos] = await Promise.all([api.listVirtual(), api.listComputed(), api.listAutomations()]); }
    catch (e) { bMsg = errMsg(e); }
  }

  // Automations a helper drives: any that trigger on / reference its entity_id
  // (trigger, action, condition, or Starlark script). Lets each helper link to
  // the rules built on it — a manual switch like "Big Screen" to its On/Off pair.
  function condRefs(cs: Condition[] | undefined, eid: string): boolean {
    return (cs ?? []).some((c) => c.entity_id === eid || condRefs(c.conditions, eid));
  }
  function drivesEntity(a: Automation, eid: string): boolean {
    const d = a.definition;
    const trigs = d.triggers ?? [];
    return trigs.some((tr) => tr.entity_id === eid)
      || (d.actions ?? []).some((ac) => ac.entity_id === eid)
      || condRefs(d.conditions, eid)
      || (!!d.script && d.script.includes(eid));
  }
  const autoCount = (eid: string): number => autos.filter((a) => drivesEntity(a, eid)).length;

  const capLabel = (c: string): string =>
    c === "boolean" ? t("helpers.boolean")
      : c === "on_off" ? t("helpers.switch")
      : c === "enum" ? t("helpers.enum")
      : c === "time" ? t("helpers.time")
      : c === "number" ? t("helpers.number")
      : c === "text" ? t("helpers.value")
      : c;

  // ── Builder (one form, two kinds) ──
  type Leaf = { entity_id: string; capability: string; op: string; value: string };
  type Branch = { conds: Leaf[]; value: string };
  const OPERATORS = ["==", "!=", "<", "<=", ">", ">="];
  const blankBranch = (): Branch => ({ conds: [{ entity_id: "", capability: "", op: "==", value: "" }], value: "" });

  let bKind = $state<"manual" | "computed">("computed");
  let bName = $state("");
  let bMsg = $state<string | null>(null);
  // The builder is a collapsed panel: it opens on "Add helper" (new) or Edit
  // (an existing computed rule), not permanently taking the top of the page.
  let builderOpen = $state(false);
  // manual sub-form
  let mType = $state("boolean");
  let mOptions = $state(""); // comma-separated, enum only
  let mMin = $state(0); let mMax = $state(100); let mStep = $state(1); // number slider range
  let mSetting = $state(true);

  // A number helper's live slider range (from its published number_options).
  const numRange = (id: string): { min: number; max: number; step: number } | null => {
    const v = devices.byId[id]?.caps?.number_options?.value;
    if (typeof v !== "string") return null;
    try { const o = JSON.parse(v); return { min: Number(o.min), max: Number(o.max), step: Number(o.step ?? 1) }; }
    catch { return null; }
  };
  // computed sub-form
  let cCap = $state("boolean");
  let cMode = $state<"typed" | "advanced">("typed");
  let cBranches = $state<Branch[]>([blankBranch()]);
  let cDefault = $state("");
  let cScript = $state("");
  let cEditId = $state<number | null>(null); // set = editing an existing computed helper
  let saving = $state(false);
  const computedForm = () => JSON.stringify({ bName, cCap, cMode, cBranches, cDefault, cScript });
  let computedSaved = $state("");
  const dirty = $derived(cEditId === null || computedForm() !== computedSaved);
  const CH_CAPS = ["boolean", "text", "number", "enum", "time"];

  function resetBuilder() {
    bName = ""; bMsg = null;
    mType = "boolean"; mOptions = ""; mMin = 0; mMax = 100; mStep = 1; mSetting = true;
    cCap = "boolean"; cMode = "typed"; cBranches = [blankBranch()]; cDefault = ""; cScript = ""; cEditId = null;
  }
  function openNew() { resetBuilder(); bKind = "computed"; builderOpen = true; }
  function closeBuilder() { resetBuilder(); builderOpen = false; }

  const statusEntities = $derived(
    Object.values(devices.byId)
      .filter((d) => !d.entityId.startsWith("helper:") && !d.entityId.startsWith("derived:"))
      .sort((a, b) => cmp(a.name, b.name)),
  );
  // The condition leaf picks from the whole house — the shared picker, not a
  // flat select, so two same-named sensors in different rooms stay tellable.
  const leafItems = $derived(statusEntities.map(pickerItem));
  const capsOf = (eid: string): string[] => Object.keys(devices.byId[eid]?.caps ?? {});
  const coerce = (s: string): Scalar => {
    const v = s.trim();
    if (v === "true") return true;
    if (v === "false") return false;
    if (v !== "" && !Number.isNaN(Number(v))) return Number(v);
    return s;
  };

  const addBranch = () => { cBranches = [...cBranches, blankBranch()]; };
  const addCond = (b: Branch) => { b.conds = [...b.conds, { entity_id: "", capability: "", op: "==", value: "" }]; };

  function scriptKeydown(e: KeyboardEvent) {
    if (e.key !== "Tab" || e.shiftKey) return;
    e.preventDefault();
    const ta = e.currentTarget as HTMLTextAreaElement;
    const s = ta.selectionStart, en = ta.selectionEnd;
    cScript = cScript.slice(0, s) + "    " + cScript.slice(en);
    requestAnimationFrame(() => { ta.selectionStart = ta.selectionEnd = s + 4; });
  }

  function editComputed(c: ComputedHelper) {
    resetBuilder();
    bKind = "computed"; cEditId = c.id; bName = c.name; cCap = c.capability;
    if (c.definition.script) {
      cMode = "advanced"; cScript = c.definition.script;
    } else {
      cMode = "typed";
      cBranches = (c.definition.branches ?? []).map((b) => ({
        value: String(b.value ?? ""),
        conds: b.conditions.map((cd) => ({ entity_id: cd.entity_id, capability: cd.capability, op: cd.op || "==", value: String(cd.value ?? "") })),
      }));
      if (cBranches.length === 0) cBranches = [blankBranch()];
      cDefault = String(c.definition.default ?? "");
    }
    computedSaved = computedForm();
    builderOpen = true;
    scrollTo({ top: 0, behavior: "smooth" });
  }

  async function save() {
    bMsg = null;
    const name = bName.trim();
    if (!name) return;
    saving = true;
    try {
      if (bKind === "manual") {
        const options = mType === "enum" ? mOptions.split(",").map((o) => o.trim()).filter(Boolean) : null;
        const range = mType === "number" ? { min: mMin, max: mMax, step: mStep } : undefined;
        await api.createVirtual(name, mType, options, mSetting ? "config" : "control", range);
      } else {
        const definition = cMode === "advanced"
          ? { script: cScript.trim() }
          : {
              branches: cBranches
                .filter((b) => b.conds.some((c) => c.entity_id))
                .map((b) => ({
                  conditions: b.conds.filter((c) => c.entity_id).map((c) => ({ entity_id: c.entity_id, capability: c.capability, op: c.op, value: coerce(c.value) })),
                  value: coerce(b.value),
                })),
              default: coerce(cDefault),
            };
        if (cEditId !== null) await api.updateComputed(cEditId, name, cCap, definition, true);
        else await api.createComputed(name, cCap, definition);
      }
      resetBuilder();
      builderOpen = false;
      await load();
    } catch (e) { bMsg = errMsg(e); }
    finally { saving = false; }
  }

  async function remove(r: Row) {
    try {
      if (r.kind === "manual") await api.deleteVirtual(r.v.entity_id);
      else { await api.deleteComputed(r.c.id); if (cEditId === r.c.id) resetBuilder(); }
      await load();
    } catch (e) { bMsg = errMsg(e); }
  }

  // ── Live value (manual is editable via a command; computed is read-only) ──
  const liveVal = (id: string, cap: string): unknown => devices.byId[id]?.caps?.[cap]?.value;
  async function send(v: VirtualEntity, command: string, value?: Scalar) {
    bMsg = null;
    try {
      await api.sendCommand({ entity_id: v.entity_id, capability: v.capability, command, ...(value === undefined ? {} : { args: { value } }) });
    } catch (e) { bMsg = errMsg(e); }
  }
  const toHHMM = (min: unknown): string => {
    const m = typeof min === "number" ? min : Number(min);
    if (!Number.isFinite(m)) return "00:00";
    return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
  };
  const fromHHMM = (s: string): number => {
    const [h, m] = s.split(":").map(Number);
    return (h || 0) * 60 + (m || 0);
  };
  const ruleSummary = (c: ComputedHelper): string =>
    c.definition.script
      // List view: drop comment lines (free prose, often in another language) and
      // collapse to the logic itself. The full script stays in the Edit panel.
      ? c.definition.script.split("\n").map((l) => l.trim()).filter((l) => l && !l.startsWith("#")).join(" · ")
      : (c.definition.branches ?? [])
          .map((b) => "IF " + b.conditions.map((cd) => `${cd.entity_id} ${cd.op} ${cd.value}`).join(" & ") + ` → ${b.value}`)
          .join("  ·  ") + `  ·  else ${c.definition.default}`;

  const typeOptions = $derived(
    [
      { value: "boolean", label: t("helpers.boolean") },
      { value: "on_off", label: t("helpers.switch") },
      { value: "enum", label: t("helpers.enum") },
      { value: "number", label: t("helpers.number") },
      { value: "time", label: t("helpers.time") },
    ].sort((a, b) => cmp(a.label, b.label)));
  const capOptions = $derived(
    CH_CAPS.map((c) => ({ value: c, label: capLabel(c) })).sort((a, b) => cmp(a.label, b.label)));
  const rowMenu = (r: Row): MenuItem[] => {
    const n = autoCount(rowId(r));
    return [
      ...(n > 0 ? [{ label: `${t("nav.automations")} (${n})`, href: `/automations?q=${encodeURIComponent(rowName(r))}` }] : []),
      ...(r.kind === "computed" ? [{ label: t("common.edit"), onpick: () => editComputed(r.c) }] : []),
      { label: t("common.delete"), danger: true, onpick: () => remove(r) },
    ];
  };
  const rowPairs = (r: Row) => [
    { label: t("helpers.type"), value: capLabel(r.kind === "manual" ? r.v.capability : r.c.capability) },
    { label: t("helpers.kind"), value: r.kind === "computed" ? t("helpers.kindComputed") : t("helpers.kindManual") },
    ...(r.kind === "manual"
      ? [{ label: t("helpers.usage"), value: r.v.category === "config" ? t("helpers.config") : t("helpers.control") }]
      : []),
    { label: t("helpers.id"), value: rowId(r) },
  ];

  onMount(load);
</script>

{#if !auth.isAdmin}
  <p class="text-m text-dida-text-muted">{t("settings.adminOnly")}</p>
{:else}
  <div class="max-w-5xl space-y-6">

    <!-- ── One builder: Manual (virtual) or Computed (rule) — collapsed until
         "Add helper" or an Edit opens it ── -->
    {#if builderOpen}
    <Card title={cEditId !== null ? t("helpers.editHelper") : t("helpers.newHelper")}>
      {#snippet actions()}
        <Picks picks={[{ key: "manual", label: t("helpers.kindManual") }, { key: "computed", label: t("helpers.kindComputed") }]}
          chosen={[bKind]} onpick={(k) => (bKind = k as typeof bKind)} disabled={cEditId !== null} />
      {/snippet}

      <div class="space-y-3">
        <p class="text-s text-dida-text-muted">{bKind === "manual" ? t("helpers.manualHint") : t("helpers.computedHint")}</p>

        <div class="flex flex-wrap items-end gap-3">
          <div class="w-52">
            <Field id="h-name" label={t("helpers.name")} bind:value={bName} placeholder={t("helpers.namePlaceholder")} />
          </div>

          {#if bKind === "manual"}
            <div class="w-44">
              <Field id="h-type" label={t("helpers.type")}>
                <Select id="h-type" bind:value={mType} options={typeOptions} wide />
              </Field>
            </div>
            {#if mType === "enum"}
              <div class="min-w-56 flex-1">
                <Field id="h-options" label={t("helpers.options")} bind:value={mOptions} placeholder={t("helpers.optionsPlaceholder")} />
              </div>
            {:else if mType === "number"}
              <div class="w-20"><Field id="h-min" type="number" label={t("helpers.rangeMin")} bind:value={mMin} /></div>
              <div class="w-20"><Field id="h-max" type="number" label={t("helpers.rangeMax")} bind:value={mMax} /></div>
              <div class="w-20"><Field id="h-step" type="number" label={t("helpers.rangeStep")} bind:value={mStep} /></div>
            {/if}
            <div>
              <Field label={t("helpers.usage")}>
                <Picks picks={[{ key: "config", label: t("helpers.config") }, { key: "control", label: t("helpers.control") }]}
                  chosen={[mSetting ? "config" : "control"]} onpick={(k) => (mSetting = k === "config")} />
              </Field>
            </div>
          {:else}
            <div class="w-44">
              <Field id="h-cap" label={t("helpers.type")}>
                <Select id="h-cap" bind:value={cCap} options={capOptions} wide />
              </Field>
            </div>
            <div class="ml-auto self-end"><Picks picks={[{ key: "typed", label: t("helpers.ruleTyped") }, { key: "advanced", label: t("helpers.ruleAdvanced") }]}
              chosen={[cMode]} onpick={(k) => (cMode = k as typeof cMode)} /></div>
          {/if}
        </div>

        {#if bKind === "computed"}
          {#if cMode === "advanced"}
            <textarea bind:value={cScript} rows="14" spellcheck="false" onkeydown={scriptKeydown}
              placeholder={'value = "night" if state("astro:sun", "sun_elevation") < -6 else "day"'}
              class="min-h-[16rem] w-full resize-y font-mono leading-relaxed"></textarea>
            <p class="text-s text-dida-text-faint">{t("helpers.advancedHint")}</p>
          {:else}
            {#each cBranches as b, bi (bi)}
              <div class="rounded border border-dida-border/50 bg-dida-panel-2/30 p-2">
                <div class="mb-1.5 text-s font-medium text-dida-text-muted">{t("helpers.branchIf")}</div>
                {#each b.conds as leaf, li (li)}
                  <div class="mb-1 flex flex-wrap items-center gap-1">
                    <div class="w-60 max-w-full">
                      <EntityPicker bind:value={leaf.entity_id} items={leafItems}
                        onchange={(id) => (leaf.capability = capsOf(id)[0] ?? "")} />
                    </div>
                    <Select bind:value={leaf.capability} label={t("helpers.type")}
                      options={capsOf(leaf.entity_id).map((cp) => ({ value: cp, label: deviceCapLabel(cp) })).sort((x, y) => cmp(x.label, y.label))} />
                    <Select bind:value={leaf.op} label={t("helpers.operator")} options={OPERATORS.map((o) => ({ value: o, label: o }))} />
                    <Input bind:value={leaf.value} label={t("helpers.value")} placeholder={t("helpers.value")} chars={10} />
                    {#if b.conds.length > 1}<Button size="small" label={t("common.remove")} title={t("common.remove")} onclick={() => (b.conds = b.conds.filter((_, i) => i !== li))}>✕</Button>{/if}
                  </div>
                {/each}
                <div class="mt-1.5 flex flex-wrap items-center gap-1">
                  <Button size="small" onclick={() => addCond(b)}>+ {t("helpers.branchAnd")}</Button>
                  <span class="ml-3 text-s text-dida-text-muted">→ {t("helpers.value")}:</span>
                  <Input bind:value={b.value} label={t("helpers.value")} placeholder={t("helpers.value")} chars={12} />
                  {#if cBranches.length > 1}<Button size="small" onclick={() => (cBranches = cBranches.filter((_, i) => i !== bi))}>{t("common.delete")}</Button>{/if}
                </div>
              </div>
            {/each}
            <div class="flex flex-wrap items-center gap-2">
              <Button size="small" onclick={addBranch}>+ {t("helpers.branchAdd")}</Button>
              <span class="ml-3 text-s text-dida-text-muted">{t("helpers.branchElse")}:</span>
              <Input bind:value={cDefault} label={t("helpers.branchElse")} placeholder={t("helpers.value")} chars={12} />
            </div>
          {/if}
        {/if}

        <div class="flex items-center gap-2">
          <SaveButton {dirty} {saving} blocked={!bName.trim()} onclick={save} label={cEditId !== null ? undefined : t("helpers.add")} />
          <Button onclick={closeBuilder}>{t("common.cancel")}</Button>
          {#if bMsg}<span class="text-s text-dida-danger">{bMsg}</span>{/if}
        </div>
      </div>
    </Card>
    {/if}

    <!-- ── One list: every helper, manual and computed together ── -->
    <Card title={t("helpers.allTitle")}>
      {#snippet actions()}
        {#if !builderOpen}<Button tone="primary" size="small" onclick={openNew}>+ {t("helpers.add")}</Button>{/if}
      {/snippet}
      <div>
        {#each rows as r (rowId(r))}
          <Row name={rowName(r)} menu={rowMenu(r)}>
            {#snippet state()}
              {#if r.kind === "computed" && r.c.last_error}<State is="fault">{r.c.last_error}</State>{/if}
            {/snippet}
            <!-- Value: editable for manual, read-only for computed -->
            {#snippet value()}
              {#if r.kind === "manual"}
                {@const v = liveVal(r.v.entity_id, r.v.capability)}
                {#if r.v.capability === "boolean" || r.v.capability === "on_off"}
                  <Tag tone={v ? "busy" : "quiet"} onclick={() => send(r.v, v ? "turn_off" : "turn_on")}>{v ? t("common.on") : t("common.off")}</Tag>
                {:else if r.v.capability === "time"}
                  <Input type="time" value={toHHMM(v)} label={rowName(r)}
                    onchange={(hhmm) => send(r.v, "set_time", fromHHMM(hhmm))} />
                {:else if r.v.capability === "enum"}
                  <Select value={String(v ?? "")} label={rowName(r)}
                    options={(Array.isArray(r.v.options) ? r.v.options : []).map((o) => ({ value: String(o), label: String(o) }))}
                    onchange={(o) => send(r.v, "set_option", o)} />
                {:else if r.v.capability === "number"}
                  {@const rg = numRange(r.v.entity_id)}
                  {#if rg}
                    <input type="range" min={rg.min} max={rg.max} step={rg.step} value={Number(v ?? rg.min)}
                      onchange={(e) => send(r.v, "set_value", Number((e.currentTarget as HTMLInputElement).value))}
                      class="w-28 sm:w-36" aria-label={rowName(r)} />
                    <span class="w-8 text-right font-mono text-s tabular-nums text-dida-text">{v ?? rg.min}</span>
                  {:else}
                    <Input type="number" value={String(v ?? 0)} label={rowName(r)} chars={6}
                      onchange={(n) => send(r.v, "set_value", Number(n))} />
                  {/if}
                {/if}
              {:else}
                <span class="font-mono">{liveVal(r.c.entity_id, r.c.capability) ?? "—"}</span>
              {/if}
            {/snippet}

            <Pairs pairs={rowPairs(r)} />
            {#if r.kind === "computed"}
              <code class="block truncate text-s text-dida-text-faint" title={ruleSummary(r.c)}>{ruleSummary(r.c)}</code>
            {/if}
          </Row>
        {/each}
        {#if rows.length === 0}
          <div class="px-4 py-3 text-s text-dida-text-faint">{t("helpers.empty")}</div>
        {/if}
      </div>
    </Card>
  </div>
{/if}
