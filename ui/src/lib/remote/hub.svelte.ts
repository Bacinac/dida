// The remote page's state: the hub's documents in the hub's own format, the drafts
// DIDA keeps of them, and the copies being edited on the page. An edit is a whole hub
// document written back as a draft under the etag it was read with; the hub itself is
// written only by Send.
import { api, type HubActivitiesDoc, type HubActivityRules, type HubDiff, type HubIcon, type HubLearned, type HubSlotDoc, type HubStatus } from "#lib/api.js";
import { errMsg } from "#lib/errors.js";
import { need } from "#lib/need.js";
import type { HubActivity, HubDevice, HubMapping, HubRemoteConfig, HubScreenConfig } from "./renderer.js";

const OFF_ACTIVITY = "-1";
const NEW_PREFIX = "new-";
export const isNewActivity = (id: string) => id.startsWith(NEW_PREFIX);
/** The file the hub keeps an activity's icon under. */
export const activityIcon = (id: string) => "activity_" + id + ".png";

const clone = <T>(v: T): T => JSON.parse(JSON.stringify(v)) as T;
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

export class HubPage {
  status = $state<HubStatus | null>(null);
  activitiesDoc = $state<HubActivitiesDoc | null>(null);
  mapping = $state<HubSlotDoc<HubMapping> | null>(null);
  screen = $state<HubSlotDoc<HubRemoteConfig> | null>(null);
  devices = $state<HubDevice[]>([]);
  learned = $state<HubLearned[]>([]);
  icons = $state<HubIcon[]>([]);
  iconDrafts = $state<string[]>([]);
  iconImages = $state<Record<string, string>>({});
  diff = $state<HubDiff | null>(null);
  error = $state<string | null>(null);
  loading = $state(true);
  slot = $state(1);

  /** The copies being edited: what the page shows and the preview draws. */
  activityEdits = $state<Record<string, HubActivity>>({});
  mappingEdit = $state<HubMapping | null>(null);
  screenEdit = $state<HubRemoteConfig | null>(null);

  /** The slots that have a remote paired. */
  readonly slots = $derived(this.status?.rf.slots.filter((s) => s.active) ?? []);

  /** Activities as they would be after Send: draft over hub, then the new ones (their
   *  `new-…` ref standing in for the id the hub will give), in the remote's order. */
  readonly savedActivities = $derived.by((): HubActivity[] => {
    const doc = this.activitiesDoc;
    if (!doc) return [];
    const created = Object.entries(doc.drafts)
      .filter(([ref]) => isNewActivity(ref))
      .map(([ref, a]) => ({ ...a, id: ref }));
    return doc.hub.activities
      .filter((a) => a.id !== OFF_ACTIVITY)
      .map((a) => doc.drafts[a.id] ?? a)
      .concat(created)
      .sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
  });
  readonly deleted = $derived(new Set(this.activitiesDoc?.deleted ?? []));
  readonly activities = $derived(this.savedActivities.map((a) => this.activityEdits[a.id] ?? a));
  /** What the remote will have: the activities not marked for deletion. */
  readonly kept = $derived(this.activities.filter((a) => !this.deleted.has(a.id)));
  readonly savedMapping = $derived(this.mapping ? (this.mapping.draft ?? this.mapping.hub) : null);
  readonly savedScreen = $derived(this.screen ? (this.screen.draft ?? this.screen.hub) : null);

  readonly activitiesDirty = $derived(this.savedActivities.some((a) => !same(a, this.activityEdits[a.id] ?? a)));
  readonly mappingDirty = $derived(!!this.mappingEdit && !same(this.mappingEdit, this.savedMapping));
  readonly screenDirty = $derived(!!this.screenEdit && !same(this.screenEdit, this.savedScreen));
  readonly dirty = $derived(this.activitiesDirty || this.mappingDirty || this.screenDirty);

  /** What the preview draws: everything as edited, saved or not. An activity whose
   * icon waits to be sent names it, as Send makes it do on the hub. */
  readonly preview = $derived<HubScreenConfig | null>(this.mappingEdit && this.screenEdit
      ? {
          activities: this.kept.map((a) => this.iconDrafts.includes(activityIcon(a.id)) ? { ...a, icon: "activity_" + a.id } : a),
          devices: this.devices, mapping: this.mappingEdit, remote: this.screenEdit, customIcons: this.iconImages,
        }
      : null);

  /** Send is what the hub would get; a conflict has to be settled first. */
  readonly canSend = $derived(!!this.diff && this.diff.conflicts === 0 && (this.diff.changes > 0 || this.diff.sync_pending));

  async load(): Promise<void> {
    this.loading = true;
    try {
      this.status = await api.hubStatus();
      if (!this.slots.some((s) => s.slot === this.slot)) this.slot = this.slots[0]?.slot ?? 1;
      const [acts, mapping, screen, devs, icons, diff] = await Promise.all([
        api.hubActivities(), api.hubMapping(this.slot), api.hubScreen(this.slot), api.hubDevices(), api.hubIcons(), api.hubDiff(),
      ]);
      this.activitiesDoc = acts;
      this.mapping = mapping;
      this.screen = screen;
      this.devices = devs.hub.devices;
      this.learned = devs.learned;
      this.icons = icons.hub;
      this.iconDrafts = icons.drafts;
      this.iconImages = icons.images;
      this.diff = diff;
      this.activityEdits = {};
      this.mappingEdit = this.savedMapping ? clone(this.savedMapping) : null;
      this.screenEdit = this.savedScreen ? clone(this.savedScreen) : null;
      this.error = null;
    } catch (e) {
      this.error = errMsg(e);
    } finally {
      this.loading = false;
    }
  }

