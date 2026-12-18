<script lang="ts">
  // What a box plays in its corner over the programme: a camera live or an OPUS
  // film, its sound, and Close. The corner is the box's own entity (androidtv:corner),
  // found as the one beside the box's media entity.
  import { api, type OpusTvItem } from "#lib/api.js";
  import { auth } from "#lib/auth.svelte.js";
  import { errMsg } from "#lib/errors.js";
  import { t, type MessageKey } from "#lib/i18n/index.js";
  import { Button, i18n, Select, Tag, toasts, type Option } from "#lib/kit/index.js";
  import { devices, type Device } from "#lib/store.svelte.js";

  let { box }: { box: Device } = $props();

  const corner = $derived(
    devices.list.find((d) => d.capabilities.includes("corner") && d.adapter === box.adapter && d.deviceKey === box.deviceKey) ?? null,
  );
  const showing = $derived(String(corner?.caps["corner"]?.value ?? ""));
  const phase = $derived(String(corner?.caps["corner_state"]?.value ?? "idle"));
  const fault = $derived(String(corner?.caps["corner_error"]?.value ?? ""));
  const sound = $derived(corner?.caps["corner_sound"]?.value === true);
  const readOnly = $derived(!auth.canControl);

  const hr = (a: string, b: string): number => a.localeCompare(b, "hr", { sensitivity: "base" });
  const cameras = $derived.by<Option[]>(() => {
    if (!auth.canSee("cameras")) return [];
    return devices.list
      .filter((d) => {
        const v = d.caps["camera"]?.value;
        if (typeof v !== "string") return false;
        try {
          return typeof JSON.parse(v)?.mp4 === "string";
        } catch {
          return false;
        }
      })
      .map((d) => ({ value: d.entityId, label: d.name, group: t("media.cornerCameras") }))
      .sort((a, b) => hr(a.label, b.label));
  });

  let films = $state<OpusTvItem[]>([]);
  $effect(() => {
    if (!corner) return;
    api.opusStatus()
      .then((s) => (s.configured ? api.opusTvItems("movies", i18n.locale) : []))
      .then((items) => (films = items.filter((i) => i.kind === "movie")))
      .catch((e) => toasts.error(errMsg(e)));
  });
  const options = $derived<Option[]>([
    ...cameras,
    ...films
      .map((f) => ({ value: `opus:movie:${f.id}`, label: f.subtitle ? `${f.title} · ${f.subtitle}` : f.title, group: t("media.cornerFilms") }))
      .sort((a, b) => hr(a.label, b.label)),
  ]);

  let busy = $state(false);
  async function send(capability: string, command: string, args?: Record<string, string | boolean>): Promise<void> {
    if (!corner || readOnly) return;
    busy = true;
    try {
      await api.sendCommand({ entity_id: corner.entityId, capability, command, args });
    } catch (e) {
      toasts.error(errMsg(e));
    } finally {
      busy = false;
    }
  }
  const show = (source: string): Promise<void> => (source ? send("corner", "show", { source }) : send("corner", "close"));
</script>

{#if corner}
  <div class="flex flex-wrap items-center gap-3">
    <label class="flex min-w-[13rem] flex-1 items-center gap-2 text-m">
      <span class="shrink-0 text-dida-text-muted">{t("media.corner")}</span>
      <Select value={showing} {options} none={t("media.cornerNothing")} wide disabled={busy || readOnly} onchange={show} />
    </label>
    {#if phase === "starting"}
      <Tag tone="busy">{t("media.cornerStarting")}</Tag>
    {:else if phase === "failed"}
      <Tag tone="err">{t(`media.cornerError.${fault || "remote"}` as MessageKey)}</Tag>
    {/if}
    <Button selected={sound} disabled={busy || readOnly || !showing} onclick={() => send("corner_sound", "set_corner_sound", { value: !sound })}
            label={t("media.cornerSound")}>{t("media.cornerSound")}</Button>
    <Button disabled={busy || readOnly || !showing} onclick={() => send("corner", "close")} label={t("cmd.close")}>{t("cmd.close")}</Button>
  </div>
{/if}
