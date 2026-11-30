// The link that opens the rule editor on a new rule with its trigger filled in. The
// remote page uses it for an activity's "turns on" / "turns off" rules; the rule page
// reads it back.
import { t } from "#lib/i18n/index.js";

export const HUB_ENTITY = "harmony:hub";

export interface RuleLink {
  entity_id: string;
  capability: string;
  from: string;
  to: string;
  name: string;
}

export function ruleLink(link: Partial<RuleLink> & Pick<RuleLink, "entity_id" | "capability">): string {
  const q = new URLSearchParams({ new: "1", entity: link.entity_id, capability: link.capability });
  if (link.from) q.set("from", link.from);
  if (link.to) q.set("to", link.to);
  if (link.name) q.set("name", link.name);
  return `/automations?${q}`;
}

/** A rule fired when the hub switches to the activity ("on") or away from it ("off"). */
export function activityRuleLink(activityId: string, activityName: string, edge: "on" | "off"): string {
  return ruleLink({
    entity_id: HUB_ENTITY,
    capability: "source",
    ...(edge === "on" ? { to: activityId } : { from: activityId }),
    name: t(edge === "on" ? "auto.ruleOn" : "auto.ruleOff", { name: activityName }),
  });
}

export function readRuleLink(q: URLSearchParams): RuleLink | null {
  const entity_id = q.get("entity");
  const capability = q.get("capability");
  if (q.get("new") !== "1" || !entity_id || !capability) return null;
  return { entity_id, capability, from: q.get("from") ?? "", to: q.get("to") ?? "", name: q.get("name") ?? "" };
}