  async refreshDiff(): Promise<void> {
    [this.status, this.diff] = await Promise.all([api.hubStatus(), api.hubDiff()]);
  }

  /** The activity's editable copy, made on first touch. */
  activityEdit(id: string): HubActivity {
    if (!this.activityEdits[id]) {
      const a = this.savedActivities.find((x) => x.id === id);
      if (!a) throw new Error(`the hub has no activity ${id}`);
      this.activityEdits[id] = clone(a);
    }
    return this.activityEdits[id];
  }
  resetActivities(): void {
    this.activityEdits = {};
  }
  resetMapping(): void {
    this.mappingEdit = this.savedMapping ? clone(this.savedMapping) : null;
  }
  resetScreen(): void {
    this.screenEdit = this.savedScreen ? clone(this.savedScreen) : null;
  }

  rules(id: string): HubActivityRules {
    return this.activitiesDoc?.rules[id] ?? { triggered: [], requires: [], starts: [] };
  }

  async saveActivities(): Promise<void> {
    const doc = need(this.activitiesDoc, "the hub's activities");
    for (const a of this.savedActivities) {
      const id = a.id;
      const edit = this.activityEdits[id];
      if (!edit || same(edit, a)) continue;
      if (isNewActivity(id)) {
        const { id: _ref, ...body } = edit;
        await api.putHubDraft("activity", id, null, body);
      } else await api.putHubDraft("activity", id, doc.etags[id] ?? null, edit);
    }
    await this.reloadActivities();
  }
  /** A new activity, kept as a draft until Send creates it on the hub. */
  async createActivity(name: string): Promise<string> {
    const ref = `${NEW_PREFIX}${Date.now().toString(36)}`;
    const order = Math.max(-1, ...this.savedActivities.map((a) => a.order ?? 0)) + 1;
    await api.putHubDraft("activity", ref, null, { name, order, deviceIds: [], startSequence: [], stopSequence: [] });
    await this.reloadActivities();
    return ref;
  }
  async deleteActivity(id: string): Promise<void> {
    if (isNewActivity(id)) await api.discardHubDraft("activity", id);
    else await api.deleteHubActivity(id, need(this.activitiesDoc, "the hub's activities").etags[id]);
    await this.load();
  }
  async undeleteActivity(id: string): Promise<void> {
    await api.discardHubDraft("activity-delete", id);
    await this.reloadActivities();
  }
  private async reloadActivities(): Promise<void> {
    this.activitiesDoc = await api.hubActivities();
    this.activityEdits = {};
    await this.refreshDiff();
  }
  async learn(deviceId: string, name: string, timeout: number): Promise<void> {
    await api.learnHubCommand(deviceId, name, timeout);
    this.learned = (await api.hubDevices()).learned;
    await this.refreshDiff();
  }
  async saveMapping(): Promise<void> {
    await api.putHubDraft("mapping", String(this.slot), need(this.mapping, "the key mapping").etag, need(this.mappingEdit, "the edited key mapping"));
    this.mapping = await api.hubMapping(this.slot);
    this.resetMapping();
    await this.refreshDiff();
  }
  async saveScreen(): Promise<void> {
    await api.putHubDraft("screen", String(this.slot), need(this.screen, "the screen").etag, need(this.screenEdit, "the edited screen"));
    this.screen = await api.hubScreen(this.slot);
    this.resetScreen();
    await this.refreshDiff();
  }
  /** Every edited part as drafts: what the editor's one Save does. */
  async saveAll(): Promise<void> {
    if (this.activitiesDirty) await this.saveActivities();
    if (this.mappingDirty) await this.saveMapping();
    if (this.screenDirty) await this.saveScreen();
  }
  async saveIcon(name: string, imageBase64: string): Promise<void> {
    await api.putHubIcon(name, imageBase64);
    await this.reloadIcons();
  }
  /** An uploaded icon that waits for Send is dropped, the page's other edits kept. */
  async discardIcon(name: string): Promise<void> {
    await api.discardHubDraft("icon", name);
    await this.reloadIcons();
  }
  private async reloadIcons(): Promise<void> {
    const icons = await api.hubIcons();
    this.icons = icons.hub;
    this.iconDrafts = icons.drafts;
    this.iconImages = icons.images;
    await this.refreshDiff();
  }
  async discard(kind: string, ref: string): Promise<void> {
    await api.discardHubDraft(kind, ref);
    await this.load();
  }
  async discardAll(): Promise<void> {
    await api.discardHubDrafts();
    await this.load();
  }
  async send(): Promise<number> {
    const r = await api.sendToHub();
    await this.load();
    return r.sent.length;
  }
}
